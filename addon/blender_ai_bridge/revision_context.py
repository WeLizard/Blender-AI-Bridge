# SPDX-License-Identifier: GPL-3.0-or-later
"""Main-thread document/scene epochs and bounded revision evidence; no saved ID properties."""
from hashlib import blake2b
from itertools import islice
import json
import uuid

TRACKER=None
MAX_SCENES=256

class RevisionTracker:
    def __init__(self,host_epoch,scenes,fingerprint,fingerprint_with_receipt=None):
        self.host_epoch=host_epoch;self.scenes=scenes;self.fingerprint=fingerprint
        self.fingerprint_with_receipt=fingerprint_with_receipt
        self.document_epoch=uuid.uuid4().hex;self._rows={};self._own=0

    def invalidate(self):
        self.document_epoch=uuid.uuid4().hex;self._rows.clear()

    def _inventory(self):
        scenes=list(islice(iter(self.scenes()),MAX_SCENES+1))
        if len(scenes)>MAX_SCENES:raise ValueError('REVISION_SCENE_LIMIT')
        present={scene.session_uid for scene in scenes}
        self._rows={key:row for key,row in self._rows.items() if row['uid'] in present}
        return scenes

    def resolve(self,scene_id=None):
        scenes=self._inventory()
        if scene_id:
            row=self._rows.get(scene_id)
            if row is None:raise ValueError('SCENE_NOT_FOUND')
            scene=next((scene for scene in scenes if scene.session_uid==row['uid']),None)
            if scene is None:raise ValueError('SCENE_NOT_FOUND')
            return scene
        if not scenes:raise ValueError('SCENE_NOT_FOUND')
        return scenes[0]

    def observe(self,scene_id=None,force_own_change=False,receipt=None):
        scene=self.resolve(scene_id)
        row=next((row for row in self._rows.values() if row['uid']==scene.session_uid),None)
        if row is None:
            scene_id=uuid.uuid4().hex
            row={'scene_id':scene_id,'uid':scene.session_uid,'epoch':0,'fingerprint':None,'dirty':False}
            self._rows[scene_id]=row
        fingerprint=(self.fingerprint_with_receipt(scene,receipt)
                     if receipt is not None and self.fingerprint_with_receipt is not None
                     else self.fingerprint(scene))
        if force_own_change or row['dirty'] or (row['fingerprint'] is not None and fingerprint!=row['fingerprint']):row['epoch']+=1
        row['fingerprint']=fingerprint;row['dirty']=False
        revision=blake2b(json.dumps([self.document_epoch,row['scene_id'],row['epoch'],fingerprint],separators=(',',':')).encode(),digest_size=16).hexdigest()
        row['revision']=revision
        return {'host_epoch':self.host_epoch,'document_epoch':self.document_epoch,'scene_id':row['scene_id'],'revision':revision}

    def peek(self,scene_id=None):
        """Last computed revision without fingerprinting (which costs ~1 s on heavy scenes).
        Returns (revision or None, changed_since): changed_since means a depsgraph event or
        epoch change happened after that revision, so it is only a hint, never write evidence."""
        scene=self.resolve(scene_id)
        row=next((row for row in self._rows.values() if row['uid']==scene.session_uid),None)
        if row is None or 'revision' not in row:return None,True
        return row['revision'],bool(row['dirty'])

    def notify(self):
        # Depsgraph events have no trustworthy author. Even equal bounded
        # fingerprints or events after our finally remain conflicts.
        for row in self._rows.values():row['dirty']=True

    def begin_own(self):self._own+=1
    def finish_own(self,scene_id,success=True,receipt=None):
        try:return self.observe(scene_id,force_own_change=success,receipt=receipt)
        finally:self._own=max(0,self._own-1)


def _bounded(value,depth=0):
    if isinstance(value,str):return value[:256]
    if value is None or isinstance(value,(int,float,bool)):return value
    if depth>=2:return type(value).__name__
    try:return [_bounded(item,depth+1) for item in islice(iter(value),16)]
    except TypeError:return type(value).__name__

def _fingerprint(scene,receipt=None):
    import bpy
    from .tools import render
    if len(scene.objects)>10000:raise ValueError('REVISION_OBJECT_LIMIT')
    # Reuse only when the canonical lease context is exactly the caller context.
    # A different layer/scene retains the legacy logging traversal.
    def context_key():
        layer=bpy.context.view_layer
        return (bpy.context.scene.session_uid,layer,bpy.context.mode,
                getattr(layer.objects.active,'name',None),
                tuple(sorted(obj.name for obj in layer.objects if obj.select_get())))
    before=context_key() if receipt is not None else None
    eligible=(receipt is not None and bpy.context.scene.session_uid==scene.session_uid
              and bpy.context.view_layer==scene.view_layers[0])
    standard={} if eligible else None
    with bpy.context.temp_override(scene=scene,view_layer=scene.view_layers[0]):
        revision=(render._scene_revision(_scene_identity=str(scene.session_uid),_standard_revision=standard)
                  if eligible else render._scene_revision(_scene_identity=str(scene.session_uid)))
        digest=blake2b(revision.encode(),digest_size=16)
        # Additional bounded evidence; never stringify/evaluate scene strings as code.
        for obj in islice(iter(scene.objects),256):
            for key in islice(iter(obj.keys()),32):
                digest.update(json.dumps([key,_bounded(obj.get(key))],sort_keys=True,default=str).encode())
        for image in islice(iter(bpy.data.images),32):
            # Reading image.pixels copies the whole buffer (~60 ms per 4K map), so pixels are
            # sampled only for images edited in memory (dirty) or generated/packed ones; clean
            # file-backed images contribute path, size and flags. Depsgraph events still bump
            # the epoch independently of this fingerprint.
            evidence=[image.name,tuple(image.size),image.source,image.filepath_raw,bool(image.is_dirty),
                      image.packed_file is not None]
            if image.is_dirty or image.source=='GENERATED' or image.packed_file is not None:
                pixels=image.pixels;count=len(pixels)
                step=max(1,count//16)
                evidence.append([float(value) for value in pixels[0:min(count,16*step):step]] if count else [])
            digest.update(json.dumps(evidence).encode())
    if eligible and context_key()==before:
        receipt.update(standard)
    return digest.hexdigest()

def initialize(host_epoch):
    global TRACKER
    import bpy
    def scenes():
        current=bpy.context.scene
        yield current
        for scene in bpy.data.scenes:
            if scene!=current:yield scene
    TRACKER=RevisionTracker(host_epoch,scenes,_fingerprint,_fingerprint)
    return TRACKER

def observe(scene_id=None):
    if TRACKER is None:raise ValueError('REVISION_CONTEXT_UNAVAILABLE')
    return TRACKER.observe(scene_id)

def invalidate(*_args):
    from . import write_leases
    if TRACKER is not None:TRACKER.invalidate()
    if write_leases.MANAGER is not None:write_leases.MANAGER.invalidate()

def undo_changed(*_args):
    """Undo/redo: a new document epoch closes leases, except in owner-enabled co-editing,
    where the owner's Ctrl+Z only marks the scene changed (the next write rebases)."""
    from . import write_leases
    if write_leases.COEDIT:notify()
    else:invalidate()

def notify(*_args):
    if TRACKER is not None:TRACKER.notify()
