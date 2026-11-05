# SPDX-License-Identifier: GPL-3.0-or-later
"""Authenticated durable slot and idempotency receipts. Never adopts PIDs."""
import hashlib
import os
from pathlib import Path
import secrets
import uuid
from .candidate_store import encoded, atomic, signed, verify, read_json, sha


class Store:
    def __init__(self, root, *, create=True):
        self.root = Path(root).resolve()
        if not create:
            key_path = self.root / ".slot-key"
            with key_path.open("rb") as handle:
                self.key = handle.read(33)
            if len(self.key) != 32:
                raise ValueError("INTEGRITY_ERROR: existing store key")
            self.records_dir = self.root / "records"
            self.ops = self.root / "operations"
            return
        self.root.mkdir(parents=True, exist_ok=True)
        self.records_dir = self.root / "records"
        self.records_dir.mkdir(exist_ok=True)
        self.ops = self.root / "operations"
        self.ops.mkdir(exist_ok=True)
        path = self.root / ".slot-key"
        try:
            with path.open("xb") as handle:
                handle.write(secrets.token_bytes(32))
        except FileExistsError:
            pass
        self.key = path.read_bytes()
        if len(self.key) != 32:
            raise ValueError("INTEGRITY_ERROR: slot key")

    def directory(self, identifier):
        if (
            not isinstance(identifier, str)
            or len(identifier) != 32
            or any(c not in "0123456789abcdef" for c in identifier)
        ):
            raise ValueError("INVALID_INPUT: slot id")
        return self.root / "work" / identifier

    def write(self, record):
        atomic(
            self.records_dir / (record["slot_id"] + ".json"), signed(record, self.key)
        )

    def read(self, identifier):
        self.directory(identifier)
        value = verify(read_json(self.records_dir / (identifier + ".json")), self.key)
        if value.get("slot_id") != identifier:
            raise ValueError("INTEGRITY_ERROR: identity")
        return value

    def records(self):
        return [
            self.read(path.stem) for path in sorted(self.records_dir.glob("*.json"))
        ]

    def operation(self, client, kind, key, payload):
        if not isinstance(key, str) or not 1 <= len(key) <= 128:
            raise ValueError("INVALID_INPUT: operation_key")
        path = self.ops / (
            hashlib.sha256(encoded([client, kind, key])).hexdigest() + ".json"
        )
        digest = hashlib.sha256(encoded(payload)).hexdigest()
        if path.exists():
            value = verify(read_json(path), self.key)
            if value["payload_sha256"] != digest:
                raise ValueError("OPERATION_CONFLICT: key has different payload")
            return path, value, False
        value = {
            "version": 1,
            "kind": kind,
            "client_key": client,
            "payload_sha256": digest,
            "payload": payload,
            "state": "reserved",
            "slot_id": uuid.uuid4().hex,
        }
        self.receipt(path, value)
        return path, value, True

    def receipt(self, path, value):
        atomic(path, signed(value, self.key))
