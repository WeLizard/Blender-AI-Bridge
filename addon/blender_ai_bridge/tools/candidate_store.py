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
    def __init__(self, root):
        self.root = Path(root).resolve()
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
        atomic(self.path(record["job_id"]), signed(record, self.key))

    def records(self):
        for path in self.root.iterdir():
            if path.is_dir():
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
