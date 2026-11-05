# SPDX-License-Identifier: GPL-3.0-or-later
"""Durable authenticated candidate journal. No bpy or process execution."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import uuid


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def sha(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def read_json(path, limit=20 * 1024 * 1024):
    data = Path(path).read_bytes()
    if len(data) > limit:
        raise ValueError("Record exceeds byte limit")
    return json.loads(data.decode("utf-8"), parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))


def signed(payload, key):
    return {"payload": payload, "hmac_sha256": hmac.new(key, encoded(payload), hashlib.sha256).hexdigest()}


def verify(document, key):
    if not isinstance(document, dict) or set(document) != {"payload", "hmac_sha256"}:
        raise ValueError("Invalid signed record")
    expected = signed(document["payload"], key)["hmac_sha256"]
    if not hmac.compare_digest(expected, str(document["hmac_sha256"])):
        raise ValueError("Record authentication failed")
    return document["payload"]


def atomic(path, payload):
    path = Path(path)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temp.open("xb") as handle:
            handle.write(encoded(payload))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class Store:
    def __init__(self, root, *, create=True):
        self.root = Path(root).resolve()
        self.generation = 0
        if not create:
            key_path = self.root / ".journal-key"
            with key_path.open("rb") as handle:
                self.key = handle.read(33)
            if len(self.key) != 32:
                raise ValueError("INTEGRITY_ERROR: existing store key")
            return
        self.root.mkdir(parents=True, exist_ok=True)
        key_path = self.root / ".journal-key"
        try:
            with key_path.open("xb") as handle:
                handle.write(secrets.token_bytes(32))
        except FileExistsError:
            pass
        self.key = key_path.read_bytes()
        if len(self.key) != 32:
            raise ValueError("Invalid journal key")

    def directory(self, job_id):
        if not isinstance(job_id, str) or len(job_id) != 32 or any(c not in "0123456789abcdef" for c in job_id):
            raise ValueError("Invalid job id")
        return self.root / job_id

    def path(self, job_id):
        return self.directory(job_id) / "job.json"

    def read(self, job_id):
        value = verify(read_json(self.path(job_id)), self.key)
        if value.get("job_id") != job_id:
            raise ValueError("Job identity mismatch")
        return value

    def write(self, record):
        self.generation += 1
        try:
            atomic(self.path(record["job_id"]), signed(record, self.key))
        finally:
            self.generation += 1

    def records(self):
        for path in self.root.iterdir():
            if path.is_dir() and path.name != ".recovery":
                yield self.read(path.name)

    def reserve(self, kind, operation_key, payload, client_key=""):
        if not isinstance(client_key, str) or len(client_key) > 128 or any(ord(c) < 32 or ord(c) == 127 for c in client_key):
            raise ValueError("Invalid client_key")
        if not isinstance(operation_key, str) or not 1 <= len(operation_key) <= 128:
            raise ValueError("operation_key must be a nonempty string of at most 128 characters")
        fingerprint = hashlib.sha256(encoded(payload)).hexdigest()
        key_id = hashlib.sha256(encoded([kind, client_key, operation_key] if client_key else [kind, operation_key])).hexdigest()
        index = self.root / ("operation-" + key_id + ".json")
        if index.exists():
            old = verify(read_json(index), self.key)
            if old["payload_sha256"] != fingerprint:
                raise ValueError("CONFLICT: operation_key was reserved for a different payload")
            return self.read(old["job_id"]), False
        job_id = uuid.uuid4().hex
        record = {"job_id": job_id, "kind": kind, "operation_key": operation_key,
                  "payload": payload, "payload_sha256": fingerprint, "state": "preparing", "client_key": client_key}
        self.directory(job_id).mkdir(exist_ok=False)
        self.write(record)
        # Main-thread serialized reservation, exclusive index creation. A crash
        # leaving only a job record remains an explicit admission blocker.
        with index.open("xb") as handle:
            handle.write(encoded(signed({"job_id": job_id, "payload_sha256": fingerprint}, self.key)))
            handle.flush()
            os.fsync(handle.fileno())
        return record, True


# Prospective legacy producer storage; .87 can see only the conservative job.json view.
LEGACY_RECORD_PROTOCOL = "bridge-legacy-producer-v2"
LEGACY_RECORD_FILE = "job.v2.json"
LEGACY_RECORD_LIMIT = 1024 * 1024


def _legacy_raw(path, limit):
    with Path(path).open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("LEGACY_RECORD_INVALID: byte bound")
    return raw


def legacy_marker_identity(value):
    fields = ("record_protocol", "record_version", "job_id", "record_file", "writer_host_epoch", "creator", "writer_root_identity", "writer_root_path")
    if (not isinstance(value, dict) or value.get("record_protocol") != LEGACY_RECORD_PROTOCOL
            or value.get("record_version") != 2 or value.get("record_file") != LEGACY_RECORD_FILE):
        raise ValueError("LEGACY_RECORD_INVALID: marker protocol")
    identifier = value.get("job_id")
    if not isinstance(identifier, str) or len(identifier) != 16 or any(c not in "0123456789abcdef" for c in identifier):
        raise ValueError("LEGACY_RECORD_INVALID: producer ID")
    creator = value.get("creator")
    if (not isinstance(creator, dict) or not isinstance(value.get("writer_host_epoch"), str)
            or not value["writer_host_epoch"] or creator.get("host_epoch") != value["writer_host_epoch"]
            or not creator.get("principal_id") or not creator.get("credential_epoch")):
        raise ValueError("LEGACY_RECORD_INVALID: creator identity")
    return {name: value.get(name) for name in fields}


def read_legacy_record(root, identifier, read_raw=None):
    """Canonical existing-only reader, including bounded accounted inventory callers."""
    root = Path(root).resolve(strict=True)
    if not isinstance(identifier, str) or not 1 <= len(identifier) <= 128 or Path(identifier).name != identifier or identifier in {".", ".."}:
        raise ValueError("LEGACY_RECORD_INVALID: selector")
    directory = root / identifier
    marker_path, sidecar = directory / "job.json", directory / LEGACY_RECORD_FILE
    for path in (directory, marker_path, sidecar, root / ".recovery-key"):
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValueError("LEGACY_RECORD_INVALID: redirected storage")
    if not marker_path.is_file():
        if sidecar.exists(): raise ValueError("LEGACY_RECORD_INVALID: marker missing")
        return None
    read = read_raw or _legacy_raw
    def document(path):
        return json.loads(read(path, LEGACY_RECORD_LIMIT).decode("utf-8"), parse_constant=lambda _: (_ for _ in ()).throw(ValueError("LEGACY_RECORD_INVALID: nonfinite")))
    marker = document(marker_path)
    if not isinstance(marker, dict): raise ValueError("LEGACY_RECORD_INVALID: marker")
    if marker.get("record_protocol") != LEGACY_RECORD_PROTOCOL:
        if sidecar.exists(): raise ValueError("LEGACY_RECORD_INVALID: downgrade")
        return marker  # Historical unarmed records remain data/blockers; never mutable authority.
    identity = legacy_marker_identity(marker)
    stat = root.stat()
    if marker.get("job_id") != identifier or identity["writer_root_path"] != str(root) or identity["writer_root_identity"] != [stat.st_dev, stat.st_ino]:
        raise ValueError("LEGACY_RECORD_INVALID: root/ID")
    key = read(root / ".recovery-key", 33)
    if len(key) != 32: raise ValueError("LEGACY_RECORD_INVALID: existing key")
    record = verify(document(sidecar), key)
    if (legacy_marker_identity(record) != identity
            or record.get("compat_identity") != hashlib.sha256(encoded(identity)).hexdigest()):
        raise ValueError("LEGACY_RECORD_INVALID: sidecar identity")
    return record
