# SPDX-License-Identifier: GPL-3.0-or-later
"""Public lease APIs return receipts only. Secret delivery belongs to Handler adapter."""
from .. import principal_auth, revision_context, write_leases
def _observe_target(scene_id):
    import bpy
    bpy.context.view_layer.update()
    return revision_context.observe(scene_id or None)

def observe_write_context(scene_id=''):
    from .project_save import current_file_context
    return {**_observe_target(scene_id), **current_file_context()}

def acquire(scene_id,expected_revision,ttl_seconds=120):
    principal=principal_auth.require()
    nonce=write_leases.acquire_nonce()
    target=_observe_target(scene_id)
    return write_leases.MANAGER.acquire(principal,target,expected_revision,ttl_seconds,nonce,
                                        changes_since=revision_context.TRACKER.changes_since,
                                        digest=revision_context.id_digest)

def renew(ttl_seconds=120):
    return write_leases.MANAGER.renew(principal_auth.require(),write_leases.context(),ttl_seconds)

def release():return write_leases.MANAGER.release(principal_auth.require(),write_leases.context())
def status():return write_leases.MANAGER.status()

def _spec(fn,properties,required=()):
    return {'fn':fn,'description':'Mandatory S3 principal-scoped host write lease; secret handled privately by HTTP proxy.',
            'inputSchema':{'type':'object','properties':properties,'required':list(required),'additionalProperties':False},
            'annotations':{'readOnlyHint':fn in {observe_write_context,status}}}
S={'type':'string','minLength':1,'maxLength':128}
TTL={'type':'number','minimum':1,'maximum':3600}
TOOLS={
 'observe_write_context':_spec(observe_write_context,{'scene_id':S}),
 'write_lease_acquire':_spec(acquire,{'scene_id':S,'expected_revision':S,'ttl_seconds':TTL},('scene_id','expected_revision')),
 'write_lease_renew':_spec(renew,{'ttl_seconds':TTL}),
 'write_lease_release':_spec(release,{}),
 'write_lease_status':_spec(status,{}),
}
