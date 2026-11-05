# SPDX-License-Identifier: GPL-3.0-or-later
"""Typed translation in a copy, durable outcomes, exclusive NEW blend publication.

Local journal authentication detects accidental/foreign record changes; this is
not an OS sandbox against trusted local Python or an owner who can read the keys.
"""
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import threading
import time
import uuid

import bpy

from .. import client_context

from . import candidate_state as state, candidate_store as journal, worker_admission, candidate_config, candidate_control
from .contract import _error, _request, _result
from .vision_contract import envelope

ROOT_ENV = "BLENDER_AI_BRIDGE_CANDIDATE_ROOT"
EPOCH = uuid.uuid4().hex
TOKENS = {}
ACTIVE = {}
_STORE = None
TIMEOUT = 120
LOG_LIMIT = 1024 * 1024
MAX_TOKENS = 32
MAX_JOB_BYTES = 512 * 1024 * 1024
TERMINAL = {"verified", "rejected", "failed", "accepted", "cancelled"}


class Refusal(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def _storage_root():
    try:
        raw = os.environ[ROOT_ENV] if ROOT_ENV in os.environ else candidate_config.get_root()
    except (ValueError, OSError) as exc:
        raise Refusal("CONFIG_INVALID", str(exc)) from exc
    try:
        return candidate_config.absolute_root(raw)
    except (ValueError, OSError) as exc:
        raise Refusal("CONFIG_REQUIRED", "Choose an absolute persistent candidate storage directory in addon preferences or " + ROOT_ENV) from exc


def store():
    global _STORE
    root = _storage_root()
    if _STORE is not None and root != _STORE.root:
        raise Refusal("CONFIG_CHANGED_RESTART_REQUIRED", "Candidate storage changed; finish existing work and restart Blender. No storage migration is performed")
    if _STORE is None:
        _STORE = journal.Store(root)
    return _STORE


def _unresolved(db):
    from . import recovery
    for record in db.records():
        if recovery.resolved(db.root, db.key, "candidate", record["job_id"], record):
            continue
        if record["kind"] == "translate" and record["state"] in {"preparing", "running", "cancelling", "publishing", "interrupted"}:
            return "Candidate task " + record["job_id"] + " is " + record["state"]
    return None


def validate_storage_change(previous):
    """Changing UI configuration may never hide an unresolved prior journal."""
    if ACTIVE:
        raise Refusal("BUSY", "Candidate worker is active; storage cannot be changed")
    roots = {_STORE.root} if _STORE is not None else set()
    if ROOT_ENV in os.environ:
        roots.add(_storage_root())
    if previous:
        if not Path(previous).is_absolute():
            raise Refusal("CONFIG_INVALID", "Previous candidate storage is not absolute; repair its configuration explicitly")
        roots.add(Path(previous).resolve())
    for root in roots:
        if not root.exists():
            continue
        db = _STORE if _STORE is not None and _STORE.root == root else journal.Store(root)
        reason = _unresolved(db)
        if reason:
            raise Refusal("BUSY", reason + "; resolve the old journal before changing storage")


def _success(data):
    return _result(envelope(_request(), "complete", data, []))


def _tool(fn):
    def call(**kwargs):
        try:
            return _success(fn(**kwargs))
        except state.Unsupported as exc:
            return _error("UNSUPPORTED", str(exc))
        except Refusal as exc:
            return _error(exc.code, str(exc))
        except (ValueError, KeyError, OSError) as exc:
            code = "JOB_OWNER_MISMATCH" if str(exc) == "JOB_OWNER_MISMATCH" else ("CONFLICT" if "CONFLICT" in str(exc) else "INTEGRITY_ERROR")
            return _error(code, str(exc))
    return call


def _identity():
    return {"epoch": EPOCH, "scene_pointer": bpy.context.scene.as_pointer(),
            "source_filepath": bpy.data.filepath, "is_dirty": bool(bpy.data.is_dirty)}


def _source(record):
    if record.get("source", {}).get("epoch") != EPOCH:
        raise Refusal("RESTART_REQUIRES_REVALIDATION", "Source document identity changed; automatic rebinding is forbidden")
    if _identity() != record["source"] or state.digest(state.collect(bpy)) != record["before_sha256"]:
        raise Refusal("STALE_SOURCE", "Exact supported live source state changed")


def _save_handlers():
    for name in ("save_pre", "save_post", "save_post_fail"):
        if getattr(bpy.app.handlers, name, ()):
            raise Refusal("UNSUPPORTED", "Custom save handlers are unsupported: " + name)


@_tool
def candidate_inspect():
    measured = state.collect(bpy)
    _save_handlers()
    token = uuid.uuid4().hex
    if len(TOKENS) >= MAX_TOKENS:
        TOKENS.pop(next(iter(TOKENS)))
    TOKENS[token] = {"principal_id":client_context.owner_key(),"source": _identity(), "before": measured, "before_sha256": state.digest(measured)}
    return {"source_token": token, "supported_state_version": state.VERSION,
            "source_state_sha256": state.digest(measured), "eligible_targets": [o["name"] for o in measured["objects"]],
            "bounds": {"max_objects": state.MAX_OBJECTS, "max_vertices_per_mesh": state.MAX_VERTICES,
                       "max_elements": state.MAX_ELEMENTS}, "live_state_changed": False}


def _blocker():
    if ACTIVE:
        from . import recovery
        for identifier, owned in tuple(ACTIVE.items()):
            if (owned["process"].poll() is None or owned["reader"].is_alive() or _STORE is None
                    or not recovery.resolved(_STORE.root, _STORE.key, "candidate", identifier, _STORE.read(identifier))):
                return "Candidate worker ownership has not been released"
    try:
        # Admission and lifecycle service always retain the pinned old journal,
        # even when a preference/environment edit makes new calls refuse.
        if _STORE is not None:
            return _unresolved(_STORE)
        try:
            root = _storage_root()
        except Refusal as exc:
            if exc.code == "CONFIG_REQUIRED":
                return None
            raise
        if root.exists():
            return _unresolved(journal.Store(root))
    except (ValueError, OSError) as exc:
        return "Unresolved candidate journal: " + str(exc)
    return None


worker_admission.register("candidate", _blocker)


def _admit():
    reason = _blocker() or worker_admission.blocker("candidate")
    if reason:
        raise Refusal("BUSY", reason)


def _drain(pipe, path):
    remaining = LOG_LIMIT
    try:
        with path.open("xb") as log:
            while True:
                chunk = pipe.read(8192)
                if not chunk:
                    break
                if remaining:
                    log.write(chunk[:remaining])
                    remaining -= min(remaining, len(chunk))
    finally:
        pipe.close()


def _reap(owned, stop=False):
    process = owned["process"]
    if stop and process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=3)
    owned["reader"].join(timeout=3)
    if owned["reader"].is_alive():
        raise Refusal("OWNERSHIP_UNKNOWN", "Child log reader did not finish after process exit")
    return process.returncode


def _launch(db, record):
    from .. import principal_auth
    principal_auth.validate_actor(record.get("creator") or {})
    from . import recovery
    record["producer_epoch"] = EPOCH
    directory = db.directory(record["job_id"])
    command = [bpy.app.binary_path, "--background", "--factory-startup", "--disable-autoexec",
               "--python-exit-code", "1", "--python", str(Path(__file__).with_name("candidate_worker.py")),
               "--", str(directory / "config.json")]
    temporary = directory / "tmp"
    temporary.mkdir(exist_ok=True)
    env = dict(os.environ, TEMP=str(temporary), TMP=str(temporary), TMPDIR=str(temporary))
    process = subprocess.Popen(command, cwd=str(directory), shell=False, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
        creationflags=0x08000000 if os.name == "nt" else 0)
    reader = threading.Thread(target=_drain, args=(process.stdout, directory / "worker.log"),
                              name="bridge-candidate-log", daemon=True)
    owned = {"process": process, "reader": reader, "deadline": time.monotonic() + TIMEOUT}
    owned["recovery_origin"] = recovery._candidate_origin(EPOCH, db, record)
    ACTIVE[record["job_id"]] = owned
    try:
        reader.start()
        record.update(state="running", pid=process.pid)
        db.write(record)
    except Exception:
        if reader.ident is not None:
            _reap(owned, stop=True)
        else:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
            process.stdout.close()
        ACTIVE.pop(record["job_id"], None)
        raise


def _save_copy(path):
    return bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True)


@_tool
def candidate_translate(source_token, target, delta_xyz, operation_key):
    change = state.delta(delta_xyz)
    db = store()
    payload = {"source_token": source_token, "target": target, "delta_xyz": change}
    # Reserve/replay happens before token lookup: reload can inspect a durable
    # same-key outcome even though its old source token is no longer in memory.
    for old in db.records():
        if old["kind"] == "translate" and old["operation_key"] == operation_key and old.get("client_key", "") == client_context.owner_key():
            existing, _ = db.reserve("translate", operation_key, payload, client_key=client_context.owner_key())
            return _public(_refresh(db, existing))
    _admit()
    if source_token not in TOKENS:
        raise Refusal("STALE_SOURCE", "Unknown or expired source token; inspect again")
    token = TOKENS[source_token]
    if token.get("principal_id")!=client_context.owner_key():raise Refusal("SOURCE_TOKEN_OWNER_MISMATCH","Source token belongs to another principal")
    _source(token)
    _save_handlers()
    state.expected_translation(token["before"], target, change)
    record, _ = db.reserve("translate", operation_key, payload, client_key=client_context.owner_key())
    record.update(creator=client_context.snapshot(), **token, target=target, delta_xyz=change, verdict="not_verified",
                  job_secret=secrets.token_hex(32), nonce=uuid.uuid4().hex)
    db.write(record)
    directory = db.directory(record["job_id"])
    snapshot = directory / "source.blend"
    try:
        saved = _save_copy(snapshot)
        if saved != {"FINISHED"} or not snapshot.is_file() or not snapshot.stat().st_size:
            raise Refusal("SNAPSHOT_FAILED", "Snapshot save did not finish and write a new file")
        _source(record)
        if snapshot.stat().st_size > MAX_JOB_BYTES:
            raise Refusal("UNSUPPORTED", "Snapshot exceeds file byte budget")
        record["snapshot_sha256"] = journal.sha(snapshot)
        config = {k: record[k] for k in ("job_id", "nonce", "job_secret", "before", "target", "delta_xyz", "snapshot_sha256")}
        journal.atomic(directory / "config.json", config)
        record["config_sha256"] = journal.sha(directory / "config.json")
        db.write(record)
        _launch(db, record)
    except Exception as exc:
        record.update(state="failed", error=str(exc))
        db.write(record)
        raise
    return _public(record)


def _validate_result(db, record):
    directory = db.directory(record["job_id"])
    result_path = directory / "result.json"
    result = journal.verify(journal.read_json(result_path), bytes.fromhex(record["job_secret"]))
    if (result.get("job_id") != record["job_id"] or result.get("nonce") != record["nonce"]
            or result.get("config_sha256") != record["config_sha256"]
            or journal.sha(directory / "config.json") != record["config_sha256"]
            or journal.sha(directory / "source.blend") != record["snapshot_sha256"]):
        raise Refusal("INTEGRITY_ERROR", "Result/config/snapshot identity mismatch")
    candidate = directory / "candidate.blend"
    if not result.get("ok"):
        raise Refusal("VERIFICATION_FAILED", result.get("error", "Worker rejected the candidate"))
    if candidate.stat().st_size > MAX_JOB_BYTES or journal.sha(candidate) != result.get("candidate_sha256"):
        raise Refusal("INTEGRITY_ERROR", "Candidate file hash mismatch")
    measurement = state.verify_translation(record["before"], result["after"], record["target"], record["delta_xyz"])
    if not measurement["verified"] or measurement != result["measurement"]:
        raise Refusal("VERIFICATION_FAILED", "Independent expected-state comparison refused the report")
    return result, journal.sha(result_path)


def _retained_recovery(db, record):
    from . import recovery
    if not recovery.resolved(db.root, db.key, "candidate", record["job_id"], record):
        return None
    owned = ACTIVE.get(record["job_id"])
    if owned is not None:
        # A receipt never substitutes for releasing our actual process/pipe resources.
        owned["process"].wait(timeout=0)
        owned["reader"].join(timeout=0)
        if owned["reader"].is_alive():
            raise Refusal("OWNERSHIP_UNKNOWN", "Original candidate drainer is pending")
        if ACTIVE.get(record["job_id"]) is owned:
            ACTIVE.pop(record["job_id"])
    return dict(record, resolution_state="resolved_retained")


def _refresh(db, record):
    retained = _retained_recovery(db, record)
    if retained is not None:
        return retained
    if record["state"] in {"cancelling", "cancelled"}:
        return candidate_control.refresh_cancel(db, record, ACTIVE, Refusal)
    if record["state"] != "running":
        return record
    owned = ACTIVE.get(record["job_id"])
    if owned is None:
        record.update(state="interrupted", verdict="not_verified", error="OWNERSHIP_UNKNOWN: process ownership was lost; no automatic rerun")
        db.write(record)
        return record
    process = owned["process"]
    timed_out = time.monotonic() > owned["deadline"]
    if process.poll() is None and not timed_out:
        return record
    if process.poll() is not None:
        # Process exit and pipe EOF can race; keep ownership while the reader drains.
        exit_code = process.wait(timeout=0)
        owned["reader"].join(timeout=0)
        if owned["reader"].is_alive():
            return record
    else:
        exit_code = _reap(owned, stop=timed_out)
    ACTIVE.pop(record["job_id"], None)
    record["exit_code"] = exit_code
    try:
        if timed_out or exit_code != 0:
            raise Refusal("CHILD_FAILED", "Child timed out" if timed_out else "Child exited with " + str(exit_code))
        result, report_sha = _validate_result(db, record)
        record.update(state="verified", verdict="verified", result_sha256=report_sha,
            candidate_sha256=result["candidate_sha256"], measurement=result["measurement"])
    except (ValueError, OSError, KeyError) as exc:
        record.update(state="rejected", verdict="rejected", error=str(exc))
    db.write(record)
    return record


def _public(record):
    return {k: record[k] for k in ("job_id", "creator", "state", "verdict", "target", "delta_xyz", "error", "exit_code",
        "result_sha256", "candidate_sha256", "measurement", "output_path", "publication_reconciled",
        "cancel_requested", "cancel_phase", "cancel_error", "resolution_state") if k in record}


def _reconcile(db, record):
    intent = db.read(record["accept_id"])
    path = Path(intent["payload"]["output_path"])
    if intent["state"] in {"publishing", "accepted"} and path.exists():
        if not path.is_file() or journal.sha(path) != record["candidate_sha256"]:
            raise Refusal("PUBLICATION_UNKNOWN", "Publication path exists with unexpected bytes; no retry")
        intent.update(state="accepted", publication_reconciled=True)
        db.write(intent)
        record.update(state="accepted", output_path=str(path), publication_reconciled=True)
        db.write(record)
    return record


@_tool
def candidate_status(job_id):
    db = store()
    record=db.read(job_id)
    client_context.require_record_owner(record)
    record = _refresh(db,record)
    if record["state"] == "publishing" and record.get("resolution_state") != "resolved_retained":
        record = _reconcile(db, record)
    if record["state"] in {"verified", "accepted"}:
        _validate_result(db, record)
    result = _public(record)
    result["source_session_matches"] = record.get("source", {}).get("epoch") == EPOCH
    result["artifact_directory"] = str(db.directory(job_id))
    return result


@_tool
def candidate_list(limit=20, after_job_id=""):
    return candidate_control.list_jobs(store(), ACTIVE, EPOCH, Refusal, limit, after_job_id,owner_filter=client_context.is_record_owner)


@_tool
def candidate_cancel(job_id):
    db = store()
    try:
        db.directory(job_id)
    except ValueError as exc:
        raise Refusal("INVALID_INPUT", str(exc)) from exc
    record=db.read(job_id)
    client_context.require_record_owner(record)
    retained = _retained_recovery(db, record)
    record = retained if retained is not None else candidate_control.cancel_job(db, record, ACTIVE, _refresh, Refusal)
    result = _public(record)
    result["cancellation_outcome"] = ("cancelled" if record["state"] == "cancelled" else
        "pending" if record["state"] in {"running", "cancelling"} else
        "unconfirmed" if record["state"] == "interrupted" else "already_finished")
    return result


def _output(db, record, raw):
    path = Path(raw)
    if not path.is_absolute() or path.suffix.lower() != ".blend":
        raise Refusal("INVALID_INPUT", "output_path must be an absolute NEW .blend path")
    path = path.resolve()
    source = record["source"].get("source_filepath")
    if (path == db.root or db.root in path.parents
            or (source and path == Path(source).resolve())):
        raise Refusal("INVALID_INPUT", "Source path and internal job/storage paths cannot be publication destinations")
    if not path.parent.is_dir():
        raise Refusal("INVALID_INPUT", "Output parent directory must already exist")
    return path


@_tool
def candidate_accept(job_id, expected_result_sha256, output_path, operation_key):
    db = store()
    record=db.read(job_id)
    client_context.require_record_owner(record)
    from . import recovery
    if recovery.resolved(db.root, db.key, "candidate", job_id, record):
        raise Refusal("RECOVERY_RETAINED", "Recovery preserves this source; publication is not authorized")
    record = _refresh(db,record)
    if record.get("cancel_requested") or record["state"] in {"cancelling", "cancelled", "interrupted"}:
        raise Refusal("NOT_VERIFIED", "Cancelled or interrupted work cannot be published")
    path = _output(db, record, output_path)
    payload = {"job_id": job_id, "expected_result_sha256": expected_result_sha256, "output_path": str(path)}
    result, report_sha = _validate_result(db, record)
    if report_sha != expected_result_sha256 or record.get("result_sha256") != report_sha:
        raise Refusal("INTEGRITY_ERROR", "Expected report hash does not match verified receipt")
    if record["state"] == "publishing":
        record = _reconcile(db, record)
    intent, fresh = db.reserve("accept", operation_key, payload, client_key=client_context.owner_key())
    if record["state"] == "accepted":
        if record.get("output_path") != str(path) or not path.is_file() or journal.sha(path) != record["candidate_sha256"]:
            raise Refusal("CONFLICT", "Task already accepted at another path or published file changed")
        return _public(record)
    if record["state"] != "verified":
        raise Refusal("NOT_VERIFIED", "Only a verified task can be accepted")
    _source(record)
    if not fresh and intent["state"] != "preparing":
        raise Refusal("PUBLICATION_UNKNOWN", "Existing publication intent cannot be blindly retried")
    if path.exists():
        raise Refusal("OUTPUT_EXISTS", "Publication destination already exists; overwrite is forbidden")
    stage = path.with_name("." + path.name + ".candidate-" + uuid.uuid4().hex + ".stage")
    try:
        with (db.directory(job_id) / "candidate.blend").open("rb") as source, stage.open("xb") as target:
            shutil.copyfileobj(source, target)
            target.flush()
            os.fsync(target.fileno())
        if journal.sha(stage) != record["candidate_sha256"]:
            raise Refusal("INTEGRITY_ERROR", "Staged candidate bytes differ")
        intent.update(state="publishing", stage=str(stage), candidate_sha256=record["candidate_sha256"])
        db.write(intent)
        record.update(state="publishing", accept_id=intent["job_id"])
        db.write(record)
        _source(record)
        # No unsafe fallback: os.link is exclusive on supported filesystems.
        os.link(stage, path)
        intent.update(state="accepted")
        db.write(intent)
        record.update(state="accepted", output_path=str(path))
        db.write(record)
    except FileExistsError:
        raise Refusal("OUTPUT_EXISTS", "Publication destination appeared; overwrite refused")
    finally:
        stage.unlink(missing_ok=True)
    return _public(record)


def invalidate(*_args):
    global EPOCH
    EPOCH = uuid.uuid4().hex
    TOKENS.clear()


def tick():
    if ACTIVE:
        db = _STORE if _STORE is not None else store()
        for job_id in list(ACTIVE):
            try:
                _refresh(db, db.read(job_id))
            except (ValueError, OSError, subprocess.TimeoutExpired):
                # Never lose the only process handle on a journal/stop failure.
                # Admission stays blocked; after repair a later tick can settle it.
                owned = ACTIVE.get(job_id)
                if owned:
                    try:
                        # A failed durable write must not trigger blocking cleanup.
                        # Keep the handle/admission until later nonblocking servicing.
                        owned["process"].poll()
                        owned["reader"].join(timeout=0)
                    except (ValueError, OSError, subprocess.TimeoutExpired):
                        pass
    return .25


def shutdown():
    invalidate()
    if ACTIVE:
        db = _STORE if _STORE is not None else store()
        for job_id, owned in list(ACTIVE.items()):
            _reap(owned, stop=True)
            record = db.read(job_id)
            if _retained_recovery(db, record) is not None:
                continue
            if record.get("cancel_requested"):
                record.update(state="cancelled", verdict="not_verified", cancel_phase="stopped",
                              exit_code=owned["process"].returncode)
                record.pop("cancel_error", None)
            else:
                record.update(state="failed", verdict="not_verified", error="Addon unregistered; owned child stopped")
            db.write(record)
            ACTIVE.pop(job_id, None)


READ = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
WRITE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
STRING = {"type": "string", "minLength": 1, "maxLength": 128}


def _spec(fn, description, properties, annotations, required=None):
    return {"fn": fn, "description": description,
        "inputSchema": {"type": "object", "properties": properties,
                        "required": list(properties) if required is None else list(required), "additionalProperties": False}, "annotations": annotations}


TOOLS = {
    "candidate_list": _spec(candidate_list, "Page authenticated candidate receipts; historical journal states, not reverified results. No paths, keys, process adoption or automatic recovery.",
        {"limit": {"type": "integer", "minimum": 1, "maximum": 50},
         "after_job_id": {"type": "string", "maxLength": 32}}, READ, required=()),
    "candidate_cancel": _spec(candidate_cancel, "Request nonblocking stop of an owned running candidate; poll candidate_status. Idempotent by job_id. Never kills by stored PID, deletes artifacts, cancels publication or changes the live scene.",
        {"job_id": {"type": "string", "minLength": 32, "maxLength": 32}}, WRITE),
    "candidate_inspect": _spec(candidate_inspect, "Inspect eligibility of bounded native meshes and issue an opaque exact-source token; no live changes.", {}, READ),
    "candidate_translate": _spec(candidate_translate, "Translate one plain mesh only in a child snapshot; durable operation_key, no live merge, no arbitrary code.",
        {"source_token": STRING, "target": STRING,
         "delta_xyz": {"type": "array", "minItems": 3, "maxItems": 3,
                       "items": {"type": "number", "minimum": -1000000, "maximum": 1000000}}, "operation_key": STRING}, WRITE),
    "candidate_status": _spec(candidate_status, "Read durable execution state, independent verification verdict, artifact/report hashes and numeric measurements.", {"job_id": STRING}, READ),
    "candidate_accept": _spec(candidate_accept, "Publish a verified candidate as a NEW .blend exclusively; refuses stale source and overwrite. Never opens or merges the result.",
        {"job_id": STRING, "expected_result_sha256": STRING, "output_path": {"type": "string", "minLength": 1}, "operation_key": STRING}, WRITE),
}
