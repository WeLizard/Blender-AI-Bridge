# SPDX-License-Identifier: GPL-3.0-or-later
"""Mandatory host-wide write lease. Pure CPU/locks; HTTP fast paths never touch bpy."""
from contextlib import contextmanager
from contextvars import ContextVar
import hmac
import math
import secrets
import threading
import time
import uuid

META_KEY='blender_ai_bridge/write_context'
_CONTEXT=ContextVar('bridge_write_context',default=None)
_NONCE=ContextVar('bridge_acquire_nonce',default=None)
MANAGER=None
# Revision drift under a lease is resolved from the owner change log (revision_context):
# - only benign owner activity (selection, view, mode, frame, annotations) -> rebase, always;
# - owner edited an object/material/image this lease already wrote -> LEASE_CONFLICT, always;
# - other owner content edits -> rebase with the live_coedit preference, else STALE_OBSERVATION.
# Exclusivity between agents, credentials, expiry and scene/document targets stay enforced.
COEDIT=False
MAX_TOUCHED=1024

def set_coedit(value):
    global COEDIT
    COEDIT=bool(value)

@contextmanager
def scope(context,nonce=None):
    if context is not None and not isinstance(context,dict): raise ValueError('LEASE_INVALID')
    token=_CONTEXT.set(dict(context) if context is not None else {})
    nonce_token=_NONCE.set(nonce)
    try:yield
    finally:
        _CONTEXT.reset(token);_NONCE.reset(nonce_token)

def context():return dict(_CONTEXT.get() or {})

def acquire_nonce():
    nonce=_NONCE.get()
    if not isinstance(nonce,str) or not 1<=len(nonce)<=128:raise ValueError('LEASE_PRIVATE_TRANSPORT_REQUIRED')
    return nonce

class LeaseManager:
    def __init__(self,validate,clock=time.monotonic):
        self.validate=validate;self.clock=clock;self.lock=threading.RLock()
        self._lease=None;self._receipts={};self._inflight={}

    @staticmethod
    def _ttl(value):
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not 1<=value<=3600:
            raise ValueError('LEASE_TTL_INVALID: use 1..3600 seconds')
        return float(value)

    def _refresh(self):
        item=self._lease
        if item is None:return
        try:self.validate(item['principal'])
        except ValueError:item['closed']=True
        if self.clock()>=item['deadline']:item['closed']=True
        if item['closed'] and not item['inflight']:self._lease=None

    def _public(self,item):
        public={key:item[key] for key in ('lease_id','principal_id','host_epoch','document_epoch','scene_id','revision','deadline')}
        public['coedit_rebases']=item.get('rebases',0)
        return public

    @staticmethod
    def _rebase(item,from_revision,changes_since,digest=None):
        """Decide whether owner activity since from_revision lets the lease move on. A conflict is
        an owner change of a datablock this lease wrote whose content digest differs from the one
        recorded after the agent's write (Edit Mode enter/exit alone keeps it). Without a digest
        callback, or for types without content evidence, every such change is a conflict."""
        changed,unknown=changes_since(from_revision) if changes_since is not None else (frozenset(),True)
        touched=item.get('touched',{})
        conflict=[]
        for key in sorted(set(changed)&set(touched)):
            current=digest(key) if digest is not None else None
            if current is None or current!=touched[key]:conflict.append(key)
        if conflict:raise ValueError('LEASE_CONFLICT: the owner changed what this lease wrote: '+', '.join(conflict[:8]))
        if (changed or unknown) and not COEDIT:raise ValueError('STALE_OBSERVATION')

    def acquire(self,principal,target,expected_revision,ttl_seconds,nonce,changes_since=None,digest=None):
        ttl=self._ttl(ttl_seconds)
        if not isinstance(nonce,str) or not 1<=len(nonce)<=128:raise ValueError('LEASE_NONCE_INVALID')
        with self.lock:
            principal=self.validate(principal)
            if principal['role'] not in {'writer','admin'} or principal['scope']:raise ValueError('ROLE_FORBIDDEN')
            key=(principal['principal_id'],principal['credential_epoch'],nonce)
            old=self._receipts.get(key)
            signature=(dict(target),expected_revision,ttl)
            if old:
                if old['signature']!=signature:raise ValueError('LEASE_NONCE_CONFLICT')
                return dict(old['public'])
            self._refresh()
            if self._lease is not None:raise ValueError('LEASE_HELD')
            if len(self._receipts)>=128:raise ValueError('LEASE_RECEIPT_CAPACITY')
            if target['host_epoch']!=principal['host_epoch']:raise ValueError('LEASE_HOST_CHANGED')
            item={**target,'principal':dict(principal),'principal_id':principal['principal_id'],
                  'lease_id':uuid.uuid4().hex,'token':secrets.token_urlsafe(32),'deadline':self.clock()+ttl,
                  'inflight':0,'closed':False,'rebases':0,'touched':{}}
            if target['revision']!=expected_revision:
                self._rebase(item,expected_revision,changes_since,digest);item['rebases']=1
            self._lease=item
            public=self._public(item)
            self._receipts[key]={'signature':signature,'public':dict(public),'item':item}
            return public

    def private_delivery(self,principal,nonce):
        with self.lock:
            principal=self.validate(principal)
            receipt=self._receipts.get((principal['principal_id'],principal['credential_epoch'],nonce))
            if receipt is None:raise ValueError('LEASE_RECEIPT_UNKNOWN')
            return self._context(receipt['item'])

    def _context(self,item):
        return {'lease_id':item['lease_id'],'lease_token':item['token'],'host_epoch':item['host_epoch'],
                'document_epoch':item['document_epoch'],'scene_id':item['scene_id'],'expected_revision':item['revision']}

    def _holder(self,principal,context,allow_closed=False):
        principal=self.validate(principal)
        item=self._lease
        self._refresh()
        if not context:raise ValueError('LEASE_REQUIRED')
        if item is None:raise ValueError('LEASE_EXPIRED')
        if (principal['principal_id']!=item['principal_id'] or principal['credential_epoch']!=item['principal']['credential_epoch']
                or context.get('lease_id')!=item['lease_id'] or not isinstance(context.get('lease_token'),str)
                or not hmac.compare_digest(context['lease_token'],item['token'])):raise ValueError('LEASE_INVALID')
        if item['closed'] and not allow_closed:raise ValueError('LEASE_EXPIRED')
        for key in ('host_epoch','document_epoch','scene_id'):
            if context.get(key)!=item[key]:raise ValueError('LEASE_TARGET_CHANGED')
        return item

    def begin(self,principal,context,target,changes_since=None,digest=None):
        with self.lock:
            item=self._holder(principal,context)
            if self._lease is not item:raise ValueError('LEASE_EXPIRED')
            if any(target.get(key)!=item[key] for key in ('host_epoch','document_epoch','scene_id')):raise ValueError('LEASE_TARGET_CHANGED')
            if target['revision']!=item['revision']:
                # The change came from the owner: the lease is exclusive among agents.
                self._rebase(item,item['revision'],changes_since,digest)
                item['revision']=target['revision'];item['rebases']=item.get('rebases',0)+1
            if len(self._inflight)>=64:raise ValueError('LEASE_INFLIGHT_CAPACITY')
            receipt=object();self._inflight[receipt]=item;item['inflight']+=1
            return receipt

    def finish(self,receipt,target,touched=None):
        """Trusted registry finally only; HTTP timeout/release cannot call this.
        target is the scene observed after the call (failed calls included: the main thread was
        busy, so any change is the agent's own); None means cleanup uncertainty and closes."""
        with self.lock:
            item=self._inflight.pop(receipt,None)
            if item is None:raise ValueError('LEASE_FINISH_UNKNOWN')
            item['inflight']-=1
            # touched: {change key: content digest after this call}; the newest write wins.
            for key,value in dict(touched or {}).items():
                if key in item['touched'] or len(item['touched'])<MAX_TOUCHED:item['touched'][key]=value
            if target is not None and all(target.get(key)==item[key] for key in ('host_epoch','document_epoch','scene_id')):
                item['revision']=target['revision']
            else:item['closed']=True
            self._refresh()

    def renew(self,principal,context,ttl_seconds):
        ttl=self._ttl(ttl_seconds)
        with self.lock:
            item=self._holder(principal,context)
            item['deadline']=self.clock()+ttl
            return self._public(item)

    def release(self,principal,context):
        with self.lock:
            item=self._holder(principal,context,allow_closed=True)
            item['closed']=True;self._refresh()
            return self.status()

    def status(self):
        with self.lock:
            self._refresh();item=self._lease
            if item is None:return {'state':'free','live_coedit':COEDIT}
            return {**self._public(item),'state':'draining' if item['closed'] else 'active','inflight':item['inflight'],
                    'live_coedit':COEDIT,'written_ids':len(item['touched'])}

    def invalidate(self):
        with self.lock:
            if self._lease:self._lease['closed']=True
            self._refresh()

    def private_after_write(self,principal,context):
        with self.lock:
            try:item=self._holder(principal,context)
            except ValueError:return None
            return self._context(item)
