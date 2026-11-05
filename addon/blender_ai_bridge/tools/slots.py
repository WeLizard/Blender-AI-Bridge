# SPDX-License-Identifier: GPL-3.0-or-later
"""Owned persistent Blender slots. No PID adoption and no subprocess descendants."""
from contextlib import contextmanager
import json
import os
import queue
from pathlib import Path
import shutil
import subprocess
import threading
import time
import uuid
import bpy
from .. import client_context
from . import heavy_admission, slot_config, slot_policy, slot_snapshot, gpu_config
from .slot_store import Store
from .slot_lock import CoordinatorLock
from .candidate_store import atomic, sha, encoded
from .contract import _error, _request, _result
from .vision_contract import envelope

MANAGER = None
INITIALIZATION_ERROR = None
CHILD = None
TERMINAL = {"closed", "failed", "crashed"}
LOG_LIMIT = 1024 * 1024


def child_config(value):
    global CHILD
    CHILD = value


def _drain(pipe, path):
    try:
        with path.open("xb") as target:
            remaining = LOG_LIMIT
            while True:
                chunk = pipe.read(8192)
                if not chunk:
                    break
                if remaining:
                    target.write(chunk[:remaining])
                    remaining -= min(remaining, len(chunk))
    finally:
        pipe.close()


def _public(record):
    fields = (
        "slot_id",
        "state",
        "label",
        "slot_of",
        "slot_owner_client_key",
        "slot_owner_principal_id",
        "expires_at",
        "instance_id",
        "port",
        "pid",
        "created_at",
        "error",
        "exit_code",
        "source_sha256",
        "cleanup_requested",
        "artifacts_retained",
        "version",
    )
    return {key: record.get(key) for key in fields}


def _external_generations(candidate, legacy):
    """CPU-only producer identity/generation snapshot. No journal, artifact, network or bpy IO."""
    db = getattr(candidate, "_STORE", None)
    candidate_generation = getattr(db, "generation", 0)
    legacy_generation = getattr(legacy, "WRITE_GENERATION", 0)
    if candidate_generation % 2 or legacy_generation % 2:
        raise ValueError("SLOT_ADMISSION_STALE: producer write in flight")
    def owners(mapping):
        return tuple(sorted((identifier, id(value), id(value.get("process")) if isinstance(value, dict) else id(value)) for identifier, value in tuple(mapping.items())))
    return (getattr(candidate, "EPOCH", None), id(db), candidate_generation, owners(candidate.ACTIVE),
            str(legacy.JOB_ROOT), legacy_generation, owners(legacy.ACTIVE))


class Manager:
    def __init__(self, root):
        self.root_lease = CoordinatorLock(root)
        try:
            self._initialize(root)
        except Exception:
            if hasattr(self, "stop_event"):
                self.stop_event.set()
            for name in ("thread", "cleanup_thread"):
                thread = getattr(self, name, None)
                if thread is not None and thread.ident is not None:
                    thread.join(timeout=2)
            if hasattr(self, "authority"):
                self.authority.close()
            self.root_lease.close()
            raise

    def _initialize(self, root):
        from .. import server

        self.db = Store(root)
        self.config = slot_config.read()
        self.binary = bpy.app.binary_path
        self.parent_instance = (
            server.STATE.get("instance_id") or "offline-" + uuid.uuid4().hex
        )
        self.active = {}
        self.recovery_generation = 0
        self.recovery_resolutions = {}
        self.recovery_retention = {}
        self.recovery_config_path = slot_config.config_path()
        from .gpu_scheduler import file_identity
        self.recovery_root_identity = file_identity(self.db.root)
        self._refresh_recovery_overlay()
        if self.recovery_error:
            raise ValueError("RECOVERY_EVIDENCE_UNAVAILABLE: original records retained")
        self.cleanup_tasks = {}
        self.cleanup_queue = queue.Queue(maxsize=self.config["max_slots"])
        self.stop_event = threading.Event()
        for record in self.db.records():
            if record["state"] not in TERMINAL and not self._recovery_resolved("slot", record):
                record.update(
                    state="ownership_unknown",
                    error="Previous process handles are unavailable; no adoption or automatic cleanup",
                )
                self.db.write(record)
        for job in self.jobs():
            if job["state"] not in {"completed", "cancelled", "failed", "crashed"} and not self._recovery_resolved("slot_job", job):
                job.update(
                    prior_state=job["state"],
                    state="ownership_unknown",
                    error="Previous task owner handles are unavailable; no cancellation or GPU recovery is inferred",
                )
                self.write_job(job)
        self.copy_records()
        self.authority = heavy_admission.Authority(self.control)
        self.lock = self.authority.lock
        self.authority.guard = self.assert_gpu_known
        shared=gpu_config.require() if gpu_config._STATE is not None else None
        if shared:
            self.authority.configure_shared(shared["scheduler"],shared["owner"].identity)
        self.thread = threading.Thread(
            target=self.service, name="bridge-slot-lifecycle", daemon=True
        )
        self.thread.start()
        self.cleanup_thread = threading.Thread(
            target=self.cleanup_service, name="bridge-slot-cleanup", daemon=True
        )
        self.cleanup_thread.start()

    def copy_directory(self, copy_id):
        self.db.directory(copy_id)
        return self.db.root / "copies" / copy_id

    def read_copy(self, copy_id):
        from .candidate_store import read_json, verify

        return verify(
            read_json(self.db.root / "copy-records" / (copy_id + ".json")), self.db.key
        )

    def verify_copy_replay(self, copy_id):
        """Pin a local artifact consumer; hash large bytes without the control lock."""
        with self.lock:
            record = self.read_copy(copy_id)
            if record.get("cleaned"):
                raise ValueError(
                    "COPY_CLEANED: bundle artifacts were explicitly cleaned"
                )
            if record.get("cleanup_state") in {
                "deleting",
                "ownership_unknown",
                "cleanup_failed",
            }:
                raise ValueError("COPY_CLEANUP_REQUIRED")
            expected = record["snapshot_sha256"]
            nonce = uuid.uuid4().hex
            consumer = {"kind": "copy_verify", "id": copy_id}
            self.cleanup_tasks[nonce] = consumer
        try:
            digest = sha(self.copy_directory(copy_id) / "source.blend")
            with self.lock:
                latest = self.read_copy(copy_id)
                if (
                    self.cleanup_tasks.get(nonce) != consumer
                    or latest.get("cleaned")
                    or latest.get("cleanup_state")
                    in {"deleting", "ownership_unknown", "cleanup_failed"}
                    or latest["snapshot_sha256"] != expected
                ):
                    raise ValueError(
                        "COPY_OWNERSHIP_UNKNOWN: copy changed during replay verification"
                    )
                if digest != expected:
                    raise ValueError("COPY_INTEGRITY_ERROR")
                return latest
        finally:
            with self.lock:
                self.cleanup_tasks.pop(nonce, None)

    def save_copy(self, ttl, operation_key):
        from .candidate_store import signed

        actor = client_context.owner_key()
        if not actor:
            raise ValueError("CLIENT_KEY_REQUIRED")
        with self.lock:
            path, intent, fresh = self.db.operation(
                actor, "copy", operation_key, {"ttl_minutes": ttl}
            )
            if not fresh and intent.get("error"):
                raise ValueError(intent["error"])
            identifier = intent["slot_id"]
            if fresh:
                directory = self.copy_directory(identifier)
                directory.mkdir(parents=True, exist_ok=False)
        if not fresh:
            return self.verify_copy_replay(identifier)
        try:
            lineage = slot_snapshot.live_copy(directory / "source.blend", self.config)
            record = {
                "version": 1,
                "copy_id": identifier,
                "owner_client_key": client_context.identity()["client_key"],
                "owner_principal_id": actor,
                "artifact_kind": "full_scene_bundle",
                "created_at": time.time(),
                "expires_at": time.time() + ttl * 60,
                "snapshot_sha256": lineage["snapshot_sha256"],
                "lineage": lineage,
            }
            (self.db.root / "copy-records").mkdir(exist_ok=True)
            atomic(
                self.db.root / "copy-records" / (identifier + ".json"),
                signed(record, self.db.key),
            )
            intent.update(state="committed", receipt={"copy_id": identifier})
            self.db.receipt(path, intent)
            return record
        except Exception as exc:
            intent.update(state="failed", error=str(exc))
            self.db.receipt(path, intent)
            raise

    def copy_records(self):
        directory = self.db.root / "copy-records"
        return (
            [self.read_copy(path.stem) for path in directory.glob("*.json")]
            if directory.exists()
            else []
        )

    def _refresh_recovery_overlay(self):
        """Materialize verified references outside family; stale refreshes cannot overwrite commits."""
        from . import recovery
        from .candidate_store import read_json, verify
        from .gpu_scheduler import file_identity
        lock = getattr(self, "lock", None)
        if lock is not None:
            with lock: generation = getattr(self, "recovery_generation", 0)
        else: generation = getattr(self, "recovery_generation", 0)
        cache = {}
        try:
            if file_identity(self.db.root) != self.recovery_root_identity:
                raise ValueError("RECOVERY_ROOT_CHANGED")
            with (self.db.root / ".slot-key").open("rb") as handle:
                if handle.read(33) != self.db.key: raise ValueError("RECOVERY_KEY_CHANGED")
            config_digest = recovery._digest({"root": str(self.db.root), "environment": {slot_config.ENV: os.environ.get(slot_config.ENV)}, "files": recovery._config_files([self.recovery_config_path])})
            consumed = count = 0
            for kind, directory in (("slot", self.db.records_dir), ("slot_job", self.db.root / "jobs")):
                if not directory.exists(): continue
                for path in directory.glob("*.json"):
                    count += 1; consumed += path.stat().st_size
                    if count > recovery.MAX_RECEIPTS or consumed > 4 * 1024 * 1024: raise ValueError("RECOVERY_CACHE_BOUND")
                    recovery._safe(self.db.root, path)
                    record = verify(read_json(path, 128 * 1024), self.db.key)
                    identifier = record["slot_id" if kind == "slot" else "job_id"]
                    binding = recovery.Binding(kind, identifier, self.db.root, self.db.key, path, None)
                    receipt = recovery._read_receipt(binding, recovery._digest(record))
                    if receipt is None or receipt["payload"]["snapshot"]["config_digest"] != config_digest: continue
                    if kind == "slot" and receipt["payload"]["snapshot"]["dependencies"] != recovery._slot_dependencies(self.db.root, identifier): continue
                    if recovery.resolved(self.db.root, self.db.key, kind, identifier, record):
                        cache[(kind, identifier)] = recovery._digest(record)
            error = None
        except (OSError, ValueError, KeyError) as exc:
            cache = {}; error = type(exc).__name__
        def publish():
            if getattr(self, "recovery_generation", 0) != generation:
                if error: self.recovery_resolutions, self.recovery_error = {}, error
                return  # Retry outside the mutex on the next service pass.
            retained = dict(getattr(self, "recovery_retention", {}))
            if len(set(retained) | set(cache)) > recovery.MAX_RECEIPTS:
                self.recovery_resolutions, self.recovery_error = {}, "RECOVERY_CACHE_BOUND"
                return
            retained.update(cache)
            self.recovery_retention = retained  # Retention never authorizes entry or cleanup.
            self.recovery_resolutions, self.recovery_error = cache, error
        if lock is None: publish()
        else:
            with lock: publish()

    def _prepare_recovery_reference(self, kind, identifier, digest, task=None):
        from .recovery import MAX_RECEIPTS
        key = (kind, identifier)
        if task is not None and (not isinstance(getattr(self.authority,"queue",None),list) or (self.authority.lease is not None and not isinstance(self.authority.lease,dict))):
            raise ValueError("RECOVERY_EVIDENCE_UNAVAILABLE")
        if key not in getattr(self, "recovery_retention", {}) and len(getattr(self, "recovery_retention", {})) >= MAX_RECEIPTS:
            raise ValueError("RECOVERY_ARCHIVE_FULL")

    def _publish_recovery_reference(self, kind, identifier, digest, task=None):
        key = (kind, identifier)
        self.recovery_retention = {**getattr(self, "recovery_retention", {}), key: digest}
        self.recovery_resolutions = {**getattr(self, "recovery_resolutions", {}), key: digest}
        self.recovery_generation = getattr(self, "recovery_generation", 0) + 1
        self.recovery_error = None
        if task is not None:
            owner, nonce = task
            self.authority.queue[:] = [item for item in self.authority.queue if not (item.get("owner") == owner and item.get("nonce") == nonce and item.get("job_id") == identifier)]
            if self.authority.lease == {"owner":owner,"nonce":nonce}: self.authority.lease = None

    def _recovery_covered(self, kind, record):
        from .recovery import _digest
        identifier = record["slot_id" if kind == "slot" else "job_id"]
        return getattr(self, "recovery_retention", {}).get((kind, identifier)) == _digest(record)

    def _recovery_resolved(self, kind, record):
        from .recovery import _digest
        identifier = record["slot_id" if kind == "slot" else "job_id"]
        if kind == "slot":
            owned = self.active.get(identifier)
            if owned and (owned["process"].poll() is None or (owned.get("reader") is not None and owned["reader"].is_alive())):
                return False
        return getattr(self, "recovery_resolutions", {}).get((kind, identifier)) == _digest(record)

    def admission_state(self):
        """One signed-ledger truth for dispatch, GPU authority and slot admission."""
        global INITIALIZATION_ERROR
        if INITIALIZATION_ERROR:
            raise ValueError("OWNERSHIP_UNKNOWN: " + INITIALIZATION_ERROR)
        try:
            with self.lock:
                slots = self.db.records()
                jobs = self.jobs()
                copies = self.copy_records()
                pending_slots = [
                    record for record in slots if record["state"] not in TERMINAL and not self._recovery_resolved("slot", record)
                ]
                pending_jobs = [
                    record
                    for record in jobs
                    if record["state"]
                    not in {"completed", "cancelled", "failed", "crashed"} and not self._recovery_resolved("slot_job", record)
                ]
                blockers = []
                if getattr(self, "recovery_error", None): blockers.append("recovery evidence unavailable")
                for record in slots:
                    if (record["state"] == "ownership_unknown" or (record["state"] not in TERMINAL and record["state"] != "preparing" and record["slot_id"] not in self.active)) and not self._recovery_resolved("slot", record):
                        blockers.append("unattached slot " + record["slot_id"])
                for record in pending_jobs:
                    if (
                        record["state"] == "ownership_unknown"
                        or record["slot_id"] not in self.active
                    ):
                        blockers.append("unattached task " + record["job_id"])
                for kind, records, key in (
                    ("slot", slots, "slot_id"),
                    ("job", jobs, "job_id"),
                    ("copy", copies, "copy_id"),
                ):
                    for record in records:
                        if (
                            record.get("cleanup_state")
                            in {"deleting", "ownership_unknown"}
                            and record.get("cleanup_nonce") not in self.cleanup_tasks
                        ):
                            blockers.append(
                                "unattached " + kind + " cleanup " + record[key]
                            )
                return {
                    "managed": bool(
                        self.active
                        or pending_slots
                        or pending_jobs
                        or self.cleanup_tasks
                        or self.authority.lease
                        or self.authority.queue
                        or blockers
                    ),
                    "recovery_blockers": tuple(blockers),
                    "nonterminal_slots": tuple(
                        record["slot_id"] for record in pending_slots
                    ),
                    "nonterminal_jobs": tuple(
                        record["job_id"] for record in pending_jobs
                    ),
                }
        except Exception as exc:
            INITIALIZATION_ERROR = type(exc).__name__ + ": " + str(exc)
            raise ValueError(
                "OWNERSHIP_UNKNOWN: signed admission ledger is unreadable"
            ) from exc

    def assert_gpu_known(self):
        state = self.admission_state()
        if state["recovery_blockers"]:
            raise ValueError(
                "OWNERSHIP_UNKNOWN: " + "; ".join(state["recovery_blockers"][:3])
            )

    def unresolved(self):
        return [r for r in self.db.records() if r["state"] not in TERMINAL and not self._recovery_resolved("slot", r)]

    def managed(self):
        return self.admission_state()["managed"]

    def assert_entry(self):
        from . import candidate_tasks, render_jobs, comfy_jobs

        for reason in (candidate_tasks._blocker(), render_jobs._admission_blocker()):
            if reason:
                raise ValueError("SLOT_ADMISSION_REFUSED: " + reason)
        comfy_jobs.assert_slot_entry()

    def open(self, source, label, ttl, operation_key):
        from .. import server
        shared=gpu_config.require() if gpu_config._STATE is not None else None
        actor = client_context.owner_key()
        if not actor:
            raise ValueError("CLIENT_KEY_REQUIRED")
        payload = {"source": source, "label": label, "ttl_minutes": ttl, "gui": False}
        entry_error = None
        entry_generation = None
        candidate_tasks = render_jobs = None
        with self.lock:
            initial_state = self.admission_state()
        if not initial_state["managed"] and not initial_state["recovery_blockers"]:
            from . import candidate_tasks, render_jobs
            try:
                before_entry = _external_generations(candidate_tasks, render_jobs)
                self.assert_entry()  # Proof/artifact/network reads precede the family mutex.
                entry_generation = _external_generations(candidate_tasks, render_jobs)
                if before_entry != entry_generation: raise ValueError("SLOT_ADMISSION_STALE")
            except Exception as exc:
                entry_error = exc  # Replays keep their existing receipt; only fresh admission uses this error.
        with self.lock:
            path, intent, fresh = self.db.operation(
                actor, "open", operation_key, payload
            )
            if not fresh:
                if intent.get("error"):
                    raise ValueError(intent["error"])
                return _public(self.db.read(intent["slot_id"]))
            try:
                state = self.admission_state()
                if state["recovery_blockers"]:
                    raise ValueError(
                        "OWNERSHIP_UNKNOWN: "
                        + "; ".join(state["recovery_blockers"][:3])
                    )
                if not state["managed"]:
                    if entry_error is not None: raise entry_error
                    if entry_generation is None or entry_generation != _external_generations(candidate_tasks, render_jobs):
                        raise ValueError("SLOT_ADMISSION_STALE")
                count = len(state["nonterminal_slots"])
                if count >= self.config["max_slots"]:
                    raise ValueError("SLOT_ADMISSION_REFUSED: slot count limit")
                if source.startswith("copy:"):
                    prepared_copy = self.read_copy(source[5:])
                    if prepared_copy["owner_principal_id"] != actor:
                        raise ValueError("COPY_OWNER_MISMATCH")
                    if prepared_copy.get("cleaned") or prepared_copy.get(
                        "cleanup_state"
                    ) in {"deleting", "cleanup_failed"}:
                        raise ValueError("COPY_CLEANUP_REQUIRED")
                    if time.time() >= prepared_copy["expires_at"]:
                        raise ValueError("COPY_EXPIRED")
                free = slot_config.available_memory_mb()
                if (
                    free
                    < (count + 1) * self.config["reservation_mb"]
                    + self.config["safety_mb"]
                ):
                    raise ValueError(
                        "SLOT_ADMISSION_REFUSED: insufficient measured available RAM"
                    )
            except Exception as exc:
                intent.update(state="failed", error=str(exc))
                self.db.receipt(path, intent)
                raise
            identifier = intent["slot_id"]
            directory = self.db.directory(identifier)
            directory.mkdir(parents=True, exist_ok=False)
            record = {
                "version": 1,
                "slot_id": identifier,
                "state": "preparing",
                "label": label,
                "slot_of": self.parent_instance,
                "slot_owner_client_key": client_context.identity()["client_key"],
                    "slot_owner_principal_id": actor,
                "created_at": time.time(),
                "expires_at": time.time() + ttl * 60,
                "artifacts_retained": True,
            }
            if source.startswith("copy:"):
                record["lineage"] = {"copy_id": source[5:]}
            self.db.write(record)
        try:
            snapshot = directory / "source.blend"
            if source == "live":
                lineage = slot_snapshot.live_copy(snapshot, self.config)
            elif source.startswith("copy:"):
                copy_id = source[5:]
                copy_record = self.read_copy(copy_id)
                if copy_record["owner_principal_id"] != actor:
                    raise ValueError("COPY_OWNER_MISMATCH")
                if copy_record.get("cleaned"):
                    raise ValueError("COPY_CLEANED")
                if time.time() >= copy_record["expires_at"]:
                    raise ValueError("COPY_EXPIRED")
                origin = self.copy_directory(copy_id)
                if sha(origin / "source.blend") != copy_record["snapshot_sha256"]:
                    raise ValueError("COPY_INTEGRITY_ERROR")
                shutil.copyfile(origin / "source.blend", snapshot)
                if (origin / "resources").exists():
                    shutil.copytree(origin / "resources", directory / "resources")
                lineage = {**copy_record["lineage"], "copy_id": copy_id}
            else:
                original = Path(source)
                if (
                    not original.is_absolute()
                    or original.suffix.lower() != ".blend"
                    or not original.is_file()
                ):
                    raise ValueError(
                        "INVALID_INPUT: source must be live or an absolute existing .blend"
                    )
                original = original.resolve()
                if self.db.root == original or self.db.root in original.parents:
                    raise ValueError(
                        "INVALID_INPUT: source cannot be private slot storage"
                    )
                before = (
                    original.stat().st_size,
                    original.stat().st_mtime_ns,
                    sha(original),
                )
                shutil.copyfile(original, snapshot)
                if (
                    before
                    != (
                        original.stat().st_size,
                        original.stat().st_mtime_ns,
                        sha(original),
                    )
                    or sha(snapshot) != before[2]
                ):
                    raise ValueError("SOURCE_CHANGED_DURING_COPY")
                lineage = {
                    "source": {"filepath": str(original)},
                    "original_sha256": before[2],
                    "snapshot_sha256": before[2],
                }
            snapshot_digest = sha(snapshot)
            if snapshot_digest != lineage["snapshot_sha256"]:
                raise ValueError(
                    "SNAPSHOT_INTEGRITY_ERROR: copied snapshot differs from frozen lineage"
                )
            with self.lock:
                control = self.authority.add(identifier)
                config = {
                    "version": 1,
                    "slot_id": identifier,
                    "directory": str(directory),
                    "snapshot_sha256": snapshot_digest,
                    "addon_root": str(Path(__file__).resolve().parents[2]),
                    "control": control,
                    "slot_of": self.parent_instance,
                    "slot_owner_client_key": client_context.identity()["client_key"],
                    "slot_owner_principal_id": actor,
                    "expires_at": record["expires_at"],
                    "watchdog_seconds": self.config["watchdog_seconds"],
                    "limits": self.config,
                    "bundle_manifest": lineage.get("dependencies"),
                    "source_origin": lineage.get("source", {}).get("filepath", ""),
                }
                from .. import principal_auth
                delegated=principal_auth.AUTHORITY.delegate(principal_auth.require(),identifier)
                config['delegated_auth']=delegated
                if shared:
                    config["shared_gpu"]={"root":str(shared["scheduler"].root),"family_epoch":shared["owner"].identity["family_epoch"],"worker_epoch":uuid.uuid4().hex}
                atomic(directory / "config.json", config)
                for name in ("config", "scripts", "datafiles", "extensions", "appdata", "localappdata", "userprofile", "tmp"):
                    (directory / name).mkdir(exist_ok=True)
                env = dict(
                    os.environ,
                    TEMP=str(directory / "tmp"),
                    TMP=str(directory / "tmp"),
                    TMPDIR=str(directory / "tmp"),
                    BLENDER_USER_CONFIG=str(directory / "config"),
                    BLENDER_USER_SCRIPTS=str(directory / "scripts"),
                    BLENDER_USER_DATAFILES=str(directory / "datafiles"),
                    BLENDER_USER_EXTENSIONS=str(directory / "extensions"),
                    APPDATA=str(directory / "appdata"),
                    LOCALAPPDATA=str(directory / "localappdata"),
                    USERPROFILE=str(directory / "userprofile"),
                    BLENDER_AI_BRIDGE_DISCOVERY_DIR=str(server.DISCOVERY_DIR),
                    BLENDER_AI_BRIDGE_OPERATIONS_LOG=str(directory / "operations.jsonl"),
                    BLENDER_AI_BRIDGE_CANDIDATE_ROOT=str(
                        directory / "candidate-journal"
                    ),
                )
                env.pop(slot_config.ENV, None)
                env.pop("BLENDER_AI_BRIDGE_CREDENTIAL_FILE",None)
                if shared: env[gpu_config.ENV]=config["shared_gpu"]["root"]
                command = [
                    self.binary,
                    "--background",
                    "--factory-startup",
                    "--disable-autoexec",
                    "--python-exit-code",
                    "1",
                    "--python",
                    str(Path(__file__).with_name("slot_worker.py")),
                    "--",
                    str(directory / "config.json"),
                ]
                process = subprocess.Popen(
                    command,
                    cwd=str(directory),
                    env=env,
                    shell=False,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    creationflags=0x08000000 if os.name == "nt" else 0,
                )
                reader = threading.Thread(
                    target=_drain,
                    args=(process.stdout, directory / "worker.log"),
                    name="bridge-slot-log",
                    daemon=True,
                )
                self.active[identifier] = {
                    "delegated_auth": delegated,
                    "process": process,
                    "reader": reader,
                    "gpu_identity": ({key:config["shared_gpu"][key] for key in ("family_epoch","worker_epoch")} if shared else None),
                    "deadline": record["expires_at"],
                    "phase": "running",
                    "stop_at": None,
                }
                record.update(
                    state="starting",
                    pid=process.pid,
                    lineage=lineage,
                    source_sha256=config["snapshot_sha256"],
                )
                reader.start()
                self.db.write(record)
                intent["state"] = "committed"
                self.db.receipt(path, intent)
                return _public(record)
        except Exception as exc:
            with self.lock:
                owned = self.active.get(identifier)
                if owned:
                    owned["phase"] = "closing"
                    owned["failure"] = True
                    if owned["reader"].ident is None:
                        owned["process"].stdout.close()
                        owned["reader"] = None
                    record.update(state="closing", error=str(exc))
                else:
                    record.update(state="failed", error=str(exc))
                self.db.write(record)
                intent.update(state="failed", error=str(exc))
                self.db.receipt(path, intent)
            raise

    def private_child_credential(self,principal,identifier):
        from .. import principal_auth
        principal_auth.AUTHORITY.validate(principal)
        with self.lock:
            record=self.db.read(identifier)
            if record.get('slot_owner_principal_id')!=principal['owner_principal_id']:raise ValueError('SLOT_OWNER_MISMATCH')
            owned=self.active.get(identifier)
            if not owned or record['state']!='ready':return None
            issued=owned.get('delegated_auth')
            if not issued:raise ValueError('CREDENTIAL_DELEGATION_UNKNOWN')
            return {'instance_id':record['instance_id'],'host_epoch':record['host_epoch'],
                    'port':record['port'],'credential':issued['credential']}

    def close_slot(self, identifier, cleanup, operation_key, actor):
        with self.lock:
            record = self.db.read(identifier)
            if self._recovery_covered("slot", record): raise ValueError("RECOVERY_RETAINED")
            if record["slot_owner_principal_id"] != actor:
                raise ValueError("SLOT_OWNER_MISMATCH")
            path, intent, fresh = self.db.operation(
                actor,
                "close",
                operation_key,
                {"slot_id": identifier, "cleanup": cleanup},
            )
            if not fresh and intent.get("receipt"):
                return intent["receipt"]
            if record["state"] == "ownership_unknown":
                raise ValueError("OWNERSHIP_UNKNOWN: no process handle")
            if record["state"] not in TERMINAL:
                record.update(state="closing", cleanup_requested=cleanup)
                self.db.write(record)
                owned = self.active.get(identifier)
                if not owned:
                    raise ValueError("OWNERSHIP_UNKNOWN: no process handle")
                owned["phase"] = "closing"
            if (
                cleanup
                and record["state"] in TERMINAL
                and record.get("artifacts_retained", True)
            ):
                self.enqueue_workspace_cleanup(record)
            result = _public(record)
            intent.update(state="committed", receipt=result)
            self.db.receipt(path, intent)
            return result

    def heartbeat(self, identifier, ttl, actor):
        with self.lock:
            record = self.db.read(identifier)
            if self._recovery_covered("slot", record): raise ValueError("RECOVERY_RETAINED")
            if record["slot_owner_principal_id"] != actor:
                raise ValueError("SLOT_OWNER_MISMATCH")
            if identifier not in self.active or record["state"] not in {
                "starting",
                "ready",
            }:
                raise ValueError("SLOT_NOT_ACTIVE")
            record["expires_at"] = time.time() + ttl * 60
            self.active[identifier]["deadline"] = record["expires_at"]
            self.db.write(record)
            return _public(record)

    def control(self, identifier, action, payload):
        from .. import principal_auth
        with self.lock:
            owned=self.active.get(identifier)
            delegated=dict(owned.get('delegated_auth') or {}) if owned else {}
        if not delegated:raise ValueError('CREDENTIAL_DELEGATION_UNKNOWN')
        snapshot={key:value for key,value in delegated.items() if key!='credential'}
        principal=principal_auth.AUTHORITY.validate(snapshot)
        if action=='auth_validate':
            if payload.get('principal_id')!=principal['principal_id'] or payload.get('credential_epoch')!=principal['credential_epoch']:
                raise ValueError('CREDENTIAL_REVOKED')
            return {'valid':True}
        with principal_auth.scope(principal):
            return self._control_authorized(identifier,action,payload)

    def _control_authorized(self, identifier, action, payload):
        if action.startswith("job_"):
            return self.job_control(identifier, action, payload)
        ready_binding = ready_owned = None
        if action == "ready" and self.authority.shared is not None:
            from . import recovery
            with self.lock:
                ready_owned = self.active.get(identifier)
                if ready_owned is None:
                    raise ValueError("SLOT_NOT_ACTIVE")
                expected_owner = dict(ready_owned["gpu_identity"])
            ready_binding = recovery.slot_ready_binding(self.authority.shared, expected_owner)
            if payload.get("gpu_recovery") != ready_binding:
                raise ValueError("GPU_READY_BINDING_MISMATCH")
        with self.lock:
            owned = self.active.get(identifier)
            if not owned or owned["process"].poll() is not None:
                raise ValueError("SLOT_NOT_ACTIVE")
            record = self.db.read(identifier)
            if action == "ping":
                return {
                    "alive": record["state"] != "closing",
                    "expires_at": record["expires_at"],
                }
            if action == "ready":
                if ready_owned is not None and owned is not ready_owned:
                    raise ValueError("SLOT_IDENTITY_MISMATCH")
                if (
                    record["state"] != "starting"
                    or payload.get("pid") != owned["process"].pid
                ):
                    raise ValueError("SLOT_IDENTITY_MISMATCH")
                if self.authority.shared is not None:
                    if payload.get("gpu_identity") != owned.get("gpu_identity"):
                        raise ValueError("GPU_OWNER_IDENTITY_MISMATCH")
                    self.authority.register_shared_owner(identifier,owned["gpu_identity"])
                if ready_binding is not None:
                    from . import recovery
                    from .gpu_scheduler import file_identity
                    stat = os.fstat(self.root_lease.handle.fileno())
                    writer_identity = [stat.st_dev, stat.st_ino]
                    if writer_identity != file_identity(self.db.root / ".coordinator-lock"):
                        raise ValueError("SLOT_COORDINATOR_LOCK_REPLACED")
                    record["recovery_binding"] = dict(ready_binding, writer_lock_identity=writer_identity,
                        writer_root_namespace=recovery._digest([str(self.db.root), file_identity(self.db.root)]))
                record.update(
                    state="ready",
                    instance_id=payload["instance_id"],
                    port=payload["port"],
                    host_epoch=payload["host_epoch"],
                )
                self.db.write(record)
                return {"ready": True}
            if action == "publish":
                if owned.get("publishing"):
                    raise ValueError("PUBLICATION_BUSY")
                owned["publishing"] = True
            else:
                raise ValueError("CONTROL_INVALID: unknown action")
        try:
            return self.publish(identifier, payload)
        finally:
            with self.lock:
                owned["publishing"] = False

    def publish(self, identifier, payload):
        record = self.db.read(identifier)
        if record["state"] != "ready":
            raise ValueError("SLOT_NOT_READY")
        arguments = payload["arguments"]
        destination = Path(arguments["output_path"])
        if not destination.is_absolute() or destination.suffix.lower() != ".blend":
            raise ValueError("INVALID_INPUT: absolute .blend output required")
        destination = destination.resolve()
        original = record.get("lineage", {}).get("source", {}).get("filepath")
        if (
            self.db.root == destination
            or self.db.root in destination.parents
            or (original and destination == Path(original).resolve())
        ):
            raise ValueError("OUTPUT_PATH_FORBIDDEN")
        op, intent, fresh = self.db.operation(
            record["slot_owner_principal_id"],
            "publish",
            arguments["operation_key"],
            {"slot_id": identifier, **arguments},
        )
        if not fresh and intent.get("receipt"):
            receipt = intent["receipt"]
            if not destination.is_file() or sha(destination) != receipt["sha256"]:
                raise ValueError("INTEGRITY_ERROR: published output changed")
            return receipt
        stage = self.db.directory(identifier) / "publish.blend"
        digest = payload["sha256"]
        if not stage.is_file() or sha(stage) != digest:
            raise ValueError("INTEGRITY_ERROR: publication stage")
        if (
            intent.get("state") == "publishing"
            and destination.is_file()
            and sha(destination) == intent.get("sha256")
        ):
            if digest != intent["sha256"]:
                raise ValueError(
                    "OPERATION_CONFLICT: stage changed after publication intent"
                )
            digest = intent["sha256"]
            receipt = {
                "version": 1,
                "output_path": str(destination),
                "sha256": digest,
                "slot_id": identifier,
                "publication_kind": "appendable_datablocks",
                "live_merge": False,
            }
            intent.update(state="committed", receipt=receipt)
            self.db.receipt(op, intent)
            return receipt
        if destination.exists():
            raise ValueError("OUTPUT_EXISTS")
        adjacent = destination.with_name(
            "." + destination.name + ".slot-" + uuid.uuid4().hex + ".stage"
        )
        try:
            with stage.open("rb") as source, adjacent.open("xb") as target:
                shutil.copyfileobj(source, target, 1024 * 1024)
                target.flush()
                os.fsync(target.fileno())
            if sha(adjacent) != digest:
                raise ValueError("INTEGRITY_ERROR: adjacent stage")
            intent.update(
                state="publishing", sha256=digest, adjacent_stage=str(adjacent)
            )
            self.db.receipt(op, intent)
            os.link(adjacent, destination)
            receipt = {
                "version": 1,
                "output_path": str(destination),
                "sha256": digest,
                "slot_id": identifier,
                "publication_kind": "appendable_datablocks",
                "live_merge": False,
            }
            intent.update(state="committed", receipt=receipt)
            self.db.receipt(op, intent)
            return receipt
        finally:
            adjacent.unlink(missing_ok=True)

    def cleanup_copy(self, copy_id, actor):
        from .candidate_store import signed

        with self.lock:
            record = self.read_copy(copy_id)
            if record["owner_principal_id"] != actor:
                raise ValueError("COPY_OWNER_MISMATCH")
            if any(
                task.get("kind") == "copy_verify" and task.get("id") == copy_id
                for task in self.cleanup_tasks.values()
            ):
                raise ValueError(
                    "COPY_IN_USE: replay verification is reading the bundle"
                )
            if any(
                slot.get("lineage", {}).get("copy_id") == copy_id
                and slot["state"] not in TERMINAL
                for slot in self.db.records()
            ):
                raise ValueError("COPY_IN_USE")
            if record.get("cleaned"):
                return {"copy_id": copy_id, "cleaned": True}
            if record.get("cleanup_state") == "deleting":
                raise ValueError("CLEANUP_IN_PROGRESS")
            directory = self.copy_directory(copy_id).resolve()
            if self.db.root not in directory.parents:
                raise ValueError("CLEANUP_PATH_INVALID")
            nonce = uuid.uuid4().hex
            record.update(cleanup_state="deleting", cleanup_nonce=nonce)
            atomic(
                self.db.root / "copy-records" / (copy_id + ".json"),
                signed(record, self.db.key),
            )
            self.cleanup_tasks[nonce] = {"kind": "copy", "id": copy_id}
        error = None
        try:
            if directory.exists():
                shutil.rmtree(directory)
        except Exception as exc:
            error = exc
        finally:
            with self.lock:
                record = self.read_copy(copy_id)
                if record.get("cleanup_nonce") != nonce:
                    raise ValueError("CLEANUP_OWNERSHIP_UNKNOWN")
                record.update(
                    cleaned=error is None,
                    cleanup_state="cleanup_failed" if error else "complete",
                )
                if error:
                    record["cleanup_error"] = type(error).__name__ + ": " + str(error)
                atomic(
                    self.db.root / "copy-records" / (copy_id + ".json"),
                    signed(record, self.db.key),
                )
                self.cleanup_tasks.pop(nonce, None)
        if error:
            raise error
        return {"copy_id": copy_id, "cleaned": True}

    def cleanup_job(self, identifier, payload):
        from . import slot_jobs

        with self.lock:
            record = self.read_job(payload["job_id"])
            if self._recovery_covered("slot_job", record): raise ValueError("RECOVERY_RETAINED")
            if identifier is not None and identifier != record["slot_id"]:
                raise ValueError("JOB_SLOT_MISMATCH")
            if not record.get("principal_id") or payload.get("principal_id") != record.get("principal_id"):
                raise ValueError("JOB_OWNER_MISMATCH")
            try:
                slot = self.db.read(record["slot_id"])
            except (OSError, ValueError, KeyError) as exc:
                raise ValueError(
                    "OWNERSHIP_UNKNOWN: task owner receipt is unavailable"
                ) from exc
            if slot["state"] == "ownership_unknown":
                raise ValueError(
                    "OWNERSHIP_UNKNOWN: task cleanup requires retained ownership"
                )
            if record["state"] not in slot_jobs.TERMINAL or self.authority.lease == {
                "owner": record["slot_id"],
                "nonce": record["nonce"],
            }:
                raise ValueError("SLOT_JOB_BUSY")
            if record.get("cleaned"):
                return {"job": self.public_job(record)}
            if record.get("cleanup_state") == "deleting":
                raise ValueError("CLEANUP_IN_PROGRESS")
            directory = (
                self.db.directory(record["slot_id"]) / ("render-" + record["job_id"])
            ).resolve()
            if self.db.root not in directory.parents:
                raise ValueError("CLEANUP_PATH_INVALID")
            nonce = uuid.uuid4().hex
            record.update(cleanup_state="deleting", cleanup_nonce=nonce)
            self.write_job(record)
            self.cleanup_tasks[nonce] = {"kind": "job", "id": record["job_id"]}
        error = None
        try:
            if directory.exists():
                shutil.rmtree(directory)
        except Exception as exc:
            error = exc
        finally:
            with self.lock:
                record = self.read_job(payload["job_id"])
                if record.get("cleanup_nonce") != nonce:
                    raise ValueError("CLEANUP_OWNERSHIP_UNKNOWN")
                record.update(
                    cleaned=error is None,
                    cleanup_state="cleanup_failed" if error else "complete",
                )
                if error:
                    record["cleanup_error"] = type(error).__name__ + ": " + str(error)
                self.write_job(record)
                self.cleanup_tasks.pop(nonce, None)
        if error:
            raise error
        return {"job": self.public_job(record)}

    def enqueue_workspace_cleanup(self, record):
        if self._recovery_covered("slot", record): raise ValueError("RECOVERY_RETAINED")
        if record.get("cleanup_state") == "deleting" or not record.get(
            "artifacts_retained", True
        ):
            return
        nonce = uuid.uuid4().hex
        task = {
            "kind": "workspace",
            "id": record["slot_id"],
            "directory": str(self.db.directory(record["slot_id"])),
        }
        self.cleanup_tasks[nonce] = task
        record.update(cleanup_state="deleting", cleanup_nonce=nonce)
        self.db.write(record)
        try:
            self.cleanup_queue.put_nowait(nonce)
        except queue.Full:
            self.cleanup_tasks.pop(nonce, None)
            record["cleanup_state"] = "cleanup_failed"
            self.db.write(record)
            raise ValueError("CLEANUP_BUSY: bounded cleanup queue is full")

    def cleanup_service(self):
        while not self.stop_event.is_set():
            try:
                nonce = self.cleanup_queue.get(timeout=0.05)
            except queue.Empty:
                continue
            with self.lock:
                task = dict(self.cleanup_tasks[nonce])
            error = None
            try:
                directory = Path(task["directory"]).resolve()
                if self.db.root not in directory.parents:
                    raise ValueError("CLEANUP_PATH_INVALID")
                if directory.exists():
                    shutil.rmtree(directory)
            except Exception as exc:
                error = exc
            finally:
                with self.lock:
                    record = self.db.read(task["id"])
                    if record.get("cleanup_nonce") == nonce:
                        record.update(
                            artifacts_retained=error is not None,
                            cleanup_state="cleanup_failed" if error else "complete",
                        )
                        if error:
                            record["cleanup_error"] = (
                                type(error).__name__ + ": " + str(error)
                            )
                        self.db.write(record)
                    self.cleanup_tasks.pop(nonce, None)
                self.cleanup_queue.task_done()

    def _job_path(self, job_id):
        self.db.directory(job_id)
        directory = self.db.root / "jobs"
        directory.mkdir(exist_ok=True)
        return directory / (job_id + ".json")

    def read_job(self, job_id):
        from .candidate_store import read_json, verify

        return verify(read_json(self._job_path(job_id)), self.db.key)

    def write_job(self, record):
        from .candidate_store import signed
        try: current = self.read_job(record["job_id"])
        except FileNotFoundError: current = None
        if current is not None and self._recovery_covered("slot_job",current): raise ValueError("RECOVERY_RETAINED")
        atomic(self._job_path(record["job_id"]), signed(record, self.db.key))

    def _retained_job_response(self, record):
        return {"job":self.public_job(record),"granted":False,"execution":None,"resolution_state":"resolved_retained"}


    def jobs(self):
        directory = self.db.root / "jobs"
        return (
            [self.read_job(path.stem) for path in directory.glob("*.json")]
            if directory.exists()
            else []
        )

    @staticmethod
    def public_job(record):
        return {
            key: record.get(key)
            for key in (
                "version",
                "job_id",
                "principal_id",
                "slot_id",
                "state",
                "created_at",
                "started_at",
                "finished_at",
                "progress",
                "result",
                "error",
                "cancel_requested",
                "cleaned",
            )
        }

    def shared_job_control(self, identifier, action, payload):
        from . import slot_jobs
        from .recovery import _digest
        with self.lock:
            record=self.read_job(payload["job_id"])
            owner=record["slot_id"]
            if identifier is not None and identifier!=owner: raise ValueError("JOB_SLOT_MISMATCH")
            if action=="job_cancel":
                if not record.get("principal_id") or payload.get("principal_id")!=record.get("principal_id"): raise ValueError("JOB_OWNER_MISMATCH")
                if record["state"] in slot_jobs.TERMINAL or self._recovery_covered("slot_job", record): return {"job":self.public_job(record)}
                if owner not in self.active: raise ValueError("OWNERSHIP_UNKNOWN")
                record.update(cancel_requested=True,state="cancelling")
            else:
                if payload.get("nonce")!=record["nonce"]: raise ValueError("JOB_NONCE_MISMATCH")
                if record["state"] in slot_jobs.TERMINAL or self._recovery_covered("slot_job", record): return {"job":self.public_job(record),"granted":False}
                if record["state"] not in {"queued","running","cancelling"} or owner not in self.active: raise ValueError("OWNERSHIP_UNKNOWN")
                if record.get("gpu_phase")=="publishing": return {"job":self.public_job(record),"granted":False,"pending":True}
                record["gpu_phase"]="publishing"
            record["gpu_generation"]=record.get("gpu_generation",0)+1
            self.write_job(record)
            nonce=record["nonce"];generation=record["gpu_generation"]
            expected_record=_digest(record)
            expected_owned=self.active.get(owner)
            expected_epoch=self.authority.epoch
            expected_registered=self.authority.shared_owners.get(owner)
        # Global IO must never occupy the family mutex: ping/TTL/status remain local.
        try:
            decision=(self.authority.withdraw(owner,nonce) if action=="job_cancel" else self.authority.grant(owner,nonce,record["job_id"]))
        except Exception:
            with self.lock:
                current=self.read_job(record["job_id"])
                if self._recovery_covered("slot_job",current): return self._retained_job_response(current)
                if (current.get("nonce")==nonce and current.get("slot_id")==owner and self.active.get(owner) is expected_owned
                        and self.authority.epoch==expected_epoch and self.authority.shared_owners.get(owner)==expected_registered
                        and current.get("gpu_generation",0)==generation and _digest(current)==expected_record) and current["state"] not in slot_jobs.TERMINAL:
                    current["gpu_phase"]="unknown";self.write_job(current)
            raise
        stale=False
        with self.lock:
            current=self.read_job(record["job_id"])
            if self._recovery_covered("slot_job",current): return self._retained_job_response(current)
            valid=(_digest(current)==expected_record and current.get("gpu_generation")==generation and current["nonce"]==nonce and current["slot_id"]==owner
                   and current["state"] in {"queued","running","cancelling"}
                   and self.active.get(owner) is expected_owned and expected_owned is not None
                   and self.authority.epoch==expected_epoch and self.authority.shared_owners.get(owner)==expected_registered
                   and owner not in self.authority.retired and owner in self.authority.capabilities)
            if not valid or (action=="job_grant" and decision.get("granted") and current.get("cancel_requested")):
                stale=True
                response={"job":self.public_job(current),"granted":False,"pending":False}
                reconcile_record=_digest(current)
            else:
                terminal=decision.get("terminal")
                if action=="job_cancel" and decision["cancelled"]:
                    current.update(state="cancelled",finished_at=time.time(),gpu_phase="terminal")
                elif action=="job_grant":
                    if terminal:
                        current.update(state={"cancelled":"cancelled","exit_proven":"crashed","finished":"failed"}[terminal],
                                       finished_at=time.time(),gpu_phase="terminal",error="GPU reservation terminal: "+terminal)
                    else:
                        current["gpu_phase"]="offered" if decision.get("granted") else "queued"
                        if decision.get("granted"):current.update(state="running",started_at=time.time())
                self.write_job(current)
                response={"job":self.public_job(current),**decision}
        if stale and decision.get("execution"):
            # Reconcile stale delivery without reviving a terminal family record.
            # An activated ticket is only marked cancel_requested, never released.
            cancelled=self.authority.shared.cancel(decision["execution"])
            if cancelled["state"] in {"cancelled","finished","exit_proven"}:
                with self.lock:
                    current=self.read_job(record["job_id"])
                    if self._recovery_covered("slot_job",current): return self._retained_job_response(current)
                    if (_digest(current)==reconcile_record and current.get("gpu_generation")==generation and current.get("nonce")==nonce and current.get("slot_id")==owner
                            and self.active.get(owner) is expected_owned and self.authority.epoch==expected_epoch
                            and self.authority.shared_owners.get(owner)==expected_registered
                            and current.get("cancel_requested") and current["state"] in {"queued","running","cancelling"}):
                        current.update(state="cancelled",finished_at=time.time(),gpu_phase="terminal")
                        self.write_job(current)
                        response["job"]=self.public_job(current)
        return response

    def job_control(self, identifier, action, payload):
        if self.authority.shared is not None and action in {"job_grant","job_cancel"}:
            return self.shared_job_control(identifier,action,payload)
        from . import slot_jobs

        if action == "job_cleanup":
            return self.cleanup_job(identifier, payload)
        with self.lock:
            if action == "job_submit":
                self.assert_gpu_known()
                slot = self.db.read(identifier)
                if slot["state"] != "ready":
                    raise ValueError("SLOT_NOT_READY")
                actor = payload["principal_id"]
                if actor != slot["slot_owner_principal_id"]:
                    raise ValueError("SLOT_OWNER_MISMATCH")
                if self._recovery_covered("slot",slot): raise ValueError("RECOVERY_RETAINED")
                path, intent, fresh = self.db.operation(
                    actor,
                    "render_views",
                    payload["operation_key"],
                    {"slot_id": identifier, "spec": payload["spec"]},
                )
                if not fresh:
                    if intent.get("error"):
                        raise ValueError(intent["error"])
                    record = self.read_job(intent["slot_id"])
                    return {"job": self.public_job(record), "nonce": record["nonce"]}
                if any(
                    job["slot_id"] == identifier
                    and job["state"] not in slot_jobs.TERMINAL and not self._recovery_resolved("slot_job", job)
                    for job in self.jobs()
                ):
                    intent.update(state="failed", error="SLOT_JOB_BUSY")
                    self.db.receipt(path, intent)
                    raise ValueError("SLOT_JOB_BUSY")
                job_id = intent["slot_id"]
                nonce = uuid.uuid4().hex
                record = {
                    "version": 1,
                    "job_id": job_id,
                    "slot_id": identifier,
                    "state": "queued",
                    "client_key": payload.get("client_key",""),
                    "principal_id": actor,
                    "nonce": nonce,
                    "created_at": time.time(),
                    "spec": payload["spec"],
                    "cancel_requested": False,
                }
                self.write_job(record)
                self.authority.enqueue(identifier, nonce, job_id)
                intent.update(state="committed")
                self.db.receipt(path, intent)
                return {"job": self.public_job(record), "nonce": nonce}
            record = self.read_job(payload["job_id"])
            job_id = record["job_id"]
            if identifier is not None and identifier != record["slot_id"]:
                raise ValueError("JOB_SLOT_MISMATCH")
            if action in {"job_status", "job_cancel", "job_cleanup"}:
                if not record.get("principal_id") or payload.get("principal_id") != record.get("principal_id"):
                    raise ValueError("JOB_OWNER_MISMATCH")
                if self._recovery_covered("slot_job", record):
                    return {"job": self.public_job(record), "current_view_finishes": False, "resolution_state": "resolved_retained"}
                if action == "job_status":
                    result = {
                        "job": self.public_job(record),
                        "current_view_finishes": record["state"] == "cancelling",
                    }
                    if record["state"] == "queued":
                        try:
                            result.update(
                                self.authority.position(
                                    record["slot_id"], record["nonce"]
                                )
                            )
                        except heavy_admission.Refusal:
                            result["queue_state"] = "unknown"
                    return result
                try:
                    slot = self.db.read(record["slot_id"])
                except (OSError, ValueError, KeyError) as exc:
                    raise ValueError(
                        "OWNERSHIP_UNKNOWN: task owner receipt is unavailable"
                    ) from exc
                if action in {"job_cancel", "job_cleanup"} and (
                    slot["state"] == "ownership_unknown"
                    or (
                        record["state"] not in slot_jobs.TERMINAL
                        and record["slot_id"] not in self.active
                    )
                ):
                    raise ValueError(
                        "OWNERSHIP_UNKNOWN: task cancellation/cleanup requires current owned handles"
                    )
                if action == "job_cancel" and record["state"] not in slot_jobs.TERMINAL:
                    decision = self.authority.withdraw(
                        record["slot_id"], record["nonce"]
                    )
                    record["cancel_requested"] = True
                    record["state"] = (
                        "cancelled" if decision["cancelled"] else "cancelling"
                    )
                    if decision["cancelled"]:
                        record["finished_at"] = time.time()
                    self.write_job(record)
                result = {
                    "job": self.public_job(record),
                    "current_view_finishes": record["state"] == "cancelling",
                }
                if record["state"] == "queued":
                    result.update(
                        self.authority.position(record["slot_id"], record["nonce"])
                    )
                return result
            if payload.get("nonce") != record["nonce"]:
                raise ValueError("JOB_NONCE_MISMATCH")
            if self._recovery_covered("slot_job", record):
                if action == "job_check": return {"cancel_requested": True, "resolution_state": "resolved_retained"}
                if action == "job_progress": return {"recorded": False, "resolution_state": "resolved_retained"}
                return {"job": self.public_job(record), "granted": False, "execution": None, "resolution_state": "resolved_retained"}
            if action == "job_grant":
                if record["state"] in slot_jobs.TERMINAL:
                    return {"job": self.public_job(record), "granted": False}
                grant = self.authority.grant(identifier, record["nonce"])
                if grant["granted"] and record["state"] == "queued":
                    record.update(state="running", started_at=time.time())
                    self.write_job(record)
                return {"job": self.public_job(record), **grant}
            if action == "job_check":
                return {"cancel_requested": bool(record.get("cancel_requested"))}
            if action == "job_progress":
                progress = payload["progress"]
                if len(encoded(progress)) > 8192:
                    raise ValueError("JOB_PROGRESS_TOO_LARGE")
                record["progress"] = progress
                self.write_job(record)
                return {"recorded": True}
            if action != "job_complete":
                raise ValueError("CONTROL_INVALID: job action")
            if record["state"] not in {
                "running",
                "cancelling",
            } or self.authority.lease != {
                "owner": identifier,
                "nonce": record["nonce"],
            }:
                raise ValueError("GPU_OWNERSHIP_UNKNOWN")
            owned = self.active.get(identifier)
            if owned is None:
                raise ValueError("OWNERSHIP_UNKNOWN")
            owned["publishing"] = True
            from .recovery import _digest
            expected_job = _digest(record)
            expected_epoch = self.authority.epoch
            expected_lease = dict(self.authority.lease)
        try:
            result = payload["result"]
            if len(encoded(result)) > 65536:
                raise ValueError("JOB_RESULT_TOO_LARGE")
            # Artifacts are private and receipt hashes are independently checked outside lock.
            base = (self.db.directory(identifier) / ("render-" + job_id)).resolve()
            for artifact in result.get("artifacts", []):
                path = Path(artifact["path"]).resolve()
                if (
                    base not in path.parents
                    or not path.is_file()
                    or sha(path) != artifact["sha256"]
                ):
                    raise ValueError("JOB_ARTIFACT_INTEGRITY_ERROR")
            with self.lock:
                record = self.read_job(job_id)
                if self._recovery_covered("slot_job",record): return self._retained_job_response(record)
                if (self.active.get(identifier) is not owned or self.authority.epoch != expected_epoch
                        or self.authority.lease != expected_lease or _digest(record) != expected_job):
                    raise ValueError("JOB_COMPLETION_STALE")
                record.update(
                    state=(
                        "failed"
                        if result.get("failed")
                        else (
                            "cancelled"
                            if result.get("cancelled") or record.get("cancel_requested")
                            else "completed"
                        )
                    ),
                    finished_at=time.time(),
                    result=result,
                )
                self.write_job(record)
                self.authority.release(identifier, record["nonce"])
                return {"job": self.public_job(record)}
        finally:
            with self.lock:
                owned["publishing"] = False

    def service(self):
        while not self.stop_event.wait(0.05):
            self._refresh_recovery_overlay()
            retiring=[]
            with self.lock:
                for identifier, owned in list(self.active.items()):
                    try:
                        record = self.db.read(identifier)
                        process = owned["process"]
                        retained = self._recovery_covered("slot", record)
                        if (
                            time.time() >= owned["deadline"]
                            and record["state"] not in TERMINAL
                        ):
                            if not retained:
                                record.update(state="closing", error="TTL expired")
                                self.db.write(record)
                            owned["phase"] = "closing"
                        if owned["phase"] == "closing" and process.poll() is None:
                            if owned["stop_at"] is None:
                                process.terminate()
                                owned["stop_at"] = time.monotonic()
                            elif time.monotonic() - owned["stop_at"] > 3:
                                process.kill()
                        if process.poll() is not None:
                            process.wait(timeout=0)
                            if owned["reader"] is not None:
                                owned["reader"].join(timeout=0)
                                if owned["reader"].is_alive():
                                    continue
                            if owned.get("publishing"):
                                continue
                            if not retained:
                                record.update(
                                    state=(
                                        "failed"
                                        if owned.get("failure")
                                        else (
                                            "closed"
                                            if owned["phase"] == "closing"
                                            else "crashed"
                                        )
                                    ),
                                    exit_code=process.returncode,
                                )
                                self.db.write(record)
                                for job in self.jobs():
                                    if job["slot_id"] == identifier and job[
                                        "state"
                                    ] not in {
                                        "completed",
                                        "cancelled",
                                        "failed",
                                        "crashed",
                                    } and not self._recovery_covered("slot_job", job):
                                        job.update(
                                            state="crashed",
                                            finished_at=time.time(),
                                            error="Owned slot process exited; render/restoration outcome unknown",
                                        )
                                        self.write_job(job)
                            owned["recovery_retained"] = retained
                            owned["phase"]="retiring"
                            retiring.append((identifier,owned,record))
                    except Exception as exc:
                        # Retain owned handles/admission on uncertain stop, drainer or durable write.
                        owned["service_error"] = str(exc)
            for identifier,owned,record in retiring:
                try:
                    self.authority.exited(identifier)
                    with self.lock:
                        if self.active.get(identifier) is owned:
                            self.active.pop(identifier)
                            if record.get("cleanup_requested") and not owned.get("recovery_retained"): self.enqueue_workspace_cleanup(record)
                except Exception as exc:
                    owned["service_error"]="GPU_RETIRING: "+str(exc)

    def shutdown(self):
        with self.lock:
            for identifier, owned in self.active.items():
                record = self.db.read(identifier)
                if not self._recovery_covered("slot", record):
                    record["state"] = "closing"
                    self.db.write(record)
                owned["phase"] = "closing"
        deadline = time.monotonic() + 8
        while (self.active or self.cleanup_tasks) and time.monotonic() < deadline:
            time.sleep(0.05)
        if self.active or self.cleanup_tasks:
            raise ValueError("OWNERSHIP_UNKNOWN: slot/cleanup shutdown not confirmed")
        self.stop_event.set()
        self.thread.join(timeout=2)
        self.cleanup_thread.join(timeout=2)
        if self.thread.is_alive() or self.cleanup_thread.is_alive():
            raise ValueError("OWNERSHIP_UNKNOWN: lifecycle threads did not finish")
        self.authority.close()
        self.root_lease.close()


def manager(create=True):
    global MANAGER
    if CHILD:
        raise ValueError("NESTED_SLOTS_FORBIDDEN")
    if INITIALIZATION_ERROR:
        raise ValueError(
            "OWNERSHIP_UNKNOWN: slot initialization failed; restart after repairing the journal"
        )
    root = slot_config.root()
    if MANAGER and root != MANAGER.db.root:
        raise ValueError("CONFIG_CHANGED_RESTART_REQUIRED")
    if MANAGER is None and create:
        MANAGER = Manager(root)
    return MANAGER


def validate_storage_change():
    if MANAGER and MANAGER.managed():
        raise ValueError("BUSY: unresolved slots or GPU lease")
    try:
        root = slot_config.root()
    except ValueError as exc:
        if "CONFIG_REQUIRED" in str(exc):
            return
        raise
    if root.exists():
        db = Store(root)
        if any(r["state"] not in TERMINAL for r in db.records()):
            raise ValueError("BUSY: previous slots unresolved")


def initialize():
    """Recover ownership before effects; corrupt state never creates an idle authority."""
    global INITIALIZATION_ERROR
    if not CHILD and gpu_config._STATE is None:
        gpu_config.initialize()
    if CHILD or MANAGER:
        return
    if INITIALIZATION_ERROR:
        raise ValueError("OWNERSHIP_UNKNOWN: " + INITIALIZATION_ERROR)
    try:
        slot_config.root()
    except ValueError as exc:
        if "CONFIG_REQUIRED" in str(exc):
            return
        INITIALIZATION_ERROR = str(exc)
        raise
    try:
        manager()
    except Exception as exc:
        INITIALIZATION_ERROR = type(exc).__name__ + ": " + str(exc)
        raise


def managed():
    return bool(CHILD or INITIALIZATION_ERROR or (MANAGER and MANAGER.managed()))


def capabilities():
    return {"managed_family": managed(), "supported_tools": slot_policy.capabilities()}


@contextmanager
def admission(name):
    if name in {"recovery_preview", "recovery_apply"}:
        from .. import principal_auth
        principal = principal_auth.require()
        if CHILD or principal.get("role") != "admin" or principal.get("scope"):
            raise ValueError("RECOVERY_ADMIN_REQUIRED")
        yield
        return
    if INITIALIZATION_ERROR:
        raise ValueError(
            "OWNERSHIP_UNKNOWN: slot initialization failed; no tool effects are admitted"
        )
    shared=gpu_config.require() if gpu_config._STATE is not None else None
    if not managed() and shared is None:
        yield
        return
    classification = slot_policy.classify(name,child=bool(CHILD))
    if CHILD and name in {
        "slot_transform",
        "slot_set_pose",
        "slot_set_shape_keys",
        "slot_set_visibility",
        "slot_publish",
    }:
        from . import slot_jobs

        if slot_jobs.busy():
            raise ValueError("SLOT_JOB_BUSY: render spec is frozen")
    if classification == "forbidden":
        raise ValueError("MANAGED_TOOL_FORBIDDEN: " + name)
    if classification == "gpu_sync":
        if CHILD:
            from . import slot_jobs

            if slot_jobs.busy():
                raise ValueError(
                    "SLOT_JOB_BUSY: direct GPU calls cannot overtake this slot's queued task"
                )
        with heavy_admission.claim(
            authority=MANAGER.authority if MANAGER else (gpu_config.local_authority() if shared else None),
            control=CHILD.get("control") if CHILD else None,
        ):
            yield
    else:
        yield


def _tool(fn):
    def call(**arguments):
        try:
            return _result(
                envelope(_request(), "complete", {"version": 1, **fn(**arguments)}, [])
            )
        except (ValueError, OSError, KeyError) as exc:
            message = str(exc)
            code = message.split(":", 1)[0]
            return _error(
                code if code.isupper() and len(code) < 80 else "SLOT_ERROR", message
            )

    return call


@_tool
def cleanup_scene_copy(copy_id):
    if CHILD:
        raise ValueError("COORDINATOR_REQUIRED")
    return manager().cleanup_copy(copy_id, client_context.owner_key())


@_tool
def save_scene_copy(ttl_minutes=30, operation_key=""):
    if CHILD:
        raise ValueError("COORDINATOR_REQUIRED")
    record = manager().save_copy(ttl_minutes, operation_key)
    return {
        "copy_id": record["copy_id"],
        "artifact_kind": record["artifact_kind"],
        "expires_at": record["expires_at"],
        "snapshot_sha256": record["snapshot_sha256"],
        "source": "copy:" + record["copy_id"],
    }


@_tool
def slot_open(source="live", label="", ttl_minutes=30, gui=False, operation_key=""):
    if gui:
        raise ValueError("GUI_UNSUPPORTED")
    return {"slot": manager().open(source, label, ttl_minutes, operation_key)}


@_tool
def slot_list(limit=20, cursor=""):
    if CHILD:
        raise ValueError("COORDINATOR_REQUIRED")
    current = manager()
    records = [record for record in current.db.records() if client_context.is_record_owner(record)]
    if cursor:
        records = [r for r in records if r["slot_id"] > cursor]
    records = sorted(records, key=lambda r: r["slot_id"])
    return {
        "slots": [_public(r) for r in records[:limit]],
        "cursor": records[limit - 1]["slot_id"] if len(records) > limit else "",
        "capabilities": capabilities(),
    }


@_tool
def slot_heartbeat(slot_id, ttl_minutes=30):
    return {
        "slot": manager().heartbeat(
            slot_id, ttl_minutes, client_context.owner_key()
        )
    }


@_tool
def slot_close(slot_id, operation_key, cleanup=False):
    return {
        "slot": manager().close_slot(
            slot_id, cleanup, operation_key, client_context.owner_key()
        )
    }


@_tool
def slot_transform(object_name, location=None, rotation_euler=None, scale=None):
    if not CHILD:
        raise ValueError("SLOT_REQUIRED")
    if not any(value is not None for value in (location, rotation_euler, scale)):
        raise ValueError("INVALID_INPUT: a transform is required")
    obj = bpy.data.objects.get(object_name)
    if obj is None or obj.library:
        raise ValueError("OBJECT_NOT_FOUND")
    for key, value in (
        ("location", location),
        ("rotation_euler", rotation_euler),
        ("scale", scale),
    ):
        if value is not None:
            setattr(obj, key, value)
    bpy.context.view_layer.update()
    return {
        "object_name": obj.name,
        "location": list(obj.location),
        "rotation_euler": list(obj.rotation_euler),
        "scale": list(obj.scale),
    }


@_tool
def slot_publish(output_path, operation_key, collection="", objects=None):
    if not CHILD:
        raise ValueError("SLOT_REQUIRED")
    objects = objects or []
    if bool(collection) == bool(objects):
        raise ValueError("INVALID_INPUT: collection XOR objects required")
    arguments = {
        "output_path": output_path,
        "operation_key": operation_key,
        "collection": collection,
        "objects": objects,
    }
    # Parent owns durable idempotency and publication. This stage is main-thread quiescent.
    if collection:
        selected = bpy.data.collections.get(collection)
        if selected is None:
            raise ValueError("COLLECTION_NOT_FOUND")
        blocks = {selected}
    else:
        if any(bpy.data.objects.get(name) is None for name in objects):
            raise ValueError("OBJECT_NOT_FOUND")
        blocks = {bpy.data.objects[name] for name in objects}
    slot_snapshot.dependencies()
    stage = Path(CHILD["directory"]) / "publish.blend"
    bpy.data.libraries.write(
        str(stage), blocks, path_remap="NONE", fake_user=True, compress=False
    )
    result = heavy_admission.request(
        CHILD["control"],
        "publish",
        {"arguments": arguments, "sha256": sha(stage)},
        timeout=30,
    )
    return result


def shutdown():
    global MANAGER, INITIALIZATION_ERROR
    if MANAGER:
        MANAGER.shutdown()
        MANAGER = None
    INITIALIZATION_ERROR = None


READ = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
WRITE = {**READ, "readOnlyHint": False}
S = {"type": "string", "minLength": 1, "maxLength": 128}
TTL = {"type": "number", "minimum": 0.01, "maximum": 1440}


def spec(fn, properties, required, read=False):
    return {
        "fn": fn,
        "description": "Managed S2 slot operation. Only the explicit managed synchronous tool subset is supported; no raw scripts, asynchronous descendants or OS sandbox.",
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
        "annotations": READ if read else WRITE,
    }


VECTOR = {
    "type": "array",
    "items": {"type": "number", "minimum": -1000000, "maximum": 1000000},
    "minItems": 3,
    "maxItems": 3,
}
TOOLS = {
    "cleanup_scene_copy": spec(cleanup_scene_copy, {"copy_id": S}, ["copy_id"]),
    "save_scene_copy": spec(
        save_scene_copy, {"ttl_minutes": TTL, "operation_key": S}, ["operation_key"]
    ),
    "slot_open": spec(
        slot_open,
        {
            "source": {"type": "string", "minLength": 1},
            "label": {"type": "string", "maxLength": 120},
            "ttl_minutes": TTL,
            "gui": {"type": "boolean", "enum": [False]},
            "operation_key": S,
        },
        ["operation_key"],
    ),
    "slot_list": spec(
        slot_list,
        {
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            "cursor": {"type": "string", "maxLength": 32},
        },
        [],
        True,
    ),
    "slot_heartbeat": spec(
        slot_heartbeat, {"slot_id": S, "ttl_minutes": TTL}, ["slot_id"]
    ),
    "slot_close": spec(
        slot_close,
        {"slot_id": S, "operation_key": S, "cleanup": {"type": "boolean"}},
        ["slot_id", "operation_key"],
    ),
    "slot_transform": spec(
        slot_transform,
        {
            "object_name": S,
            "location": VECTOR,
            "rotation_euler": VECTOR,
            "scale": VECTOR,
        },
        ["object_name"],
    ),
    "slot_publish": spec(
        slot_publish,
        {
            "output_path": {"type": "string", "minLength": 1},
            "operation_key": S,
            "collection": S,
            "objects": {"type": "array", "items": S, "minItems": 1, "maxItems": 500},
        },
        ["output_path", "operation_key"],
    ),
}
