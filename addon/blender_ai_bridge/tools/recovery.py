# SPDX-License-Identifier: GPL-3.0-or-later
"""Evidence-based recovery receipts. Originals are retained; preview never initializes storage."""
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
from .candidate_store import encoded, signed, verify, atomic, read_json
from .slot_lock import CoordinatorLock
from .gpu_scheduler import file_identity

KINDS = ('candidate', 'slot', 'slot_job', 'legacy_render', 'gpu_task', 'gpu_owner', 'gpu_prior')
MAX_RECEIPTS = 10000
MAX_FILES = 128
MAX_HASH_BYTES = 128 * 1024 * 1024
MAX_RECEIPT_BYTES = 128 * 1024
MAX_PREVIEW_BYTES = MAX_RECEIPT_BYTES
DOMAIN = 'bridge-recovery-preview-wire-v2'
RECEIPT_DOMAIN = 'bridge-recovery-resolution-v1'


def _digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def _decode_preview(preview):
    """Untrusted bounded routing only; authority still requires the ORIGINAL string MAC."""
    try:
        if (not isinstance(preview, dict) or set(preview) != {'payload', 'hmac_sha256'}
                or not isinstance(preview['payload'], str)
                or not isinstance(preview['hmac_sha256'], str)
                or not re.fullmatch('[0-9a-f]{64}', preview['hmac_sha256'])):
            raise ValueError('PREVIEW_INVALID')
        raw = preview['payload'].encode('utf-8')
        if not raw or len(raw) > MAX_PREVIEW_BYTES or len(encoded(preview)) > MAX_PREVIEW_BYTES:
            raise ValueError('PREVIEW_INVALID')
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result: raise ValueError('PREVIEW_INVALID')
                result[key] = value
            return result
        document = json.loads(raw, object_pairs_hook=unique,
                              parse_constant=lambda _: (_ for _ in ()).throw(ValueError('PREVIEW_INVALID')))
        if (not isinstance(document, dict) or set(document) != {'domain', 'snapshot'}
                or document['domain'] != DOMAIN or not isinstance(document['snapshot'], dict)
                or encoded(document) != raw):
            raise ValueError('PREVIEW_INVALID')
        candidate = document['snapshot']
        if not isinstance(candidate.get('kind'), str): raise ValueError('PREVIEW_INVALID')
        _selector(candidate['kind'], candidate.get('record_id'))
        return candidate
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError) as exc:
        raise ValueError('PREVIEW_INVALID') from exc


def _bounded_receipt(snapshot, digest, key):
    receipt = signed({'domain': RECEIPT_DOMAIN, 'state': 'resolved_retained',
                      'preview_digest': digest, 'snapshot': snapshot}, key)
    if len(encoded(receipt)) > MAX_RECEIPT_BYTES:
        raise ValueError('EVIDENCE_UNAVAILABLE: receipt byte bound')
    return receipt


def _admin():
    from .. import principal_auth
    principal = principal_auth.require()
    if principal.get('role') != 'admin' or principal.get('scope'):
        raise ValueError('RECOVERY_ADMIN_REQUIRED')
    return {k: principal[k] for k in ('principal_id', 'host_epoch', 'credential_epoch')}


def _selector(kind, record_id):
    length = 64 if kind.startswith('gpu_') else 16 if kind == 'legacy_render' else 32
    if kind not in KINDS or not isinstance(record_id, str) or not re.fullmatch('[0-9a-f]{'+str(length)+'}', record_id):
        raise ValueError('INVALID_INPUT: exact recovery kind and record_id required')


def _safe(root, path):
    root, path = Path(root), Path(path)
    if root.is_symlink() or root.resolve(strict=True) != root:
        raise ValueError('EVIDENCE_UNAVAILABLE: redirected root')
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise ValueError('EVIDENCE_UNAVAILABLE: outside configured root') from exc
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink() or (hasattr(current, 'is_junction') and current.is_junction()):
            raise ValueError('EVIDENCE_UNAVAILABLE: redirected evidence')
    return path


def _stamp(path):
    stat = path.stat()
    if not stat.st_ino:
        raise ValueError('EVIDENCE_UNAVAILABLE: unsupported file identity')
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


@dataclass
class Binding:
    kind: str
    record_id: str
    root: Path
    key: bytes
    source: Path
    evidence: object
    config: dict = field(default_factory=dict)
    artifacts: tuple = ()
    dependencies: object = None
    authenticated: bool = True
    record_selector: object = None
    commit_lock: object = None
    commit_validate: object = None
    writer_lock: object = None
    commit_prepare: object = None
    commit_publish: object = None
    expected_hashes: dict = field(default_factory=dict)

    def __post_init__(self):
        self.root = Path(self.root)
        self.source = Path(self.source)
        key_name = '.gpu-key' if self.kind.startswith('gpu_') else '.journal-key' if self.kind == 'candidate' else '.recovery-key' if self.kind == 'legacy_render' else '.slot-key'
        self._key_path = _safe(self.root, self.root / key_name)
        self._key_stamp = _stamp(self._key_path)
        self._config_stamps = [(Path(row[0]), _stamp(Path(row[0])) if Path(row[0]).exists() else None)
                               for row in self.config.get('files', [])]

    def validate_config(self):
        if _stamp(self._key_path) != self._key_stamp:
            raise ValueError('PREVIEW_STALE')
        for name, value in self.config.get('environment', {}).items():
            if os.environ.get(name) != value:
                raise ValueError('PREVIEW_STALE')
        for path, stamp in self._config_stamps:
            if (_stamp(path) if path.exists() else None) != stamp:
                raise ValueError('PREVIEW_STALE')

    @contextmanager
    def proof(self):
        result = self.evidence()
        basis, retained = result if isinstance(result, tuple) else (result, None)
        self._active_proof = retained
        try:
            if not isinstance(basis, dict) or not basis.get('type'):
                raise ValueError('EVIDENCE_UNAVAILABLE: no typed proof')
            yield basis
        finally:
            self._active_proof = None
            if retained is not None:
                retained.close()

    def snapshot(self, principal, basis):
        self.validate_config()
        paths = (self.source,) + tuple(self.artifacts)
        if len(paths) > MAX_FILES:
            raise ValueError('EVIDENCE_UNAVAILABLE: artifact count bound')
        total, files, stamps = 0, [], []
        for path in paths:
            path = _safe(self.root, Path(path))
            before = _stamp(path)
            total += before[2]
            if total > MAX_HASH_BYTES:
                raise ValueError('EVIDENCE_UNAVAILABLE: artifact byte bound')
            hasher = hashlib.sha256()
            with path.open('rb') as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                    hasher.update(chunk)
            if _stamp(path) != before:
                raise ValueError('PREVIEW_STALE')
            relative = path.relative_to(self.root).as_posix()
            if relative in self.expected_hashes and self.expected_hashes[relative] != hasher.hexdigest():
                raise ValueError('EVIDENCE_UNAVAILABLE: authenticated artifact hash mismatch')
            files.append({'path': relative, 'sha256': hasher.hexdigest(), 'identity': before[:2]})
            stamps.append((path, before))
        document = read_json(self.source, MAX_HASH_BYTES)
        record = verify(document, self.key) if self.authenticated else document
        if self.record_selector:
            record = self.record_selector(record)
        if basis.get('record_digest', _digest(record)) != _digest(record):
            raise ValueError('PREVIEW_STALE')
        dependencies = self.dependencies() if self.dependencies else []
        if not isinstance(dependencies, list) or len(dependencies) > MAX_FILES:
            raise ValueError('EVIDENCE_UNAVAILABLE: dependency bound')
        if self.kind == 'slot':
            for dependency in dependencies:
                stamps.append((self.root / 'jobs' / (dependency['job_id'] + '.json'), dependency['file_stamp']))
        snapshot = {'version': 1, 'kind': self.kind, 'record_id': self.record_id,
                    'root_namespace': _digest([str(self.root), file_identity(self.root)]),
                    'root_identity': file_identity(self.root), 'config_digest': _digest(self.config),
                    'record_digest': _digest(record), 'files': files,
                    'dependencies': dependencies, 'proof': basis, 'principal': principal}
        return snapshot, stamps


def _resolution_path(binding, record_digest):
    return binding.root / '.recovery' / 'receipts' / (_digest([binding.kind, binding.record_id, record_digest]) + '.json')


def _read_receipt(binding, record_digest):
    path = _resolution_path(binding, record_digest)
    if not path.exists():
        return None
    _safe(binding.root, path)
    document = read_json(path, MAX_RECEIPT_BYTES)
    payload = verify(document, binding.key)
    if (payload.get('domain') != RECEIPT_DOMAIN or payload.get('state') != 'resolved_retained'
            or payload.get('snapshot', {}).get('kind') != binding.kind
            or payload['snapshot'].get('record_id') != binding.record_id
            or payload['snapshot'].get('record_digest') != record_digest
            or payload['snapshot'].get('root_namespace') != _digest([str(binding.root), file_identity(binding.root)])):
        raise ValueError('RECOVERY_RECEIPT_INVALID')
    return document


def resolved(root, key, kind, record_id, record):
    """Admission overlay only. Never grants publication, acceptance or deletion authority."""
    binding = Binding(kind, record_id, root, key, Path(root), None)
    receipt = _read_receipt(binding, _digest(record))
    if receipt is None:
        return False
    parent_path = None
    if kind == 'slot_job':
        parent_id = record.get('slot_id')
        _selector('slot', parent_id)
        parent_path = binding.root / 'records' / (parent_id + '.json')
        parent = verify(read_json(_safe(binding.root, parent_path), 128 * 1024), key)
        if parent.get('slot_id') != parent_id or _slot_parent_lineage(parent) != receipt['payload']['snapshot']['proof'].get('parent_lineage_digest'):
            return False
    total = 0
    for item in receipt['payload']['snapshot']['files']:
        path = _safe(binding.root, binding.root / item['path'])
        if path == parent_path:
            continue  # Full parent snapshot is apply freshness; durable applicability uses immutable lineage.
        total += path.stat().st_size
        if total > MAX_HASH_BYTES or file_identity(path) != item['identity']:
            return False
        hasher = hashlib.sha256()
        with path.open('rb') as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                hasher.update(chunk)
        if hasher.hexdigest() != item['sha256']:
            return False
    return True


def recovery_preview(kind, record_id):
    principal = _admin()
    _selector(kind, record_id)
    try:
        binding = _resolve(kind, record_id)
        with binding.proof() as proof:
            snapshot, _stamps = binding.snapshot(principal, proof)
        digest = _digest(snapshot)
        _bounded_receipt(snapshot, digest, binding.key)
        token = signed(encoded({'domain': DOMAIN, 'snapshot': snapshot}).decode('utf-8'), binding.key)
        _decode_preview(token)
        return {'eligible': True, 'snapshot': snapshot, 'preview_digest': digest, 'preview': token, 'refusals': []}
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        # Raw exception text may contain private paths or source data. Public reason is bounded.
        code = 'PREVIEW_STALE' if str(exc).startswith('PREVIEW_STALE') else 'EVIDENCE_UNAVAILABLE'
        return {'eligible': False, 'snapshot': None, 'preview_digest': None, 'preview': None, 'refusals': [code]}


def _apply(preview, preview_digest):
    principal = _admin()
    if not isinstance(preview_digest, str) or not re.fullmatch('[0-9a-f]{64}', preview_digest):
        raise ValueError('PREVIEW_INVALID')
    candidate = _decode_preview(preview)
    kind, record_id = candidate['kind'], candidate['record_id']
    try:
        binding = _resolve(kind, record_id)
    except (KeyError, TypeError, OSError, ValueError) as exc:
        raise ValueError('PREVIEW_STALE' if str(exc).startswith('PREVIEW_STALE') else 'EVIDENCE_UNAVAILABLE') from exc
    try:
        payload = verify(preview, binding.key)
        if payload != preview['payload'] or _digest(candidate) != preview_digest:
            raise ValueError('PREVIEW_INVALID')
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError('PREVIEW_INVALID') from exc
    bounded_receipt = _bounded_receipt(candidate, preview_digest, binding.key)
    if candidate.get('principal') != principal or candidate.get('config_digest') != _digest(binding.config):
        raise ValueError('PREVIEW_STALE')
    # Archive-first replay is authoritative even if the original proof is no longer available.
    previous = _read_receipt(binding, candidate['record_digest'])
    if previous:
        if previous['payload']['preview_digest'] != preview_digest: raise ValueError('PREVIEW_STALE')
        if kind == 'slot_job':
            current_record = verify(read_json(binding.source, MAX_HASH_BYTES), binding.key)
            if not resolved(binding.root,binding.key,kind,record_id,current_record): raise ValueError('PREVIEW_STALE')
            source_stamp = _stamp(binding.source)
            with (binding.writer_lock() if binding.writer_lock else nullcontext()):
                if _admin() != principal or _stamp(binding.source) != source_stamp: raise ValueError('PREVIEW_STALE')
                if binding.commit_validate: binding.commit_validate(candidate)
                if binding.commit_prepare: binding.commit_prepare(candidate)
                if binding.commit_publish: binding.commit_publish(candidate)
        else:
            replay_snapshot, _stamps = binding.snapshot(principal, candidate['proof'])
            if replay_snapshot != candidate: raise ValueError('PREVIEW_STALE')
        return previous
    with binding.proof() as proof:
        current, stamps = binding.snapshot(principal, proof)
        if current != candidate:
            raise ValueError('PREVIEW_STALE')
        directory = binding.root / '.recovery'
        _safe(binding.root, directory)
        directory.mkdir(exist_ok=True)
        with (binding.commit_lock() if binding.commit_lock else _recovery_lock(directory)):
            # Receipt verification/capacity preparation precede any local family mutex.
            previous = _read_receipt(binding, candidate['record_digest'])
            if previous:
                if previous['payload']['preview_digest'] != preview_digest:
                    raise ValueError('PREVIEW_STALE')
                return previous
            archive = directory / 'receipts'
            _safe(binding.root, archive)
            archive.mkdir(exist_ok=True)
            for index, _path in enumerate(archive.iterdir()):
                if index >= MAX_RECEIPTS - 1:
                    raise ValueError('RECOVERY_ARCHIVE_FULL')
            receipt = bounded_receipt
            retained = getattr(binding, '_active_proof', None)
            if retained is not None:
                retained.validate(retained.expected)
            binding.validate_config()
            if any(_stamp(path) != before for path, before in stamps):
                raise ValueError('PREVIEW_STALE')
            # Held technical proof remains the SAME object through the short family commit.
            # Original exit is monotonic; no lifecycle/global artifact IO is repeated in that mutex.
            local_stamps = [(path, before) for path, before in stamps if path == binding.source or (path.suffix == '.json' and path.parent in {binding.root / 'jobs', binding.root / 'records'})]
            with (binding.writer_lock() if binding.writer_lock else nullcontext()):
                for name, value in binding.config.get('environment', {}).items():
                    if os.environ.get(name) != value:
                        raise ValueError('PREVIEW_STALE')
                if _admin() != principal:
                    raise ValueError('PREVIEW_STALE')
                if file_identity(binding.root) != candidate['root_identity'] or any(_stamp(path) != before for path, before in (local_stamps if binding.writer_lock else stamps)):
                    raise ValueError('PREVIEW_STALE')
                if binding.commit_validate:
                    binding.commit_validate(candidate)
                if binding.commit_prepare:
                    binding.commit_prepare(candidate)
                atomic(_resolution_path(binding, candidate['record_digest']), receipt)
                if binding.commit_publish:
                    binding.commit_publish(candidate)
            return receipt



@contextmanager
def _recovery_lock(directory):
    lease = CoordinatorLock(directory)
    try:
        yield
    finally:
        lease.close()


def _original_exit(owned, *, drainer=True):
    import subprocess
    process = owned.get('process') if isinstance(owned, dict) else owned
    reader = owned.get('reader') if isinstance(owned, dict) else None
    if not isinstance(process, subprocess.Popen):
        raise ValueError('EVIDENCE_UNAVAILABLE: original retained Popen required')
    code = process.wait(timeout=0)
    if reader is not None:
        reader.join(timeout=0)
        if reader.is_alive():
            raise ValueError('EVIDENCE_UNAVAILABLE: original drainer pending')
    elif drainer and isinstance(owned, dict) and owned.get('reader_required'):
        raise ValueError('EVIDENCE_UNAVAILABLE: drainer unavailable')
    return {'type': 'retained_original_exit', 'exit_code': code, 'drainer_done': True}


def _candidate_origin(epoch, db, record):
    return _digest({'epoch': epoch, 'root': str(db.root),
                    'record': {key: record.get(key) for key in ('job_id', 'producer_epoch', 'creator', 'source', 'snapshot_sha256', 'config_sha256')}})


def _current_producer():
    if threading.current_thread() is not threading.main_thread():
        raise ValueError('EVIDENCE_UNAVAILABLE: original main-thread producer domain required')


def _candidate_proof(module, db, record):
    owned = module.ACTIVE.get(record['job_id'])
    if owned is not None:
        if owned.get('recovery_origin') != _candidate_origin(module.EPOCH, db, record):
            raise ValueError('EVIDENCE_UNAVAILABLE: candidate original binding absent')
        return _original_exit(owned)
    # Producer terminal journal is written only AFTER original wait + pipe EOF.
    # result.json alone is explicitly insufficient.
    if record.get('producer_epoch') == module.EPOCH and record.get('state') in module.TERMINAL and type(record.get('exit_code')) is int:
        return {'type': 'candidate_verified_exit_receipt', 'record_digest': _digest(record)}
    raise ValueError('EVIDENCE_UNAVAILABLE: no candidate completion chain')


def _config_files(paths):
    result = []
    for path in paths:
        path = Path(path)
        if path.is_file():
            if path.stat().st_size > 65536:
                raise ValueError('EVIDENCE_UNAVAILABLE: config bound')
            result.append([str(path), hashlib.sha256(path.read_bytes()).hexdigest(), file_identity(path)])
        else:
            result.append([str(path), None])
    return result


def _slot_dependencies(root, slot_id):
    directory = root / 'jobs'
    result = []
    if not directory.exists():
        return result
    with (root / '.slot-key').open('rb') as handle:
        key = handle.read(33)
    for index, path in enumerate(directory.iterdir()):
        if index >= MAX_FILES:
            raise ValueError('EVIDENCE_UNAVAILABLE: dependent job bound')
        _safe(root, path)
        record = verify(read_json(path, 128 * 1024), key)
        if record.get('slot_id') == slot_id:
            if path.stem != record['job_id']:
                raise ValueError('EVIDENCE_UNAVAILABLE: dependency identity')
            result.append({'job_id': record['job_id'], 'record_digest': _digest(record), 'file_stamp': _stamp(path)})
    return sorted(result, key=lambda row: row['job_id'])


class _SlotProof:
    """Retained technical handles only; no serialized/client-provided proof flags."""
    expected = None
    def __init__(self, writer, worker):
        self.writer, self.worker = writer, worker
    def validate(self, _expected):
        if self.writer is not None:
            lease, path, expected = self.writer
            stat = os.fstat(lease.handle.fileno())
            if not lease.locked or [stat.st_dev, stat.st_ino] != expected or file_identity(path) != expected:
                raise ValueError('EVIDENCE_UNAVAILABLE: writer lock replaced')
        if self.worker is not None:
            self.worker.validate(self.worker.expected)
    def close(self):
        try:
            if self.worker is not None: self.worker.close()
        finally:
            if self.writer is not None: self.writer[0].close()


def _validate_manager_lease(manager, root):
    lease = manager.root_lease
    stat = os.fstat(lease.handle.fileno())
    if not lease.locked or [stat.st_dev, stat.st_ino] != file_identity(root / '.coordinator-lock'):
        raise ValueError('EVIDENCE_UNAVAILABLE: coordinator lock replaced')


def _slot_writer_proof(module, db, record):
    manager = module.MANAGER
    if manager is not None and manager.db.root == db.root:
        _validate_manager_lease(manager, db.root)
        if record.get('slot_of') == manager.parent_instance:
            return None  # Original current writer domain, serialized by its retained family mutex.
    binding = record.get('recovery_binding') or {}
    expected = binding.get('writer_lock_identity')
    if (not expected or binding.get('writer_root_namespace') != _digest([str(db.root), file_identity(db.root)])
            or file_identity(db.root / '.coordinator-lock') != expected):
        raise ValueError('EVIDENCE_UNAVAILABLE: original writer was never armed')
    if manager is not None:
        return None  # Current Manager exclusively acquired the SAME original writer lock after its exit.
    lease = CoordinatorLock(db.root, create=False)
    result = (lease, db.root / '.coordinator-lock', expected)
    try:
        _SlotProof(result, None).validate(None)
        return result
    except BaseException:
        lease.close(); raise


def _slot_proof(module, db, record):
    manager = module.MANAGER
    owned = manager.active.get(record['slot_id']) if manager else None
    if owned is not None:
        return _original_exit(owned)
    binding = record.get('recovery_binding')
    if not isinstance(binding, dict):
        raise ValueError('EVIDENCE_UNAVAILABLE: slot was never armed')
    scheduler, owner = _armed_scheduler(binding)
    from .gpu_worker import prove_lifetime_exit
    path = _safe(scheduler.root, scheduler.root / 'lifetimes' / (scheduler.owner_key(owner) + '.lock'))
    proof = prove_lifetime_exit(path, binding['lifetime_identity'], owner)
    if proof is None:
        raise ValueError('EVIDENCE_UNAVAILABLE: slot lifetime held')
    return ({'type': 'armed_slot_lifetime_exit', 'binding_digest': _digest(binding)}, proof)


def _armed_scheduler(binding):
    from .gpu_scheduler import Scheduler
    from . import gpu_config
    state = gpu_config._STATE
    if not state or state.get('scheduler') is None:
        raise ValueError('EVIDENCE_UNAVAILABLE: shared root not pinned')
    scheduler = Scheduler.open_existing(state['scheduler'].root)
    if (binding.get('root_namespace') != _digest([str(scheduler.root), scheduler.root_identity])
            or binding.get('scheduler_epoch') != scheduler.epoch):
        raise ValueError('EVIDENCE_UNAVAILABLE: armed root changed')
    owner = binding['owner_identity']
    with scheduler._lock():
        document = scheduler._read(); scheduler._validate_identity(document)
        row = document['owners'].get(scheduler.owner_key(owner))
        if row is None:
            receipt = scheduler._receipt('owner-' + scheduler.owner_key(owner))
            if not receipt or receipt['identity'] != owner:
                raise ValueError('EVIDENCE_UNAVAILABLE: armed owner absent')
        elif row['identity'] != owner or row['lifetime_identity'] != binding['lifetime_identity']:
            raise ValueError('EVIDENCE_UNAVAILABLE: armed owner changed')
    return scheduler, owner


def _slot_parent_lineage(record):
    """Authenticated immutable parent identity; TTL/state/file replacement are not execution epochs."""
    return _digest({key: record.get(key) for key in ("slot_id", "slot_of", "host_epoch", "slot_owner_principal_id", "source_sha256", "recovery_binding")})


def _slot_job_proof(db, record):
    if record.get('state') in {'completed', 'failed', 'cancelled'} and isinstance(record.get('result'), dict):
        return {'type': 'authenticated_job_result', 'record_digest': _digest(record)}
    slot = db.read(record['slot_id'])
    binding = slot.get('recovery_binding')
    if not binding:
        raise ValueError('EVIDENCE_UNAVAILABLE: job lacks armed slot chain')
    scheduler, owner = _armed_scheduler(binding)
    identity = dict(owner, scheduler_epoch=scheduler.epoch, task_id=record['job_id'], reservation_nonce=record['nonce'])
    status = scheduler.status_identity(identity)
    if status['state'] not in {'finished', 'cancelled', 'exit_proven'}:
        raise ValueError('EVIDENCE_UNAVAILABLE: task not terminal')
    return {'type': 'authenticated_task_terminal', 'identity': identity, 'state': status['state'],
            'scope': 'execution_only', 'publication_resolved': False, 'cleanup_resolved': False}


def _resolve(kind, record_id):
    if kind == 'candidate':
        from . import candidate_tasks as module, candidate_store, candidate_config
        root = module._STORE.root if module._STORE is not None else module._storage_root()
        # Validate configured root against the process-pinned journal without creating it.
        if module._storage_root() != root:
            raise ValueError('PREVIEW_STALE: candidate root changed')
        db = candidate_store.Store(root, create=False)
        record = db.read(record_id)
        if record.get('kind') != 'translate':
            raise ValueError('EVIDENCE_UNAVAILABLE: not a candidate worker')
        names = {'config_sha256': 'config.json', 'snapshot_sha256': 'source.blend', 'result_sha256': 'result.json', 'candidate_sha256': 'candidate.blend'}
        artifact_names = [name for field, name in names.items() if field in record or (db.directory(record_id) / name).exists()]
        expected = {record_id + '/' + name: record[field] for field, name in names.items() if field in record}
        retained = module.ACTIVE.get(record_id)
        origin = _candidate_origin(module.EPOCH, db, record)
        def validate(snapshot):
            _current_producer()
            if module._STORE is not db and (module._STORE is None or module._STORE.root != db.root):
                raise ValueError('PREVIEW_STALE')
            if retained is not None:
                if module.ACTIVE.get(record_id) is not retained or retained.get('recovery_origin') != origin:
                    raise ValueError('PREVIEW_STALE')
            elif record.get('producer_epoch') != module.EPOCH:
                raise ValueError('EVIDENCE_UNAVAILABLE: original producer unavailable')
        return Binding(kind, record_id, db.root, db.key, db.path(record_id),
                       lambda: _candidate_proof(module, db, db.read(record_id)),
                       config={'root': str(root), 'epoch': module.EPOCH, 'environment': {module.ROOT_ENV: os.environ.get(module.ROOT_ENV)},
                               'files': _config_files([candidate_config.config_path()])},
                       artifacts=tuple(db.directory(record_id) / name for name in artifact_names), expected_hashes=expected, commit_validate=validate)
    if kind in {'slot', 'slot_job'}:
        from . import slots as module, slot_config, slot_store
        root = module.MANAGER.db.root if module.MANAGER else slot_config.root()
        if slot_config.root() != root:
            raise ValueError('PREVIEW_STALE: slot root changed')
        db = slot_store.Store(root, create=False)
        source = db.records_dir / (record_id + '.json') if kind == 'slot' else root / 'jobs' / (record_id + '.json')
        record = verify(read_json(_safe(root, source), 128 * 1024), db.key)
        if record.get('slot_id' if kind == 'slot' else 'job_id') != record_id:
            raise ValueError('EVIDENCE_UNAVAILABLE: source identity')
        manager = module.MANAGER
        slot_record = record if kind == 'slot' else db.read(record['slot_id'])
        slot_id = slot_record['slot_id']
        original_owned = manager.active.get(slot_id) if manager else None
        dependencies = (lambda: _slot_dependencies(root, record_id)) if kind == 'slot' else None
        jobs_directory = root / 'jobs'
        jobs_stamp = _stamp(jobs_directory) if jobs_directory.exists() else None
        def proof():
            if manager is not None:
                with manager.lock:
                    if any(task.get('id') in {slot_id, record_id} for task in manager.cleanup_tasks.values()):
                        raise ValueError('EVIDENCE_UNAVAILABLE: independent cleanup is active')
            writer = _slot_writer_proof(module, db, slot_record)
            worker = None
            try:
                result = _slot_proof(module, db, db.read(record_id)) if kind == 'slot' else _slot_job_proof(db, verify(read_json(source), db.key))
                basis, worker = result if isinstance(result, tuple) else (result, None)
                basis = dict(basis, writer_domain=_digest(slot_record.get('recovery_binding') or {'current_instance': manager.parent_instance if manager else None}))
                if kind == 'slot_job':
                    basis['parent_lineage_digest'] = _slot_parent_lineage(db.read(slot_id))
                return basis, _SlotProof(writer, worker)
            except BaseException:
                if writer is not None: writer[0].close()
                if worker is not None: worker.close()
                raise
        def validate(snapshot):
            if manager is not None:
                if module.MANAGER is not manager or manager.db.root != root:
                    raise ValueError('PREVIEW_STALE')
                if manager.root_lease.handle.closed or not manager.root_lease.locked:
                    raise ValueError('PREVIEW_STALE')
                if any(task.get('id') in {slot_id, record_id} for task in manager.cleanup_tasks.values()):
                    raise ValueError('PREVIEW_STALE')
                if original_owned is not None and manager.active.get(slot_id) is not original_owned:
                    raise ValueError('PREVIEW_STALE')
            if kind == 'slot' and (_stamp(jobs_directory) if jobs_directory.exists() else None) != jobs_stamp:
                raise ValueError('PREVIEW_STALE')
        artifacts = tuple(Path(row['path']) for row in record.get('result', {}).get('artifacts', []))
        expected = {Path(row['path']).relative_to(root).as_posix(): row['sha256'] for row in record.get('result', {}).get('artifacts', [])}
        if kind == 'slot_job':
            artifacts += (db.records_dir / (slot_id + '.json'),)
        if kind == 'slot' and record.get('source_sha256'):
            artifacts += (db.directory(record_id) / 'source.blend',)
            expected['work/' + record_id + '/source.blend'] = record['source_sha256']
        return Binding(kind, record_id, root, db.key, source, proof,
                       config={'root': str(root), 'environment': {slot_config.ENV: os.environ.get(slot_config.ENV)}, 'files': _config_files([slot_config.config_path()])},
                       dependencies=dependencies, artifacts=artifacts, expected_hashes=expected,
                       writer_lock=(lambda: manager.lock) if manager else None, commit_validate=validate,
                       commit_prepare=(lambda snapshot: manager._prepare_recovery_reference(kind, record_id, snapshot['record_digest'], (record['slot_id'],record['nonce']) if kind == 'slot_job' else None)) if manager else None,
                       commit_publish=(lambda snapshot: manager._publish_recovery_reference(kind, record_id, snapshot['record_digest'], (record['slot_id'],record['nonce']) if kind == 'slot_job' else None)) if manager else None)
    if kind == 'legacy_render':
        from . import render_jobs as module
        root = Path(module.JOB_ROOT).resolve(strict=True)
        with (root / '.recovery-key').open('rb') as handle:
            key = handle.read(33)
        if len(key) != 32:
            raise ValueError('EVIDENCE_UNAVAILABLE: unsigned legacy root')
        source = root / record_id / 'job.v2.json'
        record = module._read_record(record_id)
        if not module._is_future(record): raise ValueError('EVIDENCE_UNAVAILABLE: old unbound legacy record')
        if record.get('job_id') != record_id:
            raise ValueError('EVIDENCE_UNAVAILABLE: original job identity')
        retained = getattr(module, 'RECOVERY_ORIGINALS', {}).get(record_id)
        current_origin = module._recovery_origin(record)
        current_digest = _digest(current_origin)
        previous = None
        if retained and retained['root'] == root:
            original_binding = retained.get('binding')
            origin = retained.get('origin')
        else:
            # Existing immutable receipts authenticate replay BEFORE any new live-proof lookup.
            temporary = Binding(kind, record_id, root, key, source, None)
            previous = _read_receipt(temporary, _digest(record))
            original_binding = previous['payload']['snapshot']['proof'].get('original_binding') if previous else None
            origin = None
        if not isinstance(original_binding, str) or len(original_binding) != 64:
            raise ValueError('EVIDENCE_UNAVAILABLE: original launch binding unavailable')
        def evidence():
            if retained is None or retained.get('binding') != current_digest or retained.get('root') != root:
                raise ValueError('EVIDENCE_UNAVAILABLE: original launch association changed')
            return dict(_original_exit(retained['process'], drainer=False), original_binding=original_binding)
        def validate(snapshot):
            _current_producer()
            if (getattr(module, 'RECOVERY_ORIGINALS', {}).get(record_id) is not retained
                    or retained is None or module.ACTIVE.get(record_id) is not retained['process']
                    or retained.get('binding') != current_digest):
                raise ValueError('PREVIEW_STALE')
        artifacts = tuple(root / record_id / name for name in ('scene.blend', 'result.json', 'render_job.py', 'export_job.py') if (root / record_id / name).exists())
        expected = {}
        if origin and origin.get('snapshot'):
            path = Path(origin['snapshot'])
            if path not in artifacts: artifacts += (path,)
            expected[path.relative_to(root).as_posix()] = origin['snapshot_sha256']
        if previous:
            snapshot_files = previous['payload']['snapshot']['files']
            artifacts = tuple(root / item['path'] for item in snapshot_files if root / item['path'] != source)
            expected = {item['path']: item['sha256'] for item in snapshot_files if root / item['path'] != source}
        return Binding(kind, record_id, root, key, source, evidence,
                       config={'root': str(root), 'original_binding': original_binding, 'current_origin': current_digest, 'compat_identity':record['compat_identity'], 'writer_host_epoch':record['writer_host_epoch']},
                       artifacts=artifacts, expected_hashes=expected, commit_validate=validate)
    return _resolve_gpu(kind, record_id)


def _gpu_document(scheduler):
    document = scheduler._read()
    scheduler._validate_identity(document)
    return document


def _gpu_record(scheduler, document, kind, record_id):
    if kind == 'gpu_task':
        receipt = scheduler._receipt(record_id)
        return receipt or document['records'].get(record_id)
    return document['owners' if kind == 'gpu_owner' else 'prior_work'].get(record_id)


def _owner_tasks(scheduler, document, record_id):
    return sorted([{'task_key': key, 'identity': row['identity'], 'record_digest': _digest(row)}
                   for key, row in document['records'].items()
                   if scheduler.owner_key(row['identity']) == record_id], key=lambda row: row['task_key'])


def _gpu_owner_proof(scheduler, record_id):
    from .gpu_worker import prove_lifetime_exit
    with scheduler._lock():
        document = _gpu_document(scheduler)
        record = _gpu_record(scheduler, document, 'gpu_owner', record_id)
        if record is None:
            raise ValueError('EVIDENCE_UNAVAILABLE: owner not armed')
    path = _safe(scheduler.root, scheduler.root / 'lifetimes' / (record_id + '.lock'))
    proof = prove_lifetime_exit(path, record['lifetime_identity'], record['identity'])
    if proof is None:
        raise ValueError('EVIDENCE_UNAVAILABLE: owner lifetime still held')
    return ({'type': 'armed_owner_lifetime_exit', 'scheduler_epoch': scheduler.epoch,
             'record_digest': _digest(record), 'identity': record['identity'],
             'lifetime_identity': record['lifetime_identity']}, proof)


def _gpu_prior_proof(state, scheduler, record_id):
    from .gpu_worker import PriorCompletion
    with scheduler._lock():
        record = _gpu_document(scheduler)['prior_work'].get(record_id)
    if record is None:
        raise ValueError('EVIDENCE_UNAVAILABLE: original prior record absent')
    sources = state.get('prior')
    if sources is None:
        raise ValueError('EVIDENCE_UNAVAILABLE: original source namespace unavailable')
    identity = record['identity']
    source = next((row for row in sources.sources if row['namespace'] == identity['source_namespace']), None)
    if source is None:
        raise ValueError('EVIDENCE_UNAVAILABLE: original source not configured')
    retained = sources.retained.get((identity['source_namespace'], identity['original_id']))
    if retained:
        proof = PriorCompletion.owned_exit(identity, record['evidence_digest'], *retained)
        proof_type = 'prior_retained_original_exit'
    elif identity['kind'] == 'candidate':
        from . import candidate_tasks
        from .candidate_store import Store
        db = Store(source['path'], create=False)
        candidate = db.read(identity['original_id'])
        # Current original live/draining handle always vetoes terminal label shortcuts.
        owned = candidate_tasks.ACTIVE.get(identity['original_id'])
        if owned is not None:
            _original_exit(owned)  # Any still-live original/drainer vetoes receipt shortcuts.
        if candidate.get('state') not in candidate_tasks.TERMINAL or type(candidate.get('exit_code')) is not int:
            raise ValueError('EVIDENCE_UNAVAILABLE: candidate terminal exit chain absent')
        proof = PriorCompletion.candidate_receipt(identity, record['evidence_digest'], db)
        proof_type = 'prior_candidate_verified_exit'
    elif identity['kind'] == 'comfy':
        proof = PriorCompletion.comfy_history(identity, record['evidence_digest'], sources.comfy.BASE_URL)
        proof_type = 'prior_original_comfy_terminal'
    else:
        raise ValueError('EVIDENCE_UNAVAILABLE: original kind has no technical completion')
    proof.validate(identity, record['evidence_digest'])
    return {'type': proof_type, 'identity': identity, 'scheduler_epoch': scheduler.epoch,
            'record_digest': _digest(record), 'completion_digest': proof.evidence_digest}


def _resolve_gpu(kind, record_id):
    from . import gpu_config
    from .gpu_scheduler import Scheduler, TERMINAL
    state = gpu_config._STATE
    if not state or state.get('scheduler') is None:
        raise ValueError('EVIDENCE_UNAVAILABLE: shared scheduler not pinned')
    raw = gpu_config._raw(state['path'])
    if raw != state['raw'] or str(state['scheduler'].root) != str(Path(raw).resolve(strict=True)):
        raise ValueError('PREVIEW_STALE: shared config changed')
    scheduler = Scheduler.open_existing(state['scheduler'].root)
    with scheduler._lock():
        document = _gpu_document(scheduler)
        terminal = scheduler._receipt(record_id) if kind == 'gpu_task' else None
        raw_task = document['records'].get(record_id) if kind == 'gpu_task' else None
        record = raw_task or _gpu_record(scheduler, document, kind, record_id)
        if record is None:
            raise ValueError('EVIDENCE_UNAVAILABLE: exact shared record absent')
        if terminal and raw_task and terminal['identity'] != raw_task['identity']:
            raise ValueError('GPU_RECEIPT_CONFLICT')
    archive_only = terminal is not None and raw_task is None
    source = scheduler.root / 'archive' / (record_id + '.json') if archive_only else scheduler.root / 'ledger.json'
    selector = None if archive_only else ((lambda doc: doc['records'].get(record_id)) if kind == 'gpu_task' else (lambda doc: _gpu_record(scheduler, doc, kind, record_id)))
    def dependencies():
        if kind != 'gpu_owner':
            return []
        with scheduler._lock():
            return _owner_tasks(scheduler, _gpu_document(scheduler), record_id)
    def evidence():
        if kind == 'gpu_owner':
            return _gpu_owner_proof(scheduler, record_id)
        if kind == 'gpu_prior':
            return _gpu_prior_proof(state, scheduler, record_id)
        receipt = scheduler._receipt(record_id)
        if not receipt or receipt['state'] not in TERMINAL:
            raise ValueError('EVIDENCE_UNAVAILABLE: no direct terminal ticket receipt')
        return {'type': 'authenticated_task_terminal', 'identity': receipt['identity'],
                'scheduler_epoch': scheduler.epoch, 'state': receipt['state'], 'record_digest': _digest(record),
                'terminal_evidence_digest': _digest(receipt), 'raw_target': raw_task is not None}
    def validate(snapshot):
        current = _gpu_document(scheduler)
        selected = (current['records'].get(record_id) if raw_task is not None else scheduler._receipt(record_id)) if kind == 'gpu_task' else _gpu_record(scheduler, current, kind, record_id)
        if kind == 'gpu_task':
            receipt = scheduler._receipt(record_id)
            if not receipt or receipt['identity'] != record['identity'] or _digest(receipt) != snapshot['proof']['terminal_evidence_digest']:
                raise ValueError('PREVIEW_STALE')
        if selected is None or _digest(selected) != snapshot['record_digest']:
            raise ValueError('PREVIEW_STALE')
        if kind == 'gpu_owner' and _owner_tasks(scheduler, current, record_id) != snapshot['dependencies']:
            raise ValueError('PREVIEW_STALE')
    return Binding(kind, record_id, scheduler.root, scheduler.key, source, evidence,
                   config={'root': str(scheduler.root), 'scheduler_epoch': scheduler.epoch, 'environment': {gpu_config.ENV: os.environ.get(gpu_config.ENV)},
                           'files': _config_files([state['path']])},
                   dependencies=dependencies, record_selector=selector,
                   artifacts=(scheduler.root / 'archive' / (record_id + '.json'),) if terminal and raw_task else (),
                   commit_lock=scheduler._lock, commit_validate=validate)


def effective_resolution(scheduler, document):
    """Pure projection: never modifies the raw durable ledger or writes its projection."""
    result = {'owners': set(), 'tasks': set(), 'prior': set()}
    for kind, collection, output in (('gpu_owner', 'owners', 'owners'), ('gpu_task', 'records', 'tasks'), ('gpu_prior', 'prior_work', 'prior')):
        for identifier, record in document[collection].items():
            binding = Binding(kind, identifier, scheduler.root, scheduler.key, scheduler.root / 'ledger.json', None)
            receipt = _read_receipt(binding, _digest(record))
            if receipt is None:
                continue
            snapshot = receipt['payload']['snapshot']
            if snapshot['proof'].get('scheduler_epoch') != document['scheduler_epoch']:
                raise ValueError('RECOVERY_RECEIPT_INVALID')
            proof_type = snapshot['proof'].get('type')
            if kind == 'gpu_owner':
                if proof_type != 'armed_owner_lifetime_exit' or snapshot['dependencies'] != _owner_tasks(scheduler, document, identifier):
                    continue
                result['owners'].add(identifier)
                result['tasks'].update(row['task_key'] for row in snapshot['dependencies'])
            elif kind == 'gpu_task':
                terminal = scheduler._receipt(identifier)
                if (proof_type != 'authenticated_task_terminal' or not terminal or terminal['identity'] != record['identity']
                        or _digest(terminal) != snapshot['proof'].get('terminal_evidence_digest')):
                    raise ValueError('RECOVERY_RECEIPT_INVALID')
                result['tasks'].add(identifier)
            else:
                if proof_type not in {'prior_retained_original_exit', 'prior_candidate_verified_exit', 'prior_original_comfy_terminal'}:
                    raise ValueError('RECOVERY_RECEIPT_INVALID')
                result['prior'].add(identifier)
    return result



def slot_ready_binding(scheduler, owner):
    """Trusted future READY handshake only. Caller performs global IO outside family mutex."""
    with scheduler._lock():
        document = _gpu_document(scheduler)
        record = document['owners'].get(scheduler.owner_key(owner))
        if record is None or record['identity'] != owner or record['state'] != 'armed':
            raise ValueError('GPU_OWNER_NOT_ARMED')
        path = scheduler.root / 'lifetimes' / (scheduler.owner_key(owner) + '.lock')
        _safe(scheduler.root, path)
        if file_identity(path) != record['lifetime_identity']:
            raise ValueError('GPU_LIFETIME_REPLACED')
        return {'root_namespace': _digest([str(scheduler.root), scheduler.root_identity]),
                'scheduler_epoch': document['scheduler_epoch'], 'owner_identity': dict(owner),
                'lifetime_identity': list(record['lifetime_identity'])}


def recovery_apply(preview, preview_digest):
    try:
        receipt = _apply(preview, preview_digest)
    except (OSError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        raise ValueError('EVIDENCE_UNAVAILABLE') from exc
    except ValueError as exc:
        code = str(exc).split(':', 1)[0]
        if code not in {'PREVIEW_STALE', 'PREVIEW_INVALID', 'RECOVERY_ARCHIVE_FULL', 'RECOVERY_ADMIN_REQUIRED'} and not code.startswith('CREDENTIAL_'):
            code = 'EVIDENCE_UNAVAILABLE'
        raise ValueError(code) from exc
    # Locks/proof contexts have fully exited before any family cache refresh.
    module = sys.modules.get(__package__ + '.slots')
    manager = getattr(module, 'MANAGER', None) if module is not None else None
    if manager is not None:
        manager._refresh_recovery_overlay()
    return receipt


_RECORD_ID = {'type': 'string', 'pattern': '^([0-9a-f]{16}|[0-9a-f]{32}|[0-9a-f]{64})$', 'maxLength': 64}
_DIGEST = {'type': 'string', 'pattern': '^[0-9a-f]{64}$', 'minLength': 64, 'maxLength': 64}

def _spec(fn, properties, required):
    return {'fn': fn, 'description': 'Admin-only evidence-based recovery; preserves originals and artifacts. No force or scene lease.',
            'inputSchema': {'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False},
            'annotations': {'readOnlyHint': fn is recovery_preview}}

TOOLS = {
    'recovery_preview': _spec(recovery_preview, {'kind': {'type': 'string', 'enum': list(KINDS)}, 'record_id': _RECORD_ID}, ('kind', 'record_id')),
    'recovery_apply': _spec(recovery_apply, {'preview': {'type': 'object', 'properties': {'payload': {'type': 'string', 'minLength': 1, 'maxLength': MAX_PREVIEW_BYTES}, 'hmac_sha256': _DIGEST},
                                                      'required': ['payload', 'hmac_sha256'], 'additionalProperties': False},
                                          'preview_digest': _DIGEST}, ('preview', 'preview_digest')),
}

