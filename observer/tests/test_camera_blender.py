"""Native adapter tests with explicit bpy/gpu doubles; NOT host/GPU qualification."""
import contextlib
import copy
import struct
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
import zlib
from baib import camera_blender as native, camera_math as cm
from baib.camera import fingerprint
from baib.core import BridgeError
from test_camera import surface_scene


class Matrix:
    def __matmul__(self,value):return value


class Obj:
    def __init__(self,typ='MESH'):
        self.name=self.name_full='Body';self.type=typ;self.mode='OBJECT';self.visible=True
        self.matrix_world=Matrix();self.session_uid=1;self.clear_calls=0;self.make_calls=0
        self.mesh=NS(vertices=[NS(co=v) for v in surface_scene()['surfaces'][0]['vertices']],
                     loops=list(range(4)),polygons=[NS(vertices=(0,1,2,3))],
                     loop_triangles=[NS(vertices=(0,1,2),polygon_index=0),NS(vertices=(0,2,3),polygon_index=0)],
                     calc_loop_triangles=lambda:None)
    def as_pointer(self):return 1
    def visible_get(self,**_):return self.visible
    def evaluated_get(self,*_):return self
    def to_mesh(self,**_):self.make_calls+=1;return self.mesh
    def to_mesh_clear(self):self.clear_calls+=1


def environment(typ='MESH'):
    obj=Obj(typ)
    scene=NS(objects=[obj],name_full='Scene',as_pointer=lambda:2,frame_current=1,frame_subframe=0.,
             unit_settings=NS(scale_length=1.))
    layer=NS(name='Layer',as_pointer=lambda:3)
    dg=NS(object_instances=[])
    bpy=NS(context=NS(scene=scene,view_layer=layer,evaluated_depsgraph_get=lambda:dg,window=NS()),
           app=NS(background=False))
    return bpy,obj,dg


class NativeGeometryTests(unittest.TestCase):
    def test_mesh_and_curves_are_detached_and_released(self):
        for typ in native.SUPPORTED:
            bpy,obj,_=environment(typ);original=copy.deepcopy(obj.mesh.vertices)
            data=native.geometry(bpy,['Body'])
            self.assertEqual(obj.make_calls,1);self.assertEqual(obj.clear_calls,1)
            self.assertEqual(data['surfaces'][0]['type'],typ)
            self.assertEqual(len(data['surfaces'][0]['triangles']),2)
            self.assertEqual([v.co for v in obj.mesh.vertices],[v.co for v in original])
            self.assertEqual(len(fingerprint(data)),64)

    def test_cleanup_even_on_budget_or_conversion_failure(self):
        bpy,obj,_=environment()
        with patch.object(native,'MAX_VERTICES',1),self.assertRaises(BridgeError):native.geometry(bpy)
        self.assertEqual(obj.clear_calls,1)
        obj.mesh=None
        with self.assertRaises(BridgeError):native.geometry(bpy)
        self.assertEqual(obj.clear_calls,2)

    def test_edit_hidden_missing_and_unsupported_selection_rejected(self):
        bpy,obj,_=environment();obj.mode='EDIT'
        with self.assertRaises(BridgeError):native.geometry(bpy)
        obj.mode='OBJECT';obj.visible=False
        with self.assertRaises(BridgeError):native.geometry(bpy,['Body'])
        obj.visible=True;obj.type='VOLUME'
        with self.assertRaises(BridgeError):native.geometry(bpy,['Body'])
        with self.assertRaises(BridgeError):native.geometry(bpy,['Missing'])
        self.assertEqual(obj.make_calls,0)

    def test_instances_fail_before_mesh_conversion(self):
        bpy,obj,dg=environment();dg.object_instances=[NS(is_instance=True,object=obj)]
        with self.assertRaises(BridgeError) as e:native.geometry(bpy)
        self.assertEqual(e.exception.code,'CAPABILITY_UNAVAILABLE');self.assertEqual(obj.make_calls,0)

    def test_state_identity_units_and_curve_points_change_fingerprint(self):
        bpy,obj,_=environment('CURVE');before=fingerprint(native.geometry(bpy))
        obj.mesh.vertices[0].co=(-2.,0.,-1.)
        self.assertNotEqual(before,fingerprint(native.geometry(bpy)))
        before=fingerprint(native.geometry(bpy));bpy.context.scene.unit_settings.scale_length=.01
        self.assertNotEqual(before,fingerprint(native.geometry(bpy)))

    def test_background_capture_explicitly_unavailable(self):
        bpy,obj,_=environment();bpy.app.background=True
        with self.assertRaises(BridgeError) as e:native.ready(bpy)
        self.assertEqual(e.exception.code,'CAPABILITY_UNAVAILABLE')
        # Geometry collection remains available for non-GPU host smoke.
        self.assertTrue(native.geometry(bpy)['surfaces'])


class GPUState:
    def __init__(self):self.blend='ALPHA';self.depth='NONE';self.mask=False;self.viewport=(4,5,6,7)
    def blend_get(self):return self.blend
    def depth_test_get(self):return self.depth
    def depth_mask_get(self):return self.mask
    def viewport_get(self):return self.viewport
    def blend_set(self,v):self.blend=v
    def depth_test_set(self,v):self.depth=v
    def depth_mask_set(self,v):self.mask=v
    def viewport_set(self,*v):self.viewport=v


class GPUBackendTests(unittest.TestCase):
    def fixture(self,fail=False):
        state=GPUState();buffers=[];stacks=[]
        class Buffer(bytearray):pass
        class Offscreen:
            def __init__(self,w,h,**kw):self.w=w;self.h=h;self.freed=False;buffers.append(self)
            def bind(self):return contextlib.nullcontext()
            def free(self):self.freed=True
        @contextlib.contextmanager
        def stack():
            stacks.append(1)
            try:yield
            finally:stacks.pop()
        class Batch:
            def draw(self,shader):
                if fail:raise RuntimeError('synthetic GPU failure')
        state.active_framebuffer_get=lambda:NS(clear=lambda **_:None,
                read_color=lambda x,y,w,h,*_:Buffer(b'\x00\x00\xff\xff'*(w*h//2)+b'\xff\x00\x00\xff'*(w*h//2)))
        gpu=NS(state=state,types=NS(GPUOffScreen=Offscreen),shader=NS(from_builtin=lambda _:NS(bind=lambda:None)),
               matrix=NS(push_pop=stack,push_pop_projection=stack,load_matrix=lambda _:None,load_projection_matrix=lambda _:None))
        return {'gpu':gpu,'gpu_extras.batch':NS(batch_for_shader=lambda *a,**k:Batch()),'mathutils':NS(Matrix=lambda x:x)},state,buffers,stacks

    def test_renderer_restores_gpu_state_and_flips_rows_without_image_ids(self):
        modules,state,buffers,stacks=self.fixture();before=vars(state).copy()
        bpy,_,_=environment();g=surface_scene();camera=cm.frame(g['surfaces'][0]['vertices'],width=64,height=64)
        with patch.dict(sys.modules,modules):png=native.render(bpy,g,camera)
        self.assertTrue(buffers[0].freed);self.assertEqual(stacks,[])
        self.assertEqual(vars(state),before)
        offset=8;compressed=b''
        while offset<len(png):
            size=struct.unpack('>I',png[offset:offset+4])[0]
            if png[offset+4:offset+8]==b'IDAT':compressed+=png[offset+8:offset+8+size]
            offset+=12+size
        raw=zlib.decompress(compressed)
        self.assertEqual(raw[:5],b'\0\xff\x00\x00\xff');self.assertEqual(raw[-4:],b'\x00\x00\xff\xff')
        self.assertFalse(hasattr(bpy,'data'))

    def test_renderer_frees_offscreen_and_restores_state_on_failure(self):
        modules,state,buffers,stacks=self.fixture(fail=True);before=vars(state).copy()
        bpy,_,_=environment();g=surface_scene();camera=cm.frame(g['surfaces'][0]['vertices'],width=64,height=64)
        with patch.dict(sys.modules,modules),self.assertRaises(RuntimeError):native.render(bpy,g,camera)
        self.assertTrue(buffers[0].freed);self.assertEqual(stacks,[]);self.assertEqual(vars(state),before)
