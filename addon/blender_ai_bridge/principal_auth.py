# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-launch principals. Client labels never confer authority; no bpy or network."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import hmac
import secrets
import threading
import time
import uuid
from types import MappingProxyType

_CURRENT = ContextVar('bridge_principal', default=None)
AUTHORITY = None
ROLES = frozenset({'reader', 'writer', 'admin'})
MAX_PRINCIPALS = 256

def _hash(secret):
    return hashlib.sha256(secret.encode('utf-8')).digest()

class Authority:
    def __init__(self, admin_secret, host_epoch=None, child_scope=""):
        if not isinstance(child_scope,str) or len(child_scope)>128:raise ValueError("CREDENTIAL_SCOPE_INVALID")
        self._child_scope=child_scope
        self.host_epoch = host_epoch or uuid.uuid4().hex
        self.lock = threading.RLock()
        self._rows = {}
        self._validators = {}
        self._admin = self._insert('admin', admin_secret)

    def _insert(self, role, secret=None, parent=None, scope='', principal_id=None):
        if role not in ROLES: raise ValueError('ROLE_INVALID')
        if len(self._rows) >= MAX_PRINCIPALS: raise ValueError('PRINCIPAL_CAPACITY')
        identifier = principal_id or uuid.uuid4().hex
        secret = secret or secrets.token_urlsafe(32)
        row = {'principal_id':identifier, 'role':role, 'credential_epoch':uuid.uuid4().hex,
               'host_epoch':self.host_epoch, 'revoked':False, 'scope':scope,
               'owner_principal_id':parent['owner_principal_id'] if parent else identifier,
               'parent_id':parent['principal_id'] if parent else '',
               'parent_epoch':parent['credential_epoch'] if parent else '', 'hash':_hash(secret)}
        self._rows[identifier] = row
        return {**self._public(row),'credential':identifier+'.'+secret}

    def grant(self, role):
        """Local owner UI only; intentionally not a registry tool."""
        with self.lock: return self._insert(role)

    def delegate(self, principal, slot_id):
        with self.lock:
            self.validate(principal)
            if principal['role'] not in {'writer','admin'} or principal['scope']:
                raise ValueError('CREDENTIAL_SCOPE_FORBIDDEN')
            return self._insert('writer', parent=principal, scope=slot_id)

    def revoke(self, principal_id):
        with self.lock:
            row=self._rows.get(principal_id)
            if row is None: raise ValueError('CREDENTIAL_UNKNOWN')
            row['revoked']=True

    def _public(self, row):
        return {k:v for k,v in row.items() if k!='hash'}

    def import_delegation(self, issued, parent_validator):
        """Private factory-child bootstrap only; callback denies if original parent is unreachable."""
        if (not isinstance(issued,dict) or issued.get('role')!='writer' or not self._child_scope or issued.get('scope')!=self._child_scope
                or not issued.get('parent_id') or not callable(parent_validator)):
            raise ValueError('CREDENTIAL_DELEGATION_INVALID')
        identifier,separator,secret=str(issued.get('credential','')).partition('.')
        if not separator or identifier!=issued.get('principal_id'):raise ValueError('CREDENTIAL_DELEGATION_INVALID')
        with self.lock:
            if identifier in self._rows or len(self._rows)>=MAX_PRINCIPALS:raise ValueError('PRINCIPAL_CAPACITY')
            fields=('principal_id','role','credential_epoch','revoked','scope','owner_principal_id','parent_id','parent_epoch')
            row={key:issued[key] for key in fields}
            row.update(host_epoch=self.host_epoch,hash=_hash(secret))
            self._rows[identifier]=row;self._validators[identifier]=parent_validator

    def validate(self, principal):
        with self.lock:
            row=self._rows.get(principal.get('principal_id')) if isinstance(principal,dict) or isinstance(principal,MappingProxyType) else None
            if row is None or self._public(row)!=dict(principal):raise ValueError('CREDENTIAL_REVOKED')
            if row['revoked']:raise ValueError('CREDENTIAL_REVOKED')
            validator=self._validators.get(row['principal_id'])
            if row['parent_id'] and validator is None:
                parent=self._rows.get(row['parent_id'])
                if not parent or parent['revoked'] or parent['credential_epoch']!=row['parent_epoch']:
                    raise ValueError('CREDENTIAL_REVOKED')
            snapshot=self._public(row)
        # No auth/family mutex spans a parent HTTP request.
        if validator is not None:
            try:valid=validator()
            except Exception:raise ValueError('CREDENTIAL_PARENT_UNREACHABLE') from None
            if not valid:raise ValueError('CREDENTIAL_REVOKED')
        with self.lock:
            if self._public(self._rows[snapshot['principal_id']])!=snapshot:raise ValueError('CREDENTIAL_REVOKED')
        return MappingProxyType(snapshot)

    def authenticate(self, credential, host_epoch=None):
        if host_epoch is not None and host_epoch!=self.host_epoch: raise ValueError('CREDENTIAL_EXPIRED')
        if not isinstance(credential,str) or len(credential)>512: raise ValueError('CREDENTIAL_INVALID')
        with self.lock:
            # Only the explicit per-launch STATE token has the trusted local admin route.
            admin=self._rows[self._admin['principal_id']]
            if hmac.compare_digest(_hash(credential),admin['hash']): row=admin
            else:
                identifier,separator,secret=credential.partition('.')
                row=self._rows.get(identifier)
                if not separator or row is None or not hmac.compare_digest(_hash(secret),row['hash']):
                    raise ValueError('CREDENTIAL_INVALID')
            if row['scope']:
                # A parent keeps a delegation row for INTERNAL revocation control,
                # never as an HTTP login for its own live document.
                if row['principal_id'] not in self._validators or row['scope']!=self._child_scope:
                    raise ValueError('CREDENTIAL_SCOPE_WRONG_HOST')
                if host_epoch!=self.host_epoch:raise ValueError('CREDENTIAL_EXPIRED')
            snapshot=self._public(row)
        return self.validate(snapshot)

    def public(self):
        with self.lock: return [self._public(row) for row in self._rows.values()]


def current():
    principal=_CURRENT.get()
    if principal is None: raise ValueError('CREDENTIAL_REQUIRED')
    return principal

@contextmanager
def scope(principal):
    token=_CURRENT.set(principal)
    try: yield
    finally: _CURRENT.reset(token)

def require():
    principal=current()
    if AUTHORITY is None: raise ValueError('CREDENTIAL_REQUIRED')
    return AUTHORITY.validate(principal)

def owner_id():
    return require()['owner_principal_id']


def validate_actor(actor):
    """Revalidate a queued owned worker's recorded credential generation, not its label."""
    if AUTHORITY is None:raise ValueError('CREDENTIAL_REQUIRED')
    with AUTHORITY.lock:
        row=AUTHORITY._rows.get(actor.get('principal_id'))
        if (row is None or row['credential_epoch']!=actor.get('credential_epoch')
                or row['host_epoch']!=actor.get('host_epoch')):raise ValueError('CREDENTIAL_REVOKED')
        snapshot=AUTHORITY._public(row)
    return AUTHORITY.validate(snapshot)
