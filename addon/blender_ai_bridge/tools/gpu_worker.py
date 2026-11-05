# SPDX-License-Identifier: GPL-3.0-or-later
"""Process lifetime evidence and trusted synchronous execution wrapper. No bpy."""
from contextlib import contextmanager
import os
import hashlib
import json
import subprocess
from pathlib import Path
import threading
import uuid
from .gpu_scheduler import file_identity

_LIFETIMES = []  # Deliberately retained through addon disable/re-enable until OS exit.
_PROCESS_OWNER = None
_PROCESS_ERROR = None
_PROCESS_LOCK = threading.RLock()


def _lock(handle):
    handle.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


class ExitProof:
    """Internal live handle proving the exact armed lifetime file is now unlocked."""
    def __init__(self, identity, path, handle, expected):
        self.identity, self.path, self.handle, self.expected = identity, path, handle, expected

    def validate(self, expected):
        stat = os.fstat(self.handle.fileno())
        if self.path.is_symlink() or stat.st_size != 1:
            raise ValueError("GPU_LIFETIME_UNARMED: no exit proof")
        offset = self.handle.tell()
        try:
            self.handle.seek(0)
            if self.handle.read(1) != b"0":
                raise ValueError("GPU_LIFETIME_UNARMED: no exit proof")
        finally:
            self.handle.seek(offset)
        if expected != self.expected or [stat.st_dev,stat.st_ino] != expected or file_identity(self.path) != expected:
            raise ValueError("GPU_LIFETIME_REPLACED: no exit proof")

    def close(self):
        self.handle.close()


def prove_lifetime_exit(path, expected, identity):
    path = Path(path)
    if not path.is_file(): raise ValueError("GPU_LIFETIME_MISSING: no exit proof")
    if file_identity(path) != expected: raise ValueError("GPU_LIFETIME_REPLACED: no exit proof")
    handle = path.open("r+b", buffering=0)
    os.set_inheritable(handle.fileno(), False)
    try:
        stat = os.fstat(handle.fileno())
        if [stat.st_dev,stat.st_ino] != expected: raise ValueError("GPU_LIFETIME_REPLACED")
        try: _lock(handle)
        except OSError:
            handle.close(); return None
        proof = ExitProof(identity,path,handle,expected)
        proof.validate(expected)
        return proof
    except BaseException:
        handle.close();raise


class LifetimeOwner:
    def __init__(self, scheduler, family_epoch, worker_epoch=None):
        self.scheduler = scheduler
        self.identity = {"family_epoch": family_epoch, "worker_epoch": worker_epoch or uuid.uuid4().hex}
        self._execution_lock = threading.Lock()
        self._attempted = set()
        key = scheduler.owner_key(self.identity)
        path = scheduler.root / "lifetimes" / (key + ".lock")
        # Never replace or reopen a file for a new process under an old epoch.
        handle = path.open("x+b", buffering=0)
        os.set_inheritable(handle.fileno(), False)
        handle.write(b"0");handle.flush();os.fsync(handle.fileno());_lock(handle)
        self.lifetime_identity = file_identity(path)
        stat = os.fstat(handle.fileno())
        if [stat.st_dev,stat.st_ino] != self.lifetime_identity:
            handle.close();raise ValueError("GPU_LIFETIME_REPLACED")
        self._handle = handle
        _LIFETIMES.append(self)
        scheduler.register(self.identity, self.lifetime_identity)

    @contextmanager
    def execution(self, ticket):
        key = self.scheduler.task_key({k:ticket[k] for k in ("scheduler_epoch","family_epoch","worker_epoch","task_id","reservation_nonce")})
        if any(ticket[k] != self.identity[k] for k in ("family_epoch","worker_epoch")):
            raise ValueError("GPU_EXECUTION_OWNER_MISMATCH")
        # A local latch distinguishes delivery retries from permission to execute.
        with self._execution_lock:
            if key in self._attempted: raise ValueError("GPU_ACTIVATION_ALREADY_ATTEMPTED")
            self._attempted.add(key)
        # Lost commit response never enters the GPU function and never auto-finishes.
        from . import gpu_config
        if gpu_config._STATE is not None:gpu_config.refresh_prior()
        result = self.scheduler.activate(ticket)
        if not result["entered"]: raise ValueError("GPU_ACTIVATION_REFUSED: " + result["state"])
        try: yield
        finally:
            # The trusted synchronous function has returned, including restoration.
            self.scheduler.finish(ticket)

    def run(self, ticket, function):
        with self.execution(ticket): return function()


def process_owner(scheduler, family_epoch=None, worker_epoch=None):
    global _PROCESS_OWNER, _PROCESS_ERROR
    with _PROCESS_LOCK:
        if _PROCESS_ERROR: raise ValueError("GPU_OWNER_INITIALIZATION_BLOCKED: "+_PROCESS_ERROR)
        if _PROCESS_OWNER is not None:
            if (_PROCESS_OWNER.scheduler.root != scheduler.root or
                    _PROCESS_OWNER.scheduler.epoch != scheduler.epoch or
                    (worker_epoch and _PROCESS_OWNER.identity["worker_epoch"] != worker_epoch)):
                raise ValueError("GPU_ROOT_PINNED_RESTART_REQUIRED")
            return _PROCESS_OWNER
        try:
            _PROCESS_OWNER = LifetimeOwner(scheduler,family_epoch or uuid.uuid4().hex,worker_epoch)
        except Exception as exc:
            _PROCESS_ERROR=str(exc)
            raise
        return _PROCESS_OWNER


_PRIOR_SEAL=object()


class PriorCompletion:
    """Private technical evidence for original unticketed work; never a client flag."""
    def __init__(self, identity, source_digest, evidence_digest, seal):
        if seal is not _PRIOR_SEAL: raise ValueError("GPU_PRIOR_TECHNICAL_PROOF_REQUIRED")
        self.identity=dict(identity);self.source_digest=source_digest
        self.evidence_digest=evidence_digest;self._seal=seal

    def validate(self, identity, source_digest):
        if self._seal is not _PRIOR_SEAL or self.identity!=identity or self.source_digest!=source_digest:
            raise ValueError("GPU_PRIOR_EVIDENCE_MISMATCH")

    @classmethod
    def owned_exit(cls, identity, source_digest, process, reader=None):
        if not isinstance(process,subprocess.Popen): raise ValueError("GPU_PRIOR_ORIGINAL_POPEN_REQUIRED")
        code=process.wait(timeout=0)
        if reader is not None:
            reader.join(timeout=0)
            if reader.is_alive(): raise ValueError("GPU_PRIOR_DRAINER_PENDING")
        evidence=hashlib.sha256(json.dumps(["retained_original_wait",identity,code],sort_keys=True).encode()).hexdigest()
        return cls(identity,source_digest,evidence,_PRIOR_SEAL)

    @classmethod
    def candidate_receipt(cls, identity, source_digest, db):
        record=db.read(identity["original_id"])  # Store verifies the original signed receipt.
        if record.get("state") not in {"verified","rejected","failed","accepted","cancelled"}:
            raise ValueError("GPU_PRIOR_RECEIPT_NOT_TERMINAL")
        evidence=hashlib.sha256(json.dumps(record,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
        return cls(identity,source_digest,evidence,_PRIOR_SEAL)

    @classmethod
    def comfy_history(cls, identity, source_digest, base_url):
        import http.client
        from urllib.parse import urlsplit,quote
        url=urlsplit(base_url)
        if url.scheme!="http" or url.hostname not in {"127.0.0.1","localhost"}: raise ValueError("GPU_PRIOR_COMFY_ENDPOINT_INVALID")
        connection=http.client.HTTPConnection(url.hostname,url.port or 80,timeout=0.35)
        try:
            connection.request("GET","/history/"+quote(identity["original_id"],safe=""))
            response=connection.getresponse();raw=response.read(1024*1024+1)
            if response.status!=200 or len(raw)>1024*1024: raise ValueError("GPU_PRIOR_HISTORY_UNAVAILABLE")
        finally:connection.close()
        history=json.loads(raw)
        item=history.get(identity["original_id"]) if isinstance(history,dict) else None
        status=item.get("status") if isinstance(item,dict) else None
        if not isinstance(status,dict) or not (status.get("completed") is True or status.get("status_str")=="error"):
            raise ValueError("GPU_PRIOR_HISTORY_NOT_TERMINAL")
        return cls(identity,source_digest,hashlib.sha256(raw).hexdigest(),_PRIOR_SEAL)
