# SPDX-License-Identifier: GPL-3.0-or-later
"""Main-thread document/scene epochs and bounded revision evidence; no saved ID properties."""
from collections import OrderedDict, deque
from hashlib import blake2b
from itertools import islice
import json
import uuid

TRACKER=None
MAX_SCENES=256
MAX_CHANGE_LOG=1024
MAX_REVISION_MARKS=256
MAX_UPDATES_PER_EVENT=4096

# Owner activity that never conflicts with an agent write: selection (Blender tags it as a
# shading-only update of the object and its mesh), view, mode, frame, annotations, UI.
BENIGN_ID_TYPES=frozenset(('Scene','Screen','WindowManager','WorkSpace','Annotation','Brush','Palette',
                           'PaintCurve','Text','Library'))
SELECTION_ID_TYPES=frozenset(('Object','Mesh','Curve','Curves','Lattice','PointCloud','Armature','MetaBall'))

def change_key(id_type,name):
    return f'{id_type}:{name}'[:160]

def substantive(id_type,geometry,transform,shading):
    """True when a depsgraph update is a content edit that may collide with an agent write."""
    if id_type in BENIGN_ID_TYPES:return False
    if id_type in SELECTION_ID_TYPES and not geometry and not transform:return False
    return True

class RevisionTracker:
    def __init__(self,host_epoch,scenes,fingerprint,fingerprint_with_receipt=None):
        self.host_epoch=host_epoch;self.scenes=scenes;self.fingerprint=fingerprint
        self.fingerprint_with_receipt=fingerprint_with_receipt
        self.document_epoch=uuid.uuid4().hex;self._rows={};self._own=0
        # Owner change log: (sequence, key or None for an event of unknown scope). Revisions
        # remember the sequence they were observed at, so a lease can ask exactly which
        # owner edits happened after the revision it holds.
        self._seq=0;self._log=deque(maxlen=MAX_CHANGE_LOG);self._marks=OrderedDict()
        self._own_keys=set();self._mode=None;self._edited=frozenset()

    def invalidate(self):
        self.document_epoch=uuid.uuid4().hex;self._rows.clear()
        self._log.clear();self._marks.clear();self._own_keys.clear()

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
        self._marks[revision]=self._seq;self._marks.move_to_end(revision)
        while len(self._marks)>MAX_REVISION_MARKS:self._marks.popitem(last=False)
        return {'host_epoch':self.host_epoch,'document_epoch':self.document_epoch,'scene_id':row['scene_id'],'revision':revision}

    def peek(self,scene_id=None):
        """Last computed revision without fingerprinting (which costs ~1 s on heavy scenes).
        Returns (revision or None, changed_since): changed_since means a depsgraph event or
        epoch change happened after that revision, so it is only a hint, never write evidence."""
        scene=self.resolve(scene_id)
        row=next((row for row in self._rows.values() if row['uid']==scene.session_uid),None)
        if row is None or 'revision' not in row:return None,True
        return row['revision'],bool(row['dirty'])

    def notify(self,updates=None,mode=None,edited=frozenset()):
        """Mark scenes changed and attribute the event. updates: iterable of
        (id_type, name, geometry, transform, shading) or None when the scope is unknown (undo).
        mode/edited: context mode and change keys of objects (and their data) in that mode.
        Entering or leaving Edit Mode tags the edited objects as geometry+transform changes
        without changing them, so in the event that switches the mode those tags are benign.
        Events inside an agent write belong to the agent; everything else is the owner's."""
        for row in self._rows.values():row['dirty']=True
        switched=frozenset()
        if mode is not None:
            if self._mode is not None and mode!=self._mode:switched=frozenset(edited)|self._edited
            self._mode=mode;self._edited=frozenset(edited)
        if updates is None:
            if not self._own:self._record(None)
            return
        for id_type,name,geometry,transform,shading in islice(iter(updates),MAX_UPDATES_PER_EVENT):
            if not substantive(id_type,geometry,transform,shading):continue
            key=change_key(id_type,name)
            if key in switched:continue
            if self._own:
                if len(self._own_keys)<MAX_CHANGE_LOG:self._own_keys.add(key)
            else:self._record(key)

    def _record(self,key):
        self._seq+=1;self._log.append((self._seq,key))

    def changes_since(self,revision):
        """(owner keys changed after revision, unknown). unknown: the revision was never observed
        here, the bounded log lost entries, or an event of unknown scope (undo) happened."""
        mark=self._marks.get(revision)
        if mark is None:return frozenset(),True
        if self._seq>mark and (not self._log or self._log[0][0]>mark+1):return frozenset(),True
        keys=set();unknown=False
        for seq,key in self._log:
            if seq<=mark:continue
            if key is None:unknown=True
            else:keys.add(key)
        return frozenset(keys),unknown

    def take_own_keys(self):
        keys=frozenset(self._own_keys);self._own_keys.clear();return keys

    def begin_own(self):
        if not self._own:self._own_keys.clear()
        self._own+=1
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

def _updates(depsgraph):
    # Embedded data (material node trees, the master collection) share generic names; their
    # owner (Material, Scene) is reported in the same event and carries the identity.
    try:
        return [(type(update.id).__name__,update.id.name,bool(update.is_updated_geometry),
                 bool(update.is_updated_transform),bool(update.is_updated_shading))
                for update in islice(iter(depsgraph.updates),MAX_UPDATES_PER_EVENT)
                if not getattr(update.id,'is_embedded_data',False)]
    except Exception:
        return None


MAX_DIGEST_NODES=128
MAX_DIGESTS_PER_CALL=256

def _digest_values(digest,values):
    digest.update(json.dumps(values,default=str,separators=(',',':')).encode())

def _mesh_digest(digest,mesh):
    import numpy as np
    if mesh.is_editmode:
        import bmesh
        bm=bmesh.from_edit_mesh(mesh)
        coords=np.array([vertex.co[:] for vertex in bm.verts],dtype=np.float64).ravel()
        materials=np.array([face.material_index for face in bm.faces],dtype=np.int32)
        counts=(len(bm.verts),len(bm.edges),len(bm.faces))
    else:
        coords=np.empty(len(mesh.vertices)*3,dtype=np.float32);mesh.vertices.foreach_get('co',coords)
        materials=np.empty(len(mesh.polygons),dtype=np.int32);mesh.polygons.foreach_get('material_index',materials)
        counts=(len(mesh.vertices),len(mesh.edges),len(mesh.polygons))
    _digest_values(digest,[counts,[getattr(slot,'name',None) for slot in mesh.materials]])
    digest.update(np.round(coords.astype(np.float64)*100000).astype(np.int64).tobytes())
    digest.update(materials.astype(np.int32).tobytes())

def _socket_value(socket):
    value=getattr(socket,'default_value',None)
    if value is None or isinstance(value,(int,float,bool,str)):return value
    try:return [round(float(item),5) for item in value]
    except TypeError:return getattr(value,'name',type(value).__name__)

def _material_digest(digest,material):
    _digest_values(digest,[[round(float(item),5) for item in material.diffuse_color],getattr(material,'blend_method',None)])
    tree=material.node_tree
    if tree is None:return
    for node in islice(iter(tree.nodes),MAX_DIGEST_NODES):
        _digest_values(digest,[node.name,node.bl_idname,getattr(getattr(node,'image',None),'name',None),
                               [_socket_value(socket) for socket in islice(iter(node.inputs),64)]])
    _digest_values(digest,sorted((link.from_node.name,link.from_socket.identifier,link.to_node.name,link.to_socket.identifier)
                                 for link in islice(iter(tree.links),4*MAX_DIGEST_NODES)))

def own_digests(keys):
    """Digests of what one agent call changed; keys beyond the budget keep None (always conflict)."""
    return {key:(id_digest(key) if index<MAX_DIGESTS_PER_CALL else None) for index,key in enumerate(sorted(keys))}

def id_digest(key):
    """Content digest of one datablock named by change_key, for conflict confirmation. Selection,
    Edit Mode enter/exit and the view never enter it. None: missing, or a type without evidence."""
    import bpy
    id_type,_,name=key.partition(':')
    try:
        if id_type=='Object':
            obj=bpy.data.objects.get(name)
            if obj is None:return None
            digest=blake2b(digest_size=16)
            _digest_values(digest,[[round(float(value),5) for row in obj.matrix_world for value in row],
                                   getattr(obj.data,'name',None),getattr(obj.parent,'name',None),
                                   [(slot.link,getattr(slot.material,'name',None)) for slot in obj.material_slots],
                                   [(modifier.name,modifier.type,modifier.show_viewport,modifier.show_render) for modifier in obj.modifiers],
                                   obj.hide_viewport,obj.hide_render])
            if obj.type=='MESH' and obj.data is not None:_mesh_digest(digest,obj.data)
            return digest.hexdigest()
        if id_type=='Mesh':
            mesh=bpy.data.meshes.get(name)
            if mesh is None:return None
            digest=blake2b(digest_size=16);_mesh_digest(digest,mesh);return digest.hexdigest()
        if id_type=='Material':
            material=bpy.data.materials.get(name)
            if material is None:return None
            digest=blake2b(digest_size=16);_material_digest(digest,material);return digest.hexdigest()
        if id_type=='Image':
            image=bpy.data.images.get(name)
            if image is None:return None
            evidence=[tuple(image.size),image.source,image.filepath_raw,bool(image.is_dirty)]
            if image.is_dirty or image.source=='GENERATED' or image.packed_file is not None:
                pixels=image.pixels;count=len(pixels);step=max(1,count//4096)
                evidence.append([round(float(value),4) for value in pixels[0:min(count,4096*step):step]] if count else [])
            digest=blake2b(digest_size=16);_digest_values(digest,evidence);return digest.hexdigest()
    except Exception:
        return None
    return None

def _mode_state():
    try:
        import bpy
        edited=set()
        for obj in islice(iter(bpy.context.objects_in_mode or ()),256):
            edited.add(change_key('Object',obj.name))
            if obj.data is not None:edited.add(change_key(type(obj.data).__name__,obj.data.name))
        return bpy.context.mode,frozenset(edited)
    except Exception:
        return None,frozenset()

def notify(*args):
    """depsgraph_update_post(scene, depsgraph); called without a depsgraph the scope is unknown."""
    if TRACKER is None:return
    depsgraph=args[1] if len(args)>1 else None
    if depsgraph is None:
        TRACKER.notify(None)
        return
    mode,edited=_mode_state()
    TRACKER.notify(_updates(depsgraph),mode,edited)
