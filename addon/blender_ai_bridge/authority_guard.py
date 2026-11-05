# SPDX-License-Identifier: GPL-3.0-or-later
"""Actual main-thread and HTTP admission share trusted declarations; no client hints."""
from contextlib import contextmanager
from . import principal_auth, effect_manifest, write_leases, revision_context


def fast_check(name,arguments=None):
    principal=principal_auth.require()
    declaration=effect_manifest.authorize(name,principal,arguments)
    if effect_manifest.requires_lease(declaration):
        if write_leases.MANAGER is None:raise ValueError('LEASE_REQUIRED')
        with write_leases.MANAGER.lock:
            write_leases.MANAGER._holder(principal,write_leases.context())
    return declaration

@contextmanager
def admit(name,arguments=None):
    declaration=fast_check(name,arguments)
    state={'success':False};receipt=None;target=None
    if effect_manifest.requires_lease(declaration):
        import bpy
        context=write_leases.context()
        bpy.context.view_layer.update()
        target=revision_context.observe(context.get('scene_id'))
        if bpy.context.scene.session_uid!=revision_context.TRACKER.resolve(target['scene_id']).session_uid:
            raise ValueError('LEASE_TARGET_CHANGED')
        receipt=write_leases.MANAGER.begin(principal_auth.require(),context,target)
        revision_context.TRACKER.begin_own()
    try:
        yield state
    finally:
        if receipt is not None:
            after=None;post_revision={}
            original_error=__import__('sys').exc_info()[0]
            try:
                try:
                    import bpy
                    try:
                        bpy.context.view_layer.update()
                    finally:
                        observed=revision_context.TRACKER.finish_own(target['scene_id'],success=state['success'],receipt=post_revision)
                    if state['success'] and bpy.context.scene.session_uid==revision_context.TRACKER.resolve(target['scene_id']).session_uid:
                        after=observed
                except BaseException:
                    # Cleanup uncertainty closes the lease; never attributes an event.
                    pass
            finally:
                try:
                    write_leases.MANAGER.finish(receipt,after)
                    if after is not None and "scene_revision" in post_revision:
                        state["_standard_revision"] = post_revision["scene_revision"]
                except BaseException:
                    if original_error is None:raise
