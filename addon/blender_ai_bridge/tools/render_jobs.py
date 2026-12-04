# SPDX-License-Identifier: GPL-3.0-or-later
"""Durable one-frame render jobs in a child Blender process.

The open file is saved as a temp snapshot and never replaced. Job records and
results live in a bridge temp folder so they survive a bridge reload; an attached
job can be cancelled, while an unattached child is reported honestly.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import bpy

from .. import client_context

from .contract import _error, _request, _result
from .render import _scene_revision
from .vision_contract import envelope
from . import worker_admission

JOB_ROOT = Path(tempfile.gettempdir()) / "blender_ai_bridge" / "jobs"
ACTIVE = {}
RECOVERY_ORIGINALS = {}
WRITE_GENERATION = 0
MAX_LIST = 100
DEFAULT_TIMEOUT = 3600
TERMINAL = {"completed", "failed", "cancelled", "timeout"}
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

JOB_SCRIPT = r'''import bpy, json, traceback
from pathlib import Path

config = json.loads(CONFIG_JSON)
job_dir = Path(config["job_dir"])
result_path = job_dir / "result.json"
progress_path = job_dir / "progress.json"
result = {"ok": False, "output_path": None, "error": None}

def write_json(path, payload):
    try:
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temp.replace(path)
    except Exception:
        pass

def write_progress(done, total, frame):
    write_json(progress_path, {
        "frames_done": int(done), "frames_total": int(total),
        "percent": round(100.0 * done / total, 2) if total else 0.0,
        "frame": int(frame),
    })

def write_result():
    write_json(result_path, result)

try:
    scene = bpy.context.scene
    if scene is None:
        raise RuntimeError("The snapshot has no active scene")
    if not scene.camera:
        raise RuntimeError("The snapshot scene has no active camera")
    if config.get("engine"):
        scene.render.engine = config["engine"]
    if config.get("samples", 0) > 0:
        if scene.render.engine == "CYCLES" and hasattr(scene, "cycles"):
            scene.cycles.samples = int(config["samples"])
        elif hasattr(scene, "eevee") and hasattr(scene.eevee, "taa_render_samples"):
            scene.eevee.taa_render_samples = int(config["samples"])
    if config.get("width", 0) > 0:
        scene.render.resolution_x = int(config["width"])
    if config.get("height", 0) > 0:
        scene.render.resolution_y = int(config["height"])
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = bool(config.get("transparent", False))
    frame_start = int(config.get("frame_start", scene.frame_current))
    frame_end = int(config.get("frame_end", frame_start))
    step = max(1, int(config.get("step", 1)))
    output_format = str(config.get("format", "PNG")).upper()
    frames = list(range(frame_start, frame_end + 1, step))
    total = len(frames)
    result.update({"frame_start": frame_start, "frame_end": frame_end, "step": step,
                   "format": output_format, "frames_total": total})
    write_progress(0, total, frame_start)
    if total > 1 and output_format == "MP4":
        scene.render.image_settings.media_type = "VIDEO"
        scene.render.image_settings.color_mode = "RGB"
        scene.render.image_settings.file_format = "FFMPEG"
        scene.render.ffmpeg.format = "MPEG4"
        scene.render.ffmpeg.codec = "H264"
        scene.render.ffmpeg.constant_rate_factor = "MEDIUM"
        scene.render.filepath = str(job_dir / "animation")
        scene.frame_start = frame_start
        scene.frame_end = frame_end
        scene.frame_step = step
        done = [0]
        def after_render(scene, *args):
            done[0] += 1
            write_progress(min(done[0], total), total, scene.frame_current)
        bpy.app.handlers.render_post.append(after_render)
        try:
            bpy.ops.render.render(animation=True)
        finally:
            bpy.app.handlers.render_post.remove(after_render)
        movies = sorted(job_dir.glob("*.mp4"), key=lambda path: path.stat().st_mtime, reverse=True)
        output = movies[0] if movies else None
        result.update({
            "ok": output is not None,
            "output_path": str(output) if output else None,
            "frames_done": total if output else done[0],
        })
        if output is None:
            result["error"] = "Blender finished without writing an MP4 file"
    elif total > 1:
        frames_dir = job_dir / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        paths = []
        for index, frame in enumerate(frames, 1):
            scene.frame_set(frame)
            path = frames_dir / ("frame_%04d" % frame)
            scene.render.image_settings.media_type = "IMAGE"
            scene.render.image_settings.color_mode = "RGBA"
            scene.render.image_settings.file_format = "PNG"
            scene.render.filepath = str(path)
            bpy.ops.render.render(write_still=True)
            written = path.with_suffix(".png")
            if written.is_file():
                paths.append(str(written))
            write_progress(index, total, frame)
        result.update({
            "ok": len(paths) == total,
            "output_path": str(frames_dir) if paths else None,
            "frame_paths": paths,
            "frames_done": len(paths),
        })
        if len(paths) != total:
            result["error"] = "Blender did not write every requested PNG frame"
    else:
        frame = frames[0]
        scene.frame_set(frame)
        output = job_dir / "render.png"
        scene.render.filepath = str(output.with_suffix(""))
        scene.render.image_settings.media_type = "IMAGE"
        scene.render.image_settings.color_mode = "RGBA"
        scene.render.image_settings.file_format = "PNG"
        bpy.ops.render.render(write_still=True)
        result.update({
            "ok": output.is_file(),
            "output_path": str(output) if output.is_file() else None,
            "frames_done": 1 if output.is_file() else 0,
            "frame": frame,
        })
        if not output.is_file():
            result["error"] = "Blender finished without writing render.png"
        write_progress(1 if output.is_file() else 0, total, frame)
    result.update({
        "width": int(scene.render.resolution_x),
        "height": int(scene.render.resolution_y),
        "engine": scene.render.engine,
    })
except Exception as exc:
    result["error"] = f"{type(exc).__name__}: {exc}"
    result["traceback"] = traceback.format_exc()
finally:
    write_result()
'''


EXPORT_SCRIPT = r'''import bpy, json, traceback
from pathlib import Path

config = json.loads(CONFIG_JSON)
job_dir = Path(config["job_dir"])
result_path = job_dir / "result.json"
progress_path = job_dir / "progress.json"
result = {"ok": False, "output_path": None, "error": None, "artifacts": []}

def write_json(path, payload):
    try:
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temp.replace(path)
    except Exception:
        pass

def op_kwargs(operator, **wanted):
    try:
        available = set(operator.get_rna_type().properties.keys())
    except Exception:
        return wanted
    return {key: value for key, value in wanted.items() if key in available}

try:
    fmt = config["format"].lower()
    scope = config["target_scope"]
    names = list(config.get("object_names") or [])
    if scope in {"selected", "named"}:
        if scope == "named":
            missing = [name for name in names if bpy.data.objects.get(name) is None]
            if missing:
                raise RuntimeError("Objects not found: " + ", ".join(missing))
            bpy.ops.object.select_all(action="DESELECT")
            for name in names:
                bpy.data.objects[name].select_set(True)
            if names:
                bpy.context.view_layer.objects.active = bpy.data.objects[names[0]]
        elif not bpy.context.selected_objects:
            raise RuntimeError("target_scope='selected' but the snapshot has no selected objects")
    suffix = "." + fmt
    output = job_dir / ("export" + suffix)
    apply_modifiers = bool(config.get("apply_modifiers", True))
    animations = bool(config.get("export_animations", True))
    use_selection = scope != "scene"
    if fmt in {"glb", "gltf"}:
        bpy.ops.export_scene.gltf(**op_kwargs(
            bpy.ops.export_scene.gltf,
            filepath=str(output),
            export_format="GLB" if fmt == "glb" else "GLTF_SEPARATE",
            use_selection=use_selection,
            export_apply=apply_modifiers,
            export_animations=animations,
            use_active_scene=False,
        ))
    elif fmt == "fbx":
        bpy.ops.export_scene.fbx(**op_kwargs(
            bpy.ops.export_scene.fbx,
            filepath=str(output),
            use_selection=use_selection,
            use_custom_props=True,
            bake_anim=animations,
            apply_scale_options="FBX_SCALE_ALL",
            bake_anim_use_all_actions=animations,
        ))
    elif fmt in {"usd", "usdc", "usdz"}:
        bpy.ops.wm.usd_export(**op_kwargs(
            bpy.ops.wm.usd_export,
            filepath=str(output),
            selected_objects_only=use_selection,
            export_materials=True,
        ))
    elif fmt == "stl":
        if hasattr(bpy.ops.wm, "stl_export"):
            bpy.ops.wm.stl_export(**op_kwargs(
                bpy.ops.wm.stl_export,
                filepath=str(output),
                export_selected_objects=use_selection,
                ascii_format=False,
            ))
        else:
            bpy.ops.export_mesh.stl(filepath=str(output), use_selection=use_selection)
    elif fmt == "obj":
        if hasattr(bpy.ops.wm, "obj_export"):
            bpy.ops.wm.obj_export(**op_kwargs(
                bpy.ops.wm.obj_export,
                filepath=str(output),
                export_selected_objects=use_selection,
                export_materials=True,
                apply_modifiers=apply_modifiers,
            ))
        else:
            bpy.ops.export_scene.obj(filepath=str(output), use_selection=use_selection, use_materials=True)
    else:
        raise RuntimeError("Unsupported export format: " + fmt)
    artifacts = sorted(str(path) for path in job_dir.glob("export*") if path.is_file())
    result.update({
        "ok": output.is_file(),
        "output_path": str(output) if output.is_file() else None,
        "artifacts": artifacts,
        "format": fmt,
        "target_scope": scope,
    })
    if not output.is_file():
        result["error"] = "Blender finished without writing " + output.name
    write_json(progress_path, {"frames_done": 1, "frames_total": 1, "percent": 100.0})
except Exception as exc:
    result["error"] = f"{type(exc).__name__}: {exc}"
    result["traceback"] = traceback.format_exc()
finally:
    write_json(result_path, result)
'''


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _job_path(job_id):
    return JOB_ROOT / job_id


def _record_path(job_id):
    return _job_path(job_id) / "job.json"  # Compatibility view; never authoritative for future jobs.


def _sidecar_path(job_id):
    return _job_path(job_id) / "job.v2.json"


def _read_record(job_id):
    from . import candidate_store as journal
    if not JOB_ROOT.exists(): return None
    try:
        return journal.read_legacy_record(JOB_ROOT, job_id)
    except (OSError, ValueError):
        if _sidecar_path(job_id).exists(): raise ValueError("LEGACY_RECORD_UNAVAILABLE")
        try:
            marker = json.loads(journal._legacy_raw(_record_path(job_id), journal.LEGACY_RECORD_LIMIT))
            if isinstance(marker, dict) and marker.get("record_protocol") == journal.LEGACY_RECORD_PROTOCOL:
                raise ValueError("LEGACY_RECORD_UNAVAILABLE")
        except (OSError, json.JSONDecodeError): pass
        return None


def _legacy_key(*, create=False):
    import secrets
    path = JOB_ROOT / ".recovery-key"
    if create:
        try:
            with path.open("xb") as handle:
                handle.write(secrets.token_bytes(32)); handle.flush(); os.fsync(handle.fileno())
        except FileExistsError: pass
    with path.open("rb") as handle: key = handle.read(33)
    if len(key) != 32: raise ValueError("LEGACY_RECORD_UNAVAILABLE: key")
    return key


def _is_future(record):
    from .candidate_store import LEGACY_RECORD_PROTOCOL
    return isinstance(record, dict) and record.get("record_protocol") == LEGACY_RECORD_PROTOCOL


def _create_record(record):
    """Only the prospective public producer creates metadata. Existing journals are never upgraded."""
    global WRITE_GENERATION
    from .. import principal_auth
    from . import candidate_store as journal, recovery
    principal_auth.validate_actor(record.get("creator") or {})
    authority = principal_auth.AUTHORITY
    root = JOB_ROOT.resolve(strict=True)
    identifier = record["job_id"]
    if len(identifier) != 16 or any(c not in "0123456789abcdef" for c in identifier): raise ValueError("INVALID_INPUT: legacy producer ID")
    marker_path, sidecar = _record_path(identifier), _sidecar_path(identifier)
    if marker_path.exists() or sidecar.exists(): raise ValueError("LEGACY_RECORD_EXISTS: no upgrade or overwrite")
    for path in (root, _job_path(identifier), marker_path, sidecar): recovery._safe(root, path)
    stat = root.stat()
    record.update(record_protocol=journal.LEGACY_RECORD_PROTOCOL,record_version=2,record_file=journal.LEGACY_RECORD_FILE,
                  writer_host_epoch=authority.host_epoch,writer_root_path=str(root),writer_root_identity=[stat.st_dev,stat.st_ino],record_generation=0)
    identity = journal.legacy_marker_identity(record)
    record['compat_identity'] = journal.hashlib.sha256(journal.encoded(identity)).hexdigest()
    key = _legacy_key(create=True)
    WRITE_GENERATION += 1
    try:
        journal.atomic(marker_path, dict(identity,status="running_unattached"))
        journal.atomic(sidecar, journal.signed(record,key))
    finally: WRITE_GENERATION += 1
    return record


def _owned_association(record, process):
    origin = getattr(process, '_bridge_legacy_writer', None)
    return (process is ACTIVE.get(record['job_id']) and isinstance(origin,dict)
            and origin == {'job_id':record['job_id'],'root':str(JOB_ROOT.resolve()),'writer_host_epoch':record.get('writer_host_epoch'),
                           'creator':record.get('creator'),'compat_identity':record.get('compat_identity')})


def _writer_guard(record, owned=None, *, start=False):
    from .. import principal_auth
    if not _is_future(record): raise ValueError('LEGACY_UNBOUND_RECORD')
    authority = principal_auth.AUTHORITY
    if authority is None: raise ValueError('CREDENTIAL_REQUIRED')
    if start:
        if record['writer_host_epoch'] != authority.host_epoch: raise ValueError('JOB_OWNER_MISMATCH')
        principal_auth.validate_actor(record.get('creator') or {})
        return
    if owned is not None:
        if not _owned_association(record,owned): raise ValueError('LEGACY_ORIGINAL_OWNER_REQUIRED')
        if record['writer_host_epoch'] == authority.host_epoch: return
        retained = RECOVERY_ORIGINALS.get(record['job_id'])
        origin = retained.get('origin') if retained else None
        if (not retained or retained.get('process') is not owned or retained.get('root') != JOB_ROOT.resolve()
                or not origin or origin.get('creator') != record.get('creator') or origin.get('command') != record.get('command')
                or origin.get('snapshot') != record.get('snapshot')):
            raise ValueError('LEGACY_WRITER_EPOCH_UNAVAILABLE')
        return  # Trusted original wait/reap only; never retag or launch under a new host epoch.
    if record['writer_host_epoch'] != authority.host_epoch: raise ValueError('JOB_OWNER_MISMATCH')
    creator = record.get('creator') or {}
    with authority.lock:
        row = authority._rows.get(creator.get('principal_id'))
        if (row is None or row['host_epoch'] != creator.get('host_epoch') or row['credential_epoch'] != creator.get('credential_epoch')
                or row['owner_principal_id'] != creator.get('owner_principal_id')): raise ValueError('JOB_OWNER_MISMATCH')


def _write_record(record, *, owned=None):
    global WRITE_GENERATION
    from . import candidate_store as journal
    current = _read_record(record['job_id'])
    if not _is_future(current): raise ValueError('LEGACY_UNBOUND_RECORD')
    if journal.legacy_marker_identity(current) != journal.legacy_marker_identity(record): raise ValueError('LEGACY_RECORD_IDENTITY_CHANGED')
    if current.get('record_generation') != record.get('record_generation'): raise ValueError('LEGACY_RECORD_STALE')
    _writer_guard(current,owned)
    if _recovery_resolved(current): raise ValueError('RECOVERY_RETAINED')
    updated = dict(record, record_generation=current['record_generation']+1)
    WRITE_GENERATION += 1
    try:
        journal.atomic(_sidecar_path(record['job_id']),journal.signed(updated,_legacy_key()))
        record.update(updated)
    finally: WRITE_GENERATION += 1


def _project_compat_terminal(record, process):
    """Non-authoritative old-client view only after original technical exit; never from D resolution."""
    from . import candidate_store as journal
    if record.get('status') not in TERMINAL or not _owned_association(record,process): return
    if _recovery_resolved(record): return
    code = process.wait(timeout=0)
    marker = json.loads(journal._legacy_raw(_record_path(record['job_id']),journal.LEGACY_RECORD_LIMIT))
    if journal.legacy_marker_identity(marker) != journal.legacy_marker_identity(record): raise ValueError('LEGACY_MARKER_CHANGED')
    marker.update(status=record['status'],exit_code=code)
    journal.atomic(_record_path(record['job_id']),marker)


def _stop_owned(process):
    """Stop only our Popen, confirming exit before releasing heavy admission."""
    process.terminate()
    try:
        return process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        return process.wait(timeout=5)


def _recovery_resolved(record):
    if not record:
        return False
    key_path = JOB_ROOT / ".recovery-key"
    if not key_path.exists():
        return False
    from . import recovery
    with key_path.open("rb") as handle:
        key = handle.read(33)
    if len(key) != 32:
        raise ValueError("RECOVERY_KEY_INVALID")
    return recovery.resolved(JOB_ROOT.resolve(), key, "legacy_render", record["job_id"], record)


def _recovery_origin(record):
    from . import recovery
    import hashlib
    snapshot = record.get("snapshot")
    digest = None
    if snapshot is not None:
        path = recovery._safe(JOB_ROOT.resolve(strict=True), Path(snapshot))
        if path.stat().st_size > recovery.MAX_HASH_BYTES:
            raise ValueError("EVIDENCE_UNAVAILABLE: snapshot byte bound")
        hasher = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(chunk)
        digest = hasher.hexdigest()
        snapshot = str(path)
    return {"job_id": record.get("job_id"), "command": record.get("command"),
            "snapshot": snapshot, "snapshot_sha256": digest, "creator": record.get("creator")}


def _recovery_arm(record):
    from . import recovery
    import secrets
    if len(RECOVERY_ORIGINALS) >= recovery.MAX_RECEIPTS:
        return {"digest": None, "origin": None}
    _legacy_key()
    try:
        origin = _recovery_origin(record)
    except ValueError as exc:
        if str(exc) != "EVIDENCE_UNAVAILABLE: snapshot byte bound": raise
        return {"digest": None, "origin": None}
    return {"digest": recovery._digest(origin), "origin": origin}


def _refresh(record):
    if _recovery_resolved(record):
        return record
    if record is None or record.get("status") in TERMINAL:
        return record
    job_id = record["job_id"]
    job_dir = _job_path(job_id)
    result_path = job_dir / "result.json"
    progress_path = job_dir / "progress.json"
    process = ACTIVE.get(job_id)
    if not _is_future(record) or process is None or not _owned_association(record,process): return record
    try:
        _writer_guard(record,process)
    except ValueError as exc:
        if str(exc) != 'LEGACY_WRITER_EPOCH_UNAVAILABLE': raise
        # An exact original Popen remains ours to reap, without journal writer authority.
        if process is not ACTIVE.get(job_id) or not _owned_association(record,process): raise
        if process.poll() is not None:
            process.wait(timeout=0)
        elif record.get('deadline') and time.time() > record['deadline']:
            try: _stop_owned(process)
            except Exception: pass  # Unconfirmed exit retains both original handle and blocker.
        return record
    changed = False
    propbr = record.get("kind") == "propbr"
    if propbr and process.poll() is not None:
        from . import propbr_jobs
        record.update(finished_at=_now(), exit_code=process.returncode)
        record.update(propbr_jobs.finish(record, job_dir, process.returncode))
        changed = True
    if not propbr and progress_path.is_file():
        try:
            progress = json.loads(progress_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            progress = None
        if progress and progress != record.get("progress"):
            record["progress"] = progress
            changed = True
    if not propbr and result_path.is_file():
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = {}
        if ((process is not None and process.poll() is not None)
                or (process is None and record.get("exit_code") is not None)):
            record["finished_at"] = record.get("finished_at") or _now()
            record["exit_code"] = process.poll() if process is not None else record.get("exit_code")
            record["result"] = result
            record["status"] = "completed" if result.get("ok") else "failed"
            record["error"] = result.get("error")
            changed = True
    if not propbr and process.poll() is not None and record.get("status") not in TERMINAL:
        record["finished_at"] = record.get("finished_at") or _now()
        record["exit_code"] = process.returncode
        record["status"] = "completed" if process.returncode == 0 else "failed"
        record["error"] = record.get("error") or f"Child Blender exited with {process.returncode}"
        changed = True
    if process is None and record.get("status") == "running":
        record["status"] = "running_unattached"
        changed = True
    deadline = record.get("deadline")
    if process is not None and deadline and time.time() > deadline and process.poll() is None:
        try:
            record["exit_code"] = _stop_owned(process)
        except Exception as exc:
            # The handle remains owned and admission remains blocked.
            record["error"] = f"Could not confirm child exit: {type(exc).__name__}: {exc}"
        else:
            record["status"] = "timeout"
            record["finished_at"] = _now()
            record["error"] = f"Job exceeded {record.get('timeout_seconds')} seconds"
            if propbr:
                record["result"] = None
        changed = True
    if changed:
        _write_record(record,owned=process)
        if record.get('status') in TERMINAL: _project_compat_terminal(record,process)
    return record


def _active_jobs():
    return [record for record in (_refresh(_read_record(job_id)) for job_id in list(ACTIVE)) if record]


QUEUE_TIMER = {"scheduled": False}


def _queued_records():
    if not JOB_ROOT.is_dir():
        return []
    records = []
    for path in JOB_ROOT.iterdir():
        if not path.is_dir():
            continue
        record = _read_record(path.name)
        if record and record.get("status") == "queued" and not _recovery_resolved(record):
            records.append(record)
    records.sort(key=lambda item: (item.get("queued_at") or item.get("created_at") or "", item.get("job_id") or ""))
    return records


def _running_job():
    # A durable status label never proves a still-owned process has exited.
    for job_id, process in list(ACTIVE.items()):
        if process.poll() is None:
            record = _read_record(job_id)
            return _refresh(record) if record else {"job_id": job_id, "status": "running"}
    for record in _active_jobs():
        if record.get("status") in {"running", "running_unattached"} and not _recovery_resolved(record):
            return record
    # A reload loses Popen ownership, not ownership of the heavy child slot.
    if JOB_ROOT.is_dir():
        for path in JOB_ROOT.iterdir():
            if path.is_dir():
                record = _read_record(path.name)
                if record and record.get("status") in {"running", "running_unattached"} and not _recovery_resolved(record):
                    return _refresh(record)
    return None


def _admission_blocker():
    if JOB_ROOT.is_dir():
        for path in JOB_ROOT.iterdir():
            if path.is_dir() and (path / "job.json").exists() and _read_record(path.name) is None:
                return "Unresolved corrupt legacy render/export record: " + path.name
    running = _running_job()
    queued = _queued_records()
    if running or queued:
        record = running or queued[0]
        return "Legacy render/export job " + record["job_id"] + " is " + record["status"]
    return None


worker_admission.register("legacy_render", _admission_blocker)


def _launch(record):
    current = _read_record(record['job_id'])
    if not _is_future(current): raise ValueError('LEGACY_UNBOUND_RECORD')
    if _recovery_resolved(current): return current
    if record != current: raise ValueError('LEGACY_RECORD_STALE')
    _writer_guard(current)
    if record['job_id'] in ACTIVE: raise ValueError('LEGACY_ORIGINAL_OWNER_UNSETTLED')
    blocked = worker_admission.blocker("legacy_render")
    if blocked:
        # Keep queued work queued; a candidate or unresolved owner retains the slot.
        return record
    from .. import principal_auth
    try:
        principal_auth.validate_actor(record.get("creator") or {})
    except ValueError as exc:
        # The queued producer has never entered Popen: terminal denial proves no effects.
        record.update(status="cancelled",finished_at=_now(),error=str(exc),pid=None,effects="none")
        _write_record(record)
        return record
    job_id = record["job_id"]
    job_dir = _job_path(job_id)
    log_path = Path(record["log_path"])
    original_binding = _recovery_arm(record)
    try:
        principal_auth.validate_actor(record.get("creator") or {})
    except ValueError as exc:
        record.update(status="cancelled",finished_at=_now(),error=str(exc),pid=None,effects="none")
        _write_record(record)
        return record
    try:
        if record.get("kind") == "propbr":
            from . import propbr_jobs
            propbr_jobs.validate_launch(record, job_dir)
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                record.get("command") or [],
                cwd=str(job_dir),
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                shell=False,
                creationflags=CREATE_NO_WINDOW,
            )
    except Exception as exc:
        record["status"] = "failed"
        record["finished_at"] = _now()
        record["error"] = f"{type(exc).__name__}: {exc}"
        _write_record(record)
        return record
    process._bridge_legacy_writer = {'job_id':job_id,'root':str(JOB_ROOT.resolve()),'writer_host_epoch':record['writer_host_epoch'],
                                     'creator':dict(record['creator']),'compat_identity':record['compat_identity']}
    process._bridge_legacy_kind = record.get("kind")
    ACTIVE[job_id] = process
    if original_binding["digest"] is not None:
        RECOVERY_ORIGINALS[job_id] = {"process": process, "root": JOB_ROOT.resolve(), "binding": original_binding["digest"], "origin": original_binding["origin"]}
    record["status"] = "running"
    record["pid"] = process.pid
    record["started_at"] = _now()
    record["deadline"] = time.time() + int(record.get("timeout_seconds") or DEFAULT_TIMEOUT)
    record["error"] = None
    _write_record(record,owned=process)
    return record


def _start_next_queued():
    if _running_job() is not None:
        return None
    for record in _queued_records():
        try: _writer_guard(record)
        except ValueError: return None  # Foreign/unarmed queued work remains a conservative blocker.
        started = _launch(record)
        if started.get("status") == "running":
            _schedule_queue_timer()
            return started
    return None


def _propbr_needs_settlement():
    # A child can exit between _start_next_queued and this test. Keep its
    # timer until the record is terminal, even when no process remains live.
    for job_id, process in ACTIVE.items():
        if getattr(process, "_bridge_legacy_kind", None) != "propbr":
            continue
        record = _read_record(job_id)
        if (record and record.get("status") not in TERMINAL
                and _owned_association(record, process) and not _recovery_resolved(record)):
            return True
    return False


def stop_owned_propbr():
    """Settle locally owned children and queued ProPBR jobs before disabling the add-on."""
    for job_id, process in list(ACTIVE.items()):
        if getattr(process, "_bridge_legacy_kind", None) != "propbr":
            continue
        try:
            record = _refresh(_read_record(job_id))
            if not record or record["status"] in TERMINAL or not _owned_association(record, process):
                continue
            _writer_guard(record, process)
            exit_code = _stop_owned(process)
            record.update(status="cancelled", finished_at=_now(), exit_code=exit_code,
                          error="Bridge stopped", result=None)
            _write_record(record, owned=process)
            _project_compat_terminal(record, process)
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            print(f"[blender_ai_bridge] ProPBR job {job_id} retained during shutdown: {exc}")
    try:
        waiting = _queued_records()
    except (ValueError, OSError) as exc:
        print(f"[blender_ai_bridge] ProPBR queue retained during shutdown: {exc}")
        return
    for record in waiting:
        if record.get("kind") != "propbr":
            continue
        try:
            _writer_guard(record)
            record.update(status="cancelled", finished_at=_now(), error="Bridge stopped before start")
            _write_record(record)
        except (ValueError, OSError) as exc:
            print(f"[blender_ai_bridge] Queued ProPBR job {record['job_id']} retained during shutdown: {exc}")
    if not _propbr_needs_settlement() and all(record.get("kind") == "propbr" for record in waiting) and not _queued_records():
        if bpy.app.timers.is_registered(_queue_tick):
            bpy.app.timers.unregister(_queue_tick)
        QUEUE_TIMER["scheduled"] = False


def _queue_tick():
    _start_next_queued()
    if _queued_records() or _propbr_needs_settlement():
        return 0.5
    QUEUE_TIMER["scheduled"] = False
    return None


def _schedule_queue_timer():
    try:
        if not bpy.app.timers.is_registered(_queue_tick):
            bpy.app.timers.register(_queue_tick, first_interval=0.5, persistent=True)
        QUEUE_TIMER["scheduled"] = True
    except Exception:
        pass


def submit_render_job(frame=0, frame_end=0, step=1, width=0, height=0, samples=0, engine="", transparent=False, format="PNG", timeout_seconds=DEFAULT_TIMEOUT, queue=False):
    request_id = _request()
    blocked = worker_admission.blocker("legacy_render")
    if blocked:
        return _error("BUSY", blocked, {}, request_id)
    frame_start = int(frame or bpy.context.scene.frame_current)
    frame_end = int(frame_end or frame_start)
    step = max(1, min(int(step or 1), 1000))
    output_format = str(format or "PNG").upper()
    if frame_end < frame_start:
        return _error("INVALID_INPUT", "frame_end must be greater than or equal to frame", {"frame": frame_start, "frame_end": frame_end}, request_id)
    if output_format not in {"PNG", "MP4"}:
        return _error("INVALID_INPUT", f"Unknown render format: {output_format}", {"formats": ["PNG", "MP4"]}, request_id)
    total_frames = len(range(frame_start, frame_end + 1, step))
    running = _running_job()
    queued_before = _queued_records()
    if (running is not None or queued_before) and not queue:
        active = running or queued_before[0]
        return _error(
            "BUSY",
            "A render/export job is already running or queued; pass queue=true to append",
            {"job_id": active.get("job_id"), "status": active.get("status")},
            request_id,
        )
    JOB_ROOT.mkdir(parents=True, exist_ok=True)
    job_id = uuid.uuid4().hex[:16]
    job_dir = _job_path(job_id)
    job_dir.mkdir(parents=True, exist_ok=False)
    snapshot = job_dir / "scene.blend"
    source_path = bpy.data.filepath or None
    try:
        bpy.ops.wm.save_as_mainfile(filepath=str(snapshot), copy=True)
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not save the render snapshot: {type(exc).__name__}: {exc}", {"job_id": job_id}, request_id)
    if not snapshot.is_file():
        return _error("CAPABILITY_UNAVAILABLE", "Blender did not write the render snapshot", {"job_id": job_id}, request_id)
    config = {
        "job_dir": str(job_dir),
        "frame_start": frame_start,
        "frame_end": frame_end,
        "step": step,
        "format": output_format,
        "width": int(width or 0),
        "height": int(height or 0),
        "samples": int(samples or 0),
        "engine": str(engine or ""),
        "transparent": bool(transparent),
    }
    script = job_dir / "render_job.py"
    script.write_text(
        "CONFIG_JSON = " + repr(json.dumps(config)) + "\n" + JOB_SCRIPT,
        encoding="utf-8",
    )
    log_path = job_dir / "render.log"
    command = [
        bpy.app.binary_path,
        "--background",
        "--factory-startup",
        "--disable-autoexec",
        "--python-exit-code", "1",
        str(snapshot),
        "--python",
        str(script),
    ]
    started = _now()
    if total_frames > 1:
        output_path = job_dir / ("animation.mp4" if output_format == "MP4" else "frames")
        kind = "render_animation"
    else:
        output_path = job_dir / "render.png"
        kind = "render"
    progress = {"frames_done": 0, "frames_total": total_frames, "percent": 0.0, "frame": frame_start}
    queued = running is not None or bool(queued_before)
    record = {
        "creator": client_context.snapshot(),
        "job_id": job_id,
        "kind": kind,
        "status": "queued",
        "created_at": started,
        "queued_at": started if queued else None,
        "started_at": None,
        "finished_at": None,
        "pid": None,
        "source_file": source_path,
        "snapshot": str(snapshot),
        "log_path": str(log_path),
        "output_path": str(output_path),
        "command": command,
        "progress": progress,
        "params": config,
        "timeout_seconds": max(10, min(int(timeout_seconds), 86400)),
        "deadline": None,
        "current_filepath_unchanged": (bpy.data.filepath or None) == source_path,
        "scene_revision": _scene_revision(),
        "result": None,
        "error": None,
    }
    _create_record(record)
    if queued:
        _schedule_queue_timer()
        data = {
            "job": _public_record(record),
            "job_dir": str(job_dir),
            "command": command,
            "queued": True,
            "queue_position": len(queued_before) + 1,
            "note": "Queued behind the active job; it starts when the child Blender is free.",
        }
        return _result(envelope(request_id, "complete", data, []))
    record = _launch(record)
    if record.get("status") == "failed":
        return _error(
            "CAPABILITY_UNAVAILABLE",
            record.get("error") or "Could not start the child Blender",
            {"job_id": job_id},
            request_id,
        )
    data = {
        "job": _public_record(record),
        "job_dir": str(job_dir),
        "command": command,
        "queued": False,
        "queue_position": 0,
        "note": "Rendering runs in a child Blender process from a temp snapshot; the open file was not saved or replaced.",
    }
    return _result(envelope(request_id, "complete", data, []))


EXPORT_FORMATS = ("glb", "gltf", "fbx", "usd", "usdc", "usdz", "stl", "obj")


def submit_export_job(format="glb", target_scope="scene", object_names=None, apply_modifiers=True, export_animations=True, timeout_seconds=DEFAULT_TIMEOUT, queue=False):
    request_id = _request()
    blocked = worker_admission.blocker("legacy_render")
    if blocked:
        return _error("BUSY", blocked, {}, request_id)
    fmt = str(format or "glb").lower().strip(".")
    target_scope = str(target_scope or "scene")
    if fmt not in EXPORT_FORMATS:
        return _error("INVALID_INPUT", f"Unsupported export format: {fmt}", {"formats": list(EXPORT_FORMATS)}, request_id)
    if target_scope not in {"scene", "selected", "named"}:
        return _error("INVALID_INPUT", "target_scope must be scene, selected or named", {}, request_id)
    names = [str(name) for name in (object_names or [])]
    if target_scope == "named" and not names:
        return _error("INVALID_INPUT", "target_scope='named' requires object_names", {}, request_id)
    running = _running_job()
    queued_before = _queued_records()
    if (running is not None or queued_before) and not queue:
        active = running or queued_before[0]
        return _error(
            "BUSY",
            "A render/export job is already running or queued; pass queue=true to append",
            {"job_id": active.get("job_id"), "status": active.get("status")},
            request_id,
        )
    JOB_ROOT.mkdir(parents=True, exist_ok=True)
    job_id = uuid.uuid4().hex[:16]
    job_dir = _job_path(job_id)
    job_dir.mkdir(parents=True, exist_ok=False)
    snapshot = job_dir / "scene.blend"
    source_path = bpy.data.filepath or None
    try:
        bpy.ops.wm.save_as_mainfile(filepath=str(snapshot), copy=True)
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not save the export snapshot: {type(exc).__name__}: {exc}", {"job_id": job_id}, request_id)
    if not snapshot.is_file():
        return _error("CAPABILITY_UNAVAILABLE", "Blender did not write the export snapshot", {"job_id": job_id}, request_id)
    config = {
        "job_dir": str(job_dir),
        "format": fmt,
        "target_scope": target_scope,
        "object_names": names,
        "apply_modifiers": bool(apply_modifiers),
        "export_animations": bool(export_animations),
    }
    script = job_dir / "export_job.py"
    script.write_text("CONFIG_JSON = " + repr(json.dumps(config)) + "\n" + EXPORT_SCRIPT, encoding="utf-8")
    log_path = job_dir / "export.log"
    command = [
        bpy.app.binary_path,
        "--background",
        "--factory-startup",
        "--disable-autoexec",
        "--python-exit-code", "1",
        str(snapshot),
        "--python",
        str(script),
    ]
    started = _now()
    queued = running is not None or bool(queued_before)
    record = {
        "creator": client_context.snapshot(),
        "job_id": job_id,
        "kind": "export",
        "status": "queued",
        "created_at": started,
        "queued_at": started if queued else None,
        "started_at": None,
        "finished_at": None,
        "pid": None,
        "source_file": source_path,
        "snapshot": str(snapshot),
        "log_path": str(log_path),
        "output_path": str(job_dir / ("export." + fmt)),
        "command": command,
        "progress": {"frames_done": 0, "frames_total": 1, "percent": 0.0},
        "params": config,
        "timeout_seconds": max(10, min(int(timeout_seconds), 86400)),
        "deadline": None,
        "current_filepath_unchanged": (bpy.data.filepath or None) == source_path,
        "scene_revision": _scene_revision(),
        "result": None,
        "error": None,
    }
    _create_record(record)
    if queued:
        _schedule_queue_timer()
        data = {
            "job": _public_record(record),
            "job_dir": str(job_dir),
            "command": command,
            "queued": True,
            "queue_position": len(queued_before) + 1,
            "note": "Queued behind the active job; it starts when the child Blender is free.",
        }
        return _result(envelope(request_id, "complete", data, []))
    record = _launch(record)
    if record.get("status") == "failed":
        return _error(
            "CAPABILITY_UNAVAILABLE",
            record.get("error") or "Could not start the child Blender",
            {"job_id": job_id},
            request_id,
        )
    data = {
        "job": _public_record(record),
        "job_dir": str(job_dir),
        "command": command,
        "queued": False,
        "queue_position": 0,
        "note": "Export runs in a child Blender process from a temp snapshot; the open file was not saved or replaced.",
    }
    return _result(envelope(request_id, "complete", data, []))


def _public_record(record):
    if record is None:
        return None
    return {
        key: record.get(key)
        for key in (
            "job_id", "creator", "kind", "status", "created_at", "queued_at", "started_at", "finished_at",
            "pid", "source_file", "snapshot", "log_path", "output_path", "progress",
            "params", "timeout_seconds", "current_filepath_unchanged", "scene_revision",
            "result", "error",
        )
    }


def get_render_job(job_id):
    request_id = _request()
    record = _read_record(str(job_id))
    if record is None:
        return _error("JOB_NOT_FOUND", f"Render job '{job_id}' not found", {}, request_id)
    client_context.require_record_owner(record)
    record = _refresh(record)
    was_queued = record.get("status") == "queued"
    _start_next_queued()
    if was_queued:
        record = _read_record(record["job_id"]) or record
    return _result(envelope(request_id, "complete", {"job": _public_record(record), "job_dir": str(_job_path(record["job_id"]))}, []))


def list_render_jobs(limit=20, status=""):
    request_id = _request()
    limit = max(1, min(int(limit), MAX_LIST))
    records = []
    if JOB_ROOT.is_dir():
        for path in JOB_ROOT.iterdir():
            if not path.is_dir():
                continue
            record = _read_record(path.name)
            if record is None:
                continue
            if not client_context.is_record_owner(record):continue
            record = _refresh(record)
            if status and record.get("status") != status:
                continue
            records.append(record)
    records.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    data = {
        "count": len(records[:limit]),
        "total": len(records),
        "truncated": len(records) > limit,
        "jobs": [_public_record(record) for record in records[:limit]],
        "job_root": str(JOB_ROOT),
        "note": "Status is refreshed from child processes and result.json files; running_unattached means the bridge lost process ownership.",
    }
    return _result(envelope(request_id, "complete", data, []))


def cancel_render_job(job_id):
    request_id = _request()
    record = _read_record(str(job_id))
    if record is None:
        return _error("JOB_NOT_FOUND", f"Render job '{job_id}' not found", {}, request_id)
    client_context.require_record_owner(record)
    record = _refresh(record)
    if _recovery_resolved(record):
        return _result(envelope(request_id,"complete",{'job':_public_record(record),'cancelled':False,'resolution_state':'resolved_retained'},[]))
    _writer_guard(record)
    if record.get("status") == "queued":
        record["status"] = "cancelled"
        record["finished_at"] = _now()
        record["error"] = "Cancelled before start"
        _write_record(record)
        _start_next_queued()
        return _result(envelope(request_id, "complete", {"job": _public_record(record), "cancelled": True}, []))
    if record.get("status") in TERMINAL:
        _start_next_queued()
        return _result(envelope(request_id, "complete", {"job": _public_record(record), "cancelled": False, "note": "Job already finished."}, []))
    if record.get("status") == "running_unattached":
        return _error(
            "CAPABILITY_UNAVAILABLE",
            "Original child ownership and technical exit evidence are unavailable",
            {"job": _public_record(record)},
            request_id,
        )
    process = ACTIVE.get(record["job_id"])
    if process is None or not _owned_association(record,process):
        return _error("CAPABILITY_UNAVAILABLE", "Original child ownership is unavailable", {"job":_public_record(record)}, request_id)
    if process.poll() is not None:
        record = _refresh(record)
        return _result(envelope(request_id, "complete", {"job": _public_record(record), "cancelled": False, "note": "Job is no longer running."}, []))
    try:
        _stop_owned(process)
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {"job": _public_record(record)}, request_id)
    record["status"] = "cancelled"
    record["finished_at"] = _now()
    record["exit_code"] = process.returncode
    record["error"] = "Cancelled by request"
    _write_record(record,owned=process)
    _project_compat_terminal(record,process)
    _start_next_queued()
    return _result(envelope(request_id, "complete", {"job": _public_record(record), "cancelled": True}, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "submit_render_job": {
        "fn": submit_render_job,
        "description": "Save a temp snapshot of the current scene and render one frame, a PNG frame sequence, or an MP4 in a child Blender process. Durable job record and per-frame progress; one child runs at a time, and queue=true appends instead of returning BUSY; the open file is not saved.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "frame": {"type": "integer", "minimum": 0, "default": 0},
                "frame_end": {"type": "integer", "minimum": 0, "default": 0},
                "step": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 1},
                "width": {"type": "integer", "minimum": 0, "maximum": 8192, "default": 0},
                "height": {"type": "integer", "minimum": 0, "maximum": 8192, "default": 0},
                "samples": {"type": "integer", "minimum": 0, "maximum": 4096, "default": 0},
                "engine": {"type": "string", "default": ""},
                "transparent": {"type": "boolean", "default": False},
                "format": {"type": "string", "enum": ["PNG", "MP4"], "default": "PNG"},
                "timeout_seconds": {"type": "integer", "minimum": 10, "maximum": 86400, "default": DEFAULT_TIMEOUT},
                "queue": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "get_render_job": {
        "fn": get_render_job,
        "description": "Read an owned child job record and refresh its status from the child process/result file, including output path and errors.",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string", "minLength": 1}},
            "required": ["job_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "list_render_jobs": {
        "fn": list_render_jobs,
        "description": "List durable render, export and ProPBR jobs from the bridge temp folder, newest first, with optional status filter and refreshed state.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST, "default": 20},
                "status": {"type": "string", "default": ""},
            },
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "submit_export_job": {
        "fn": submit_export_job,
        "description": "Save a temp snapshot and export the scene/selected/named objects to GLB, GLTF, FBX, USD, USDC, USDZ, STL or OBJ in a child Blender process. Durable job record; shares the one-child guard, and queue=true appends instead of returning BUSY.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "format": {"type": "string", "enum": list(EXPORT_FORMATS), "default": "glb"},
                "target_scope": {"type": "string", "enum": ["scene", "selected", "named"], "default": "scene"},
                "object_names": {"type": "array", "items": {"type": "string"}, "default": []},
                "apply_modifiers": {"type": "boolean", "default": True},
                "export_animations": {"type": "boolean", "default": True},
                "timeout_seconds": {"type": "integer", "minimum": 10, "maximum": 86400, "default": DEFAULT_TIMEOUT},
                "queue": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "cancel_render_job": {
        "fn": cancel_render_job,
        "description": "Cancel a child job owned by this bridge instance. An unattached child after a bridge reload cannot be safely cancelled here; the recorded pid is returned.",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string", "minLength": 1}},
            "required": ["job_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    },
}
