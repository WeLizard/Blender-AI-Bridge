# SPDX-License-Identifier: GPL-3.0-or-later
"""Descriptive client context. Bearer holders share trust; this is not authority."""
from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType
import threading
import time

MAX_CLIENTS = 256
RECENT_SECONDS = 120
_LOCK = threading.RLock()
_CLIENTS = {}
_LEGACY_LEASE = {"lease_id": "", "label": ""}
_ACTOR = ContextVar("bridge_actor", default=None)
_FROZEN = ContextVar("bridge_actor_snapshot", default=None)


def validate(client_key="", name="", version=""):
    for field, value, maximum in (("client_key", client_key, 128), ("agent_name", name, 120), ("agent_version", version, 64)):
        if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError(field + " must be a bounded string without control characters")
    return MappingProxyType({"client_key": client_key, "agent_name": name, "agent_version": version,
                             "agent_label": (name + ("/" + version if version else "")) if name else ""})


def identity():
    return _ACTOR.get() or validate()


def _entry(actor):
    key = actor["client_key"]
    if key not in _CLIENTS:
        if len(_CLIENTS) >= MAX_CLIENTS:
            raise ValueError("CLIENT_REGISTRY_FULL: restart bridge to clear observed clients; leases are never evicted")
        _CLIENTS[key] = {**actor, "last_seen": time.time(), "pinned_scene": "", "lease_id": "", "label": ""}
    return _CLIENTS[key]


def observe(actor, pinned_scene=None):
    with _LOCK:
        item = _entry(actor)
        item.update(actor)
        item["last_seen"] = time.time()
        if pinned_scene is not None:
            if not isinstance(pinned_scene, str) or len(pinned_scene) > 255:
                raise ValueError("pinned scene must be a string of at most 255 characters")
            item["pinned_scene"] = pinned_scene


def lease():
    with _LOCK:
        actor = identity()
        item = _entry(actor) if actor["client_key"] else _LEGACY_LEASE
        return {"lease_id": item["lease_id"], "label": item["label"]}


def set_lease(lease_id, label):
    with _LOCK:
        actor = identity()
        item = _entry(actor) if actor["client_key"] else _LEGACY_LEASE
        previous = {"lease_id": item["lease_id"], "label": item["label"]}
        item.update(lease_id=lease_id, label=label)
        return previous


def snapshot():
    frozen = _FROZEN.get()
    if frozen is not None:
        return dict(frozen)
    current = lease()
    public={**identity(), "lease_id": current["lease_id"], "lease_label": current["label"]}
    try:
        from . import principal_auth,write_leases
        principal=principal_auth.current()
        public.update({key:principal[key] for key in ('principal_id','owner_principal_id','credential_epoch','host_epoch')})
        public['write_lease_id']=write_leases.context().get('lease_id','')
    except (ImportError,ValueError):pass
    return public


@contextmanager
def scope(actor, freeze=False):
    actor_token = _ACTOR.set(actor)
    frozen_token = _FROZEN.set(None)
    try:
        if freeze:
            _FROZEN.set(MappingProxyType(snapshot()))
        yield
    finally:
        _FROZEN.reset(frozen_token)
        _ACTOR.reset(actor_token)


def clients():
    now = time.time()
    with _LOCK:
        rows = []
        for item in _CLIENTS.values():
            current = item if item["client_key"] else _LEGACY_LEASE
            rows.append({**item, "lease_id": current["lease_id"], "lease_label": current["label"],
                         "label": current["label"],
                         "observed_recently": now - item["last_seen"] <= RECENT_SECONDS})
        return rows


def clear():
    with _LOCK:
        _CLIENTS.clear()
        _LEGACY_LEASE.update(lease_id="", label="")


def owner_key():
    """Authorization namespace is server-generated principal, never client label."""
    from . import principal_auth
    return principal_auth.owner_id()


def require_record_owner(record):
    creator=record.get('creator') or {}
    owner=(record.get('principal_id') or record.get('slot_owner_principal_id') or record.get('owner_principal_id')
           or creator.get('owner_principal_id') or creator.get('principal_id'))
    if not owner or owner!=owner_key():raise ValueError('JOB_OWNER_MISMATCH')
    return owner


def is_record_owner(record):
    try:require_record_owner(record);return True
    except ValueError:return False
