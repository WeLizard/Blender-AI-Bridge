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
# Owner opt-in (preference live_coedit): the human keeps editing while an agent holds the
# lease. Human edits then rebase the lease revision instead of failing as STALE_OBSERVATION;
# exclusivity between agents, credentials, expiry and scene/document targets stay enforced.
COEDIT=False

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
        if item.get('rebases'):public['coedit_rebases']=item['rebases']
        return public

    def acquire(self,principal,target,expected_revision,ttl_seconds,nonce):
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
            rebases=0
            if target['revision']!=expected_revision:
                if not COEDIT:raise ValueError('STALE_OBSERVATION')
                rebases=1
            item={**target,'principal':dict(principal),'principal_id':principal['principal_id'],
                  'lease_id':uuid.uuid4().hex,'token':secrets.token_urlsafe(32),'deadline':self.clock()+ttl,
                  'inflight':0,'closed':False,'rebases':rebases}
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

    def begin(self,principal,context,target):
        with self.lock:
            item=self._holder(principal,context)
            if self._lease is not item:raise ValueError('LEASE_EXPIRED')
            if any(target.get(key)!=item[key] for key in ('host_epoch','document_epoch','scene_id')):raise ValueError('LEASE_TARGET_CHANGED')
            if target['revision']!=item['revision'] or context.get('expected_revision')!=item['revision']:
                if not COEDIT:raise ValueError('STALE_OBSERVATION')
                # Co-editing: the change came from the owner (the lease is exclusive among agents).
                item['revision']=target['revision'];item['rebases']=item.get('rebases',0)+1
            if len(self._inflight)>=64:raise ValueError('LEASE_INFLIGHT_CAPACITY')
            receipt=object();self._inflight[receipt]=item;item['inflight']+=1
            return receipt

    def finish(self,receipt,target):
        """Trusted registry finally only; HTTP timeout/release cannot call this."""
        with self.lock:
            item=self._inflight.pop(receipt,None)
            if item is None:raise ValueError('LEASE_FINISH_UNKNOWN')
            item['inflight']-=1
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
            return {'state':'free'} if item is None else {**self._public(item),'state':'draining' if item['closed'] else 'active','inflight':item['inflight']}

    def invalidate(self):
        with self.lock:
            if self._lease:self._lease['closed']=True
            self._refresh()

    def private_after_write(self,principal,context):
        with self.lock:
            try:item=self._holder(principal,context)
            except ValueError:return None
            return self._context(item)
