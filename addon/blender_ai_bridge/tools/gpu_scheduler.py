# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded durable shared admission. No bpy, daemon, PID probing or GPU calls."""
from contextlib import contextmanager
import hashlib
import hmac
import json
import math
from itertools import islice
import os
from pathlib import Path
import secrets
import time
import uuid
from .candidate_store import atomic, encoded, signed, verify
from .slot_lock import CoordinatorLock

PROTOCOL = 1
MAX_PENDING = 128
MAX_LEDGER_BYTES = 1024 * 1024
MAX_RECORD_BYTES = 4096
MAX_ARCHIVE = 10000
TERMINAL = frozenset({"finished", "cancelled", "exit_proven"})
BLOCKING = frozenset({"offered", "running", "cancel_requested", "ownership_unknown"})


def file_identity(path):
    stat = Path(path).stat()
    if not stat.st_ino:
        raise ValueError("GPU_IDENTITY_UNSUPPORTED")
    return [stat.st_dev, stat.st_ino]


def _bounded_json(path, limit):
    with Path(path).open("rb") as handle: raw=handle.read(limit+1)
    if len(raw)>limit: raise ValueError("GPU_LEDGER_INVALID: byte limit")
    return json.loads(raw.decode("utf-8"),parse_constant=lambda value: (_ for _ in ()).throw(ValueError("GPU_LEDGER_INVALID: nonfinite")))


class Scheduler:
    def __init__(self, root, *, pending_limit=MAX_PENDING, archive_limit=MAX_ARCHIVE):
        self.last_error = None
        self.root = Path(root).resolve()
        if not Path(root).is_absolute():
            raise ValueError("GPU_CONFIG_INVALID: absolute shared root required")
        self.pending_limit = min(MAX_PENDING, pending_limit)
        self.archive_limit = min(MAX_ARCHIVE, archive_limit)
        self.root.mkdir(parents=True, exist_ok=True)
        self.root_identity = file_identity(self.root)
        self.lock_identity = None
        self.key = None
        with self._lock():
            names = set(islice((p.name for p in self.root.iterdir()),16))
            key_path = self.root / ".gpu-key"
            ledger_path = self.root / "ledger.json"
            if not key_path.exists() and not ledger_path.exists():
                if names - {".transaction"}:
                    raise ValueError("GPU_ROOT_UNKNOWN: preserve existing target")
                with key_path.open("xb") as handle:
                    handle.write(secrets.token_bytes(32));handle.flush();os.fsync(handle.fileno())
                with key_path.open("rb") as key_handle: self.key = key_handle.read(33)
                self.lock_identity = file_identity(self.root / ".transaction/.coordinator-lock")
                (self.root / "archive").mkdir()
                (self.root / "lifetimes").mkdir()
                self._write({"version": PROTOCOL, "scheduler_epoch": uuid.uuid4().hex,
                             "root_identity": self.root_identity, "lock_identity": self.lock_identity,
                             "sequence": 0, "archive_count": 0, "owners": {}, "records": {}, "prior_work": {}})
            else:
                if not key_path.is_file() or not ledger_path.is_file():
                    raise ValueError("GPU_ROOT_UNKNOWN: incomplete scheduler initialization")
                with key_path.open("rb") as key_handle: self.key = key_handle.read(33)
                if len(self.key) != 32: raise ValueError("GPU_INTEGRITY_ERROR: key")
                document = self._read()
                self.lock_identity = document["lock_identity"]
                self._validate_identity(document)
        with self.transaction() as document:
            self.epoch = document["scheduler_epoch"]

    @classmethod
    def open_existing(cls, root):
        """Authenticated existing-only view. No initialization, expiry or ledger writes."""
        original = Path(root)
        if not original.is_absolute() or original.is_symlink():
            raise ValueError("GPU_CONFIG_INVALID: existing absolute root required")
        self = cls.__new__(cls)
        self.root = original.resolve(strict=True)
        self.root_identity = file_identity(self.root)
        self.pending_limit, self.archive_limit = MAX_PENDING, MAX_ARCHIVE
        self.lock_identity, self.last_error = None, None
        self._existing_only = True
        with (self.root / ".gpu-key").open("rb") as handle:
            self.key = handle.read(33)
        if len(self.key) != 32:
            raise ValueError("GPU_INTEGRITY_ERROR: key")
        with self._lock():
            document = self._read()
            self.lock_identity = document["lock_identity"]
            self._validate_identity(document)
            self.epoch = document["scheduler_epoch"]
        return self

    @contextmanager
    def _lock(self):
        deadline = time.monotonic() + 0.35
        while True:
            try:
                lease = CoordinatorLock(self.root / ".transaction", create=not getattr(self, "_existing_only", False))
                break
            except ValueError as exc:
                if time.monotonic() >= deadline:
                    raise ValueError("GPU_SCHEDULER_BUSY: retry without effects") from exc
                time.sleep(0.005)
        try: yield
        finally: lease.close()

    @staticmethod
    def _identity(value, task=False):
        fields={"family_epoch","worker_epoch"}
        if task: fields|={"scheduler_epoch","task_id","reservation_nonce"}
        if not isinstance(value,dict) or set(value)!=fields: raise ValueError("GPU_LEDGER_INVALID: identity")
        if any(not isinstance(v,str) or not 1<=len(v)<=128 for v in value.values()): raise ValueError("GPU_LEDGER_INVALID: identity value")
        if task and (len(value["scheduler_epoch"])!=32 or len(value["reservation_nonce"])!=32): raise ValueError("GPU_LEDGER_INVALID: epoch/nonce")

    def _validate_document(self,value):
        required={"version","scheduler_epoch","root_identity","lock_identity","sequence","archive_count","owners","records","prior_work"}
        if (not isinstance(value,dict) or set(value)!=required or type(value["version"]) is not int or value["version"]!=PROTOCOL
                or not isinstance(value["scheduler_epoch"],str) or len(value["scheduler_epoch"])!=32): raise ValueError("GPU_LEDGER_INVALID")
        for name in ("sequence","archive_count"):
            if type(value[name]) is not int or value[name]<0: raise ValueError("GPU_LEDGER_INVALID: counter")
        if value["archive_count"]>MAX_ARCHIVE: raise ValueError("GPU_LEDGER_INVALID: archive capacity")
        if not isinstance(value["records"],dict) or not isinstance(value["owners"],dict): raise ValueError("GPU_LEDGER_INVALID")
        if len(value["records"])>MAX_PENDING or len(value["owners"])>MAX_PENDING: raise ValueError("GPU_LEDGER_INVALID: capacity")
        if not isinstance(value["prior_work"],dict) or len(value["records"])+len(value["prior_work"])>MAX_PENDING: raise ValueError("GPU_LEDGER_INVALID: pending capacity")
        for key,record in value["prior_work"].items():
            self._validate_prior(record)
            if key!=self.prior_key(record["identity"]): raise ValueError("GPU_LEDGER_INVALID: prior key")
        sequences=set()
        for key,record in value["owners"].items():
            if not isinstance(record,dict) or set(record)!={"identity","lifetime_identity","state"} or record["state"]!="armed": raise ValueError("GPU_LEDGER_INVALID: owner")
            self._identity(record["identity"])
            if key!=self.owner_key(record["identity"]): raise ValueError("GPU_LEDGER_INVALID: owner key")
            if not isinstance(record["lifetime_identity"],list) or len(record["lifetime_identity"])!=2 or any(type(x) is not int for x in record["lifetime_identity"]): raise ValueError("GPU_LEDGER_INVALID: lifetime")
        for key,record in value["records"].items():
            if not isinstance(record,dict) or set(record)!={"identity","state","sequence","expires_at"}: raise ValueError("GPU_LEDGER_INVALID: task")
            self._identity(record["identity"],True)
            if (record["state"] not in {"queued"}|BLOCKING or record["identity"]["scheduler_epoch"]!=value["scheduler_epoch"]
                    or key!=self.task_key(record["identity"]) or self.owner_key(record["identity"]) not in value["owners"]): raise ValueError("GPU_LEDGER_INVALID: task state")
            seq=record["sequence"]
            if type(seq) is not int or not 1<=seq<=value["sequence"] or seq in sequences: raise ValueError("GPU_LEDGER_INVALID: FIFO")
            sequences.add(seq)
            expiry=record["expires_at"]
            if type(expiry) not in {int,float} or not math.isfinite(expiry): raise ValueError("GPU_LEDGER_INVALID: expiry")
        if any(len(encoded(r))>MAX_RECORD_BYTES for r in list(value["records"].values())+list(value["owners"].values())+list(value["prior_work"].values())): raise ValueError("GPU_LEDGER_INVALID: record bytes")

    def _read(self):
        value=verify(_bounded_json(self.root/"ledger.json",MAX_LEDGER_BYTES),self.key)
        self._validate_document(value)
        return value

    def _write(self, value):
        self._validate_document(value)
        document = signed(value, self.key)
        if len(encoded(document)) > MAX_LEDGER_BYTES:
            raise ValueError("GPU_LEDGER_FULL: preserve existing ledger")
        atomic(self.root / "ledger.json", document)

    def _validate_identity(self, document):
        if file_identity(self.root) != self.root_identity or document["root_identity"] != self.root_identity:
            raise ValueError("GPU_ROOT_CHANGED: restart after repairing storage")
        actual = file_identity(self.root / ".transaction/.coordinator-lock")
        if actual != document["lock_identity"] or (self.lock_identity and actual != self.lock_identity):
            raise ValueError("GPU_LOCK_REPLACED: no admission")

    @contextmanager
    def transaction(self):
        try:
            with self._transaction() as document:
                yield document
            self.last_error=None
        except Exception as exc:
            self.last_error=str(exc)
            raise

    @contextmanager
    def _transaction(self):
        with self._lock():
            document = self._read()
            self._validate_identity(document)
            original = encoded(document)
            covered = self._effective(document)
            # Recover the archive-first terminal commit without reviving a task.
            for key, record in list(document["records"].items()):
                if key in covered["tasks"]: continue
                receipt = self._receipt(key)
                if receipt:
                    if receipt["identity"] != record["identity"]:
                        raise ValueError("GPU_RECEIPT_CONFLICT")
                    document["archive_count"] = max(document["archive_count"], receipt["archive_sequence"])
                    del document["records"][key]
            for key, owner in list(document["owners"].items()):
                if key in covered["owners"]: continue
                receipt = self._receipt("owner-" + key)
                if receipt:
                    if receipt["identity"] != owner["identity"]: raise ValueError("GPU_RECEIPT_CONFLICT")
                    document["archive_count"] = max(document["archive_count"], receipt["archive_sequence"])
                    if not self._owner_referenced(document, key):
                        del document["owners"][key]
            for key,record in list(document["prior_work"].items()):
                if key in covered["prior"]: continue
                receipt=self._receipt(self.prior_receipt_key(record["identity"],record["evidence_digest"]))
                if receipt:
                    document["archive_count"]=max(document["archive_count"],receipt["archive_sequence"])
                    del document["prior_work"][key]
            # Pre-execution expiry always writes a terminal tombstone.
            for key, record in list(document["records"].items()):
                if key not in covered["tasks"] and record["state"] in {"queued", "offered"} and time.time() >= record["expires_at"]:
                    self._terminal(document, key, record, "cancelled")
            yield document
            if encoded(document) != original:
                self._write(document)

    def _owner_referenced(self, document, key):
        return any(self.owner_key(record["identity"]) == key for record in document["records"].values())

    def _effective(self, document):
        from .recovery import effective_resolution
        return effective_resolution(self, document)

    def _receipt(self, key):
        path = self.root / "archive" / (key + ".json")
        if not path.exists(): return None
        value = verify(_bounded_json(path, MAX_RECORD_BYTES + 1024), self.key)
        if key.startswith("prior-"):
            fields={"identity","state","archive_sequence","source_evidence_digest","completion_evidence_digest"}
            if not isinstance(value,dict) or set(value)!=fields or value["state"]!="prior_resolved": raise ValueError("GPU_RECEIPT_INVALID")
            self._validate_prior_identity(value["identity"])
            if key!=self.prior_receipt_key(value["identity"],value["source_evidence_digest"]): raise ValueError("GPU_RECEIPT_INVALID")
            if type(value["archive_sequence"]) is not int or not 1<=value["archive_sequence"]<=MAX_ARCHIVE: raise ValueError("GPU_RECEIPT_INVALID")
            return value
        if not isinstance(value,dict) or set(value)!={"identity","state","archive_sequence"}: raise ValueError("GPU_RECEIPT_INVALID")
        self._identity(value["identity"],not key.startswith("owner-"))
        expected=("owner-"+self.owner_key(value["identity"]) if key.startswith("owner-") else self.task_key(value["identity"]))
        states={"retired"} if key.startswith("owner-") else TERMINAL
        if (expected!=key or value["state"] not in states or type(value["archive_sequence"]) is not int
                or not 1<=value["archive_sequence"]<=MAX_ARCHIVE): raise ValueError("GPU_RECEIPT_INVALID")
        return value

    @staticmethod
    def owner_key(identity):
        return hashlib.sha256(encoded([identity["family_epoch"], identity["worker_epoch"]])).hexdigest()

    @staticmethod
    def task_key(identity):
        return hashlib.sha256(encoded(identity)).hexdigest()

    def _cap(self, identity):
        return hmac.new(self.key, b"execution-v1\0" + encoded(identity), hashlib.sha256).hexdigest()

    def _lookup(self, document, ticket):
        identity = {key: ticket[key] for key in ("scheduler_epoch", "family_epoch", "worker_epoch", "task_id", "reservation_nonce")}
        if identity["scheduler_epoch"] != document["scheduler_epoch"] or not hmac.compare_digest(str(ticket.get("capability", "")), self._cap(identity)):
            raise ValueError("GPU_CAPABILITY_INVALID")
        key = self.task_key(identity)
        record = document["records"].get(key) or self._receipt(key)
        if not record or record["identity"] != identity: raise ValueError("GPU_RESERVATION_UNKNOWN")
        if key in self._effective(document)["tasks"]:
            terminal = self._receipt(key)
            state = terminal["state"] if terminal else "exit_proven"
            record = dict(record, original_state=record["state"], state=state, resolution_state="resolved_retained")
        return key, record

    def register(self, identity, lifetime):
        with self.transaction() as document:
            key = self.owner_key(identity)
            if self._receipt("owner-" + key): raise ValueError("GPU_OWNER_RETIRED")
            if key in self._effective(document)["owners"]: raise ValueError("GPU_OWNER_RETIRED")
            if len(document["owners"]) >= self.pending_limit and key not in document["owners"]:
                raise ValueError("GPU_OWNER_CAPACITY")
            if document["archive_count"] + len(document["owners"]) + len(document["records"]) + len(document["prior_work"]) + (0 if key in document["owners"] else 1) > self.archive_limit: raise ValueError("SCHEDULER_ARCHIVE_FULL")
            expected_path = self.root / "lifetimes" / (key + ".lock")
            if lifetime != file_identity(expected_path): raise ValueError("GPU_LIFETIME_IDENTITY_INVALID")
            record = {"identity": identity, "lifetime_identity": lifetime, "state": "armed"}
            old = document["owners"].get(key)
            if old and old != record: raise ValueError("GPU_OWNER_CONFLICT")
            document["owners"][key] = record
            return {"armed": True}

    def enqueue(self, owner, task_id, nonce=None):
        if not isinstance(task_id, str) or not 1 <= len(task_id) <= 128: raise ValueError("GPU_TASK_INVALID")
        nonce = nonce or uuid.uuid4().hex
        if not isinstance(nonce, str) or len(nonce) != 32: raise ValueError("GPU_NONCE_INVALID")
        with self.transaction() as document:
            identity = {"scheduler_epoch": document["scheduler_epoch"], "family_epoch": owner["family_epoch"],
                        "worker_epoch": owner["worker_epoch"], "task_id": task_id, "reservation_nonce": nonce}
            ticket = {**identity, "capability": self._cap(identity)}
            key = self.task_key(identity)
            covered = self._effective(document)
            if self.owner_key(owner) in covered["owners"] or (self.owner_key(owner) in document["owners"] and self._receipt("owner-" + self.owner_key(owner))): raise ValueError("GPU_OWNER_RETIRED")
            if key in covered["tasks"]: raise ValueError("GPU_TASK_RESOLVED_RETAINED")
            if key in document["records"] or self._receipt(key): return ticket
            if self.owner_key(owner) not in document["owners"]: raise ValueError("GPU_OWNER_NOT_ARMED")
            if document["archive_count"] + len(document["owners"]) + len(document["records"]) + len(document["prior_work"]) + 1 > self.archive_limit:
                raise ValueError("SCHEDULER_ARCHIVE_FULL: preserve terminal receipts; verified maintenance required")
            if len(document["records"])+len(document["prior_work"]) >= self.pending_limit: raise ValueError("GPU_QUEUE_FULL")
            document["sequence"] += 1
            record = {"identity": identity, "state": "queued", "sequence": document["sequence"], "expires_at": time.time() + 120}
            if len(encoded(record)) > MAX_RECORD_BYTES: raise ValueError("GPU_RECORD_TOO_LARGE")
            document["records"][key] = record
            return ticket

    def offer(self, ticket):
        with self.transaction() as document:
            key, record = self._lookup(document, ticket)
            if self._receipt("owner-" + self.owner_key(record["identity"])): return {"offered":False,"state":"owner_retired"}
            if record["state"] == "offered": return {"offered": True, "state": "offered"}
            if record["state"] != "queued": return {"offered": False, "state": record["state"]}
            if self.owner_key(record["identity"]) not in document["owners"]:
                return {"offered": False, "state": "owner_retired"}
            covered = self._effective(document)
            if any(key not in covered["prior"] for key in document["prior_work"]): return {"offered":False,"state":"prior_work_blocked"}
            active = [row for key,row in document["records"].items() if key not in covered["tasks"]]
            blocked = any(item["state"] in BLOCKING for item in active)
            head = min(active, key=lambda item: item["sequence"])
            if not blocked and head is record:
                record.update(state="offered", expires_at=time.time() + 30)
                return {"offered": True, "state": "offered"}
            return {"offered": False, "state": "queued"}

    def activate(self, ticket):
        with self.transaction() as document:
            _key, record = self._lookup(document, ticket)
            if self._receipt("owner-" + self.owner_key(record["identity"])): return {"entered":False,"state":"owner_retired"}
            if record["state"] != "offered": return {"entered": False, "state": record["state"]}
            covered = self._effective(document)
            if any(key not in covered["prior"] for key in document["prior_work"]): return {"entered":False,"state":"prior_work_blocked"}
            if self.owner_key(record["identity"]) not in document["owners"]:
                return {"entered": False, "state": "owner_retired"}
            record["state"] = "running"
            return {"entered": True, "state": "running"}

    def _terminal(self, document, key, record, state):
        old = self._receipt(key)
        if old:
            document["archive_count"] = max(document["archive_count"], old["archive_sequence"])
        else:
            if document["archive_count"] >= self.archive_limit: raise ValueError("SCHEDULER_ARCHIVE_FULL")
            value = {"identity": record["identity"], "state": state, "archive_sequence": document["archive_count"] + 1}
            atomic(self.root / "archive" / (key + ".json"), signed(value, self.key))
            document["archive_count"] += 1
        document["records"].pop(key, None)

    def cancel(self, ticket):
        with self.transaction() as document:
            key, record = self._lookup(document, ticket)
            if record["state"] in {"queued", "offered"}: self._terminal(document, key, record, "cancelled")
            elif record["state"] not in TERMINAL: record["state"] = "cancel_requested"
            return {"state": "cancelled" if record["state"] in {"queued", "offered"} else record["state"]}

    def finish(self, ticket):
        with self.transaction() as document:
            key, record = self._lookup(document, ticket)
            if record["state"] in TERMINAL: return {"finished": True, "state": record["state"]}
            if record["state"] not in {"running", "cancel_requested", "ownership_unknown"}: raise ValueError("GPU_NOT_RUNNING")
            self._terminal(document, key, record, "finished")
            return {"finished": True, "state": "finished"}

    def status_identity(self, identity):
        """Internal read-only lookup; never creates a reservation or returns a capability."""
        self._identity(identity, True)
        with self._lock():
            document = self._read()
            self._validate_identity(document)
            key, record = self._lookup(document, {**identity, "capability": self._cap(identity)})
            receipt = self._receipt(key)
            if receipt:
                if receipt["identity"] != record["identity"]: raise ValueError("GPU_RECEIPT_CONFLICT")
                record = receipt
            return {"state": record["state"]}

    def status(self, ticket):
        with self.transaction() as document:
            _key, record = self._lookup(document, ticket)
            return {"state": record["state"]}

    def recover(self, identity):
        # The exact armed immutable file must exist and become lockable. No PID query.
        from .gpu_worker import prove_lifetime_exit
        key = self.owner_key(identity)
        with self.transaction() as document:
            owner = document["owners"].get(key)
            receipt = self._receipt("owner-" + key)
            if receipt:
                if receipt["identity"] != identity: raise ValueError("GPU_RECEIPT_CONFLICT")
                return {"exit_proven":True}
            if key in self._effective(document)["owners"]: return {"exit_proven": True, "resolution_state": "resolved_retained"}
            if not owner:
                if self._receipt("owner-" + key): return {"exit_proven": True}
                raise ValueError("GPU_OWNER_UNKNOWN")
            expected = owner["lifetime_identity"]
        proof = prove_lifetime_exit(self.root / "lifetimes" / (key + ".lock"), expected, identity)
        if not proof: return {"exit_proven": False}
        return self.retire(identity, proof)

    def retire(self, identity, proof):
        from .gpu_worker import ExitProof
        if not isinstance(proof, ExitProof) or proof.identity != identity: raise ValueError("GPU_EXIT_PROOF_REQUIRED")
        key = self.owner_key(identity)
        try:
            with self.transaction() as document:
                owner = document["owners"].get(key)
                if key in self._effective(document)["owners"]: return {"exit_proven": True, "resolution_state": "resolved_retained"}
                if owner is None:
                    if self._receipt("owner-" + key): return {"exit_proven": True}
                    raise ValueError("GPU_OWNER_UNKNOWN")
                proof.validate(owner["lifetime_identity"])
                covered = self._effective(document)
                for task_key, record in list(document["records"].items()):
                    if self.owner_key(record["identity"]) == key and task_key not in covered["tasks"]:
                        self._terminal(document, task_key, record, "exit_proven")
                receipt_key = "owner-" + key
                if not self._receipt(receipt_key):
                    value = {"identity": owner["identity"], "state": "retired", "archive_sequence": document["archive_count"] + 1}
                    if document["archive_count"] >= self.archive_limit: raise ValueError("SCHEDULER_ARCHIVE_FULL")
                    atomic(self.root / "archive" / (receipt_key + ".json"), signed(value, self.key))
                    document["archive_count"] += 1
                if not self._owner_referenced(document, key):
                    del document["owners"][key]
                return {"exit_proven": True}
        finally: proof.close()

    @staticmethod
    def _validate_prior_identity(identity):
        if not isinstance(identity,dict) or set(identity)!={"source_namespace","original_id","kind"}: raise ValueError("GPU_PRIOR_INVALID")
        if any(not isinstance(x,str) or not 1<=len(x)<=128 for x in identity.values()): raise ValueError("GPU_PRIOR_INVALID")
        if len(identity["source_namespace"])!=64: raise ValueError("GPU_PRIOR_INVALID: namespace")

    @staticmethod
    def prior_key(identity):
        return hashlib.sha256(encoded(identity)).hexdigest()

    @classmethod
    def prior_receipt_key(cls, identity, digest):
        return "prior-"+cls.prior_key(identity)+"-"+digest

    def _validate_prior(self, record):
        if not isinstance(record,dict) or set(record)!={"identity","state","evidence_digest","unknown_reason"}: raise ValueError("GPU_PRIOR_INVALID")
        self._validate_prior_identity(record["identity"])
        if (record["state"]!="prior_work_blocker" or not isinstance(record["evidence_digest"],str) or len(record["evidence_digest"])!=64
                or not isinstance(record["unknown_reason"],str) or len(record["unknown_reason"])>256 or len(encoded(record))>MAX_RECORD_BYTES): raise ValueError("GPU_PRIOR_INVALID")

    def publish_prior(self, records):
        if not isinstance(records,list) or len(records)>MAX_PENDING: raise ValueError("GPU_PRIOR_CAPACITY")
        for record in records:self._validate_prior(record)
        with self.transaction() as document:
            for record in records:
                key=self.prior_key(record["identity"])
                receipt=self._receipt(self.prior_receipt_key(record["identity"],record["evidence_digest"]))
                if receipt: continue  # A delayed old snapshot cannot revive completed work.
                old=document["prior_work"].get(key)
                if old:
                    if old["evidence_digest"]!=record["evidence_digest"]: raise ValueError("GPU_PRIOR_EVIDENCE_CONFLICT")
                    continue
                if len(document["records"])+len(document["prior_work"])>=self.pending_limit: raise ValueError("GPU_PRIOR_CAPACITY")
                if document["archive_count"]+len(document["owners"])+len(document["records"])+len(document["prior_work"])+1>self.archive_limit: raise ValueError("SCHEDULER_ARCHIVE_FULL")
                document["prior_work"][key]=record
            return {"published":True,"blockers":len(document["prior_work"])}

    def prior_records(self, namespaces=None):
        with self.transaction() as document:
            covered = self._effective(document)
            return [dict(r) for key,r in document["prior_work"].items() if key not in covered["prior"] and (namespaces is None or r["identity"]["source_namespace"] in namespaces)]

    def resolve_prior(self, identity, proof):
        from .gpu_worker import PriorCompletion
        if not isinstance(proof,PriorCompletion): raise ValueError("GPU_PRIOR_TECHNICAL_PROOF_REQUIRED")
        with self.transaction() as document:
            key=self.prior_key(identity);record=document["prior_work"].get(key)
            if key in self._effective(document)["prior"]: return {"resolved":True,"resolution_state":"resolved_retained"}
            if record is None:return {"resolved":True}
            proof.validate(identity,record["evidence_digest"])
            receipt_key=self.prior_receipt_key(identity,record["evidence_digest"])
            if not self._receipt(receipt_key):
                if document["archive_count"]>=self.archive_limit: raise ValueError("SCHEDULER_ARCHIVE_FULL")
                receipt={"identity":identity,"state":"prior_resolved","source_evidence_digest":record["evidence_digest"],
                         "completion_evidence_digest":proof.evidence_digest,"archive_sequence":document["archive_count"]+1}
                atomic(self.root/"archive"/(receipt_key+".json"),signed(receipt,self.key));document["archive_count"]+=1
            del document["prior_work"][key]
            return {"resolved":True}

    def recover_all(self):
        with self.transaction() as document:
            covered=self._effective(document)
            owners=[record["identity"] for key,record in document["owners"].items() if key not in covered["owners"]]
        for identity in owners: self.recover(identity)

    def family_busy(self, family_epoch):
        with self.transaction() as document:
            covered=self._effective(document)
            return any(r["identity"]["family_epoch"]==family_epoch for key,r in document["records"].items() if key not in covered["tasks"])

    def owner_busy(self, identity):
        key=self.owner_key(identity)
        with self.transaction() as document:
            covered=self._effective(document)
            return any(self.owner_key(r["identity"])==key for task,r in document["records"].items() if task not in covered["tasks"])

    def health(self):
        with self.transaction() as document:
            covered=self._effective(document)
            records=[row for key,row in document["records"].items() if key not in covered["tasks"]]
            return {"scope": "participating_bridge_runtimes", "enabled": True,
                    "blocked": any(key not in covered["prior"] for key in document["prior_work"]) or any(r["state"] in {"running", "cancel_requested", "ownership_unknown"} for r in records),
                    "protocol": PROTOCOL, "pending": len(records), "retained": len(covered["tasks"]),
                    "archive_full": document["archive_count"] >= self.archive_limit}
