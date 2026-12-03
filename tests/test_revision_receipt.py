"""Exact standard post-write revision receipts, without changing lease identity."""
import ast
from array import array
from contextlib import nullcontext
import hashlib
from pathlib import Path
import types
import unittest
from test_s3_authority import ROOT

class Receipt(unittest.TestCase):
    def setUp(self):
        source=ast.parse((ROOT/'tools/render.py').read_text())
        names={'_scene_revision','_hash_string'}
        nodes=[n for n in source.body if isinstance(n,(ast.FunctionDef,ast.ClassDef)) and n.name in names]
        self.objects=[]
        layer=types.SimpleNamespace(objects=types.SimpleNamespace(active=None))
        layer.objects=ObjectList([])
        scene=types.SimpleNamespace(name='Renamed scene',session_uid=42,render=types.SimpleNamespace(engine='CYCLES',resolution_x=1,resolution_y=1,resolution_percentage=100,film_transparent=False),frame_current=1,frame_start=1,frame_end=250,unit_settings=types.SimpleNamespace(system='NONE',scale_length=1),view_settings=types.SimpleNamespace(look='None',exposure=0,gamma=1),display=None,camera=None,world=None,objects=self.objects)
        self.bpy=types.SimpleNamespace(context=types.SimpleNamespace(scene=scene,view_layer=layer,mode='OBJECT'))
        self.visits=[]
        self.ns={'hashlib':hashlib,'bpy':self.bpy,'PREVIEW_CAMERA':'__BridgePreviewCam','_hash_world':lambda d,n,w:d.update(b'world'),'_hash_object':lambda d,n,o:(self.visits.append(o.name),d.update(o.name.encode())), '_hash_quantized':lambda d,v:d.update(str(v).encode())}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'actual_render_revision','exec'),self.ns)
    def test_dual_identity_receipt_matches_standard_bytes_with_one_object_traversal(self):
        self.objects.extend([types.SimpleNamespace(name='B'),types.SimpleNamespace(name='A')])
        standard=self.ns['_scene_revision']();uid=self.ns['_scene_revision'](_scene_identity='42')
        self.assertNotEqual(standard,uid);self.visits.clear();receipt={}
        try:got=self.ns['_scene_revision'](_scene_identity='42',_standard_revision=receipt)
        except TypeError:got=None
        self.assertEqual(got,uid)
        self.assertEqual(receipt,{'scene_revision':standard})
        self.assertEqual(self.visits,['A','B'])

    def test_real_fingerprint_receipt_is_omitted_for_noncanonical_layer_or_changed_context(self):
        import importlib, sys
        from unittest.mock import patch
        from contextlib import contextmanager
        package=types.ModuleType('receipt_test_bridge');package.__path__=[str(ROOT)]
        tool_package=types.ModuleType(package.__name__+'.tools')
        render=types.ModuleType(tool_package.__name__+'.render')
        render._scene_revision=self.ns['_scene_revision'];tool_package.render=render
        scene=self.bpy.context.scene;canonical=self.bpy.context.view_layer
        scene.view_layers=[canonical]
        alternate=types.SimpleNamespace(objects=ObjectList([]),name='OtherLayer')
        @contextmanager
        def override(**kwargs):
            context=self.bpy.context;saved_scene=context.scene;saved_layer=context.view_layer
            context.scene=kwargs['scene'];context.view_layer=kwargs['view_layer']
            try:yield
            finally:context.scene=saved_scene;context.view_layer=saved_layer
        self.bpy.context.temp_override=override;self.bpy.data=types.SimpleNamespace(images=[])
        with patch.dict(sys.modules,{package.__name__:package,tool_package.__name__:tool_package,
                                     render.__name__:render,'bpy':self.bpy}):
            revision=importlib.import_module(package.__name__+'.revision_context')
            receipt={};first=revision._fingerprint(scene,receipt)
            self.assertEqual(receipt,{'scene_revision':self.ns['_scene_revision']()})
            self.bpy.context.view_layer=alternate;receipt={}
            self.assertEqual(revision._fingerprint(scene,receipt),first)
            self.assertEqual(receipt,{})
            self.bpy.context.view_layer=canonical
            original=render._scene_revision
            def changed(**kwargs):
                result=original(**kwargs);self.bpy.context.mode='POSE';return result
            render._scene_revision=changed;receipt={}
            revision._fingerprint(scene,receipt)
            self.assertEqual(receipt,{})

class CoordinateFastPath(unittest.TestCase):
    def test_known_float32_rows_keep_canonical_bytes_without_scalar_float_conversion(self):
        import struct
        tree=ast.parse((ROOT/'tools/render.py').read_text())
        revision=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_scene_revision')
        numbers=next(n for n in revision.body if isinstance(n,ast.FunctionDef) and n.name=='numbers')
        quantized={}
        exec(compile((ROOT/'quantized_hash.py').read_text(), 'actual_quantized', 'exec'),quantized)
        calls=[]
        def convert(value):calls.append(value);return float(value)
        class FloatType(type):
            def __instancecheck__(cls,value):return isinstance(value,float)
        class FloatConvert(metaclass=FloatType):
            def __new__(cls,value):return convert(value)
        # The external scalar conversion is instrumented; encoder/digest stay real.
        ns={'digest':hashlib.blake2b(digest_size=12),'array':array,'float':FloatConvert,
            '_hash_quantized':quantized['_hash_quantized']}
        exec(compile(ast.Module(body=[numbers],type_ignores=[]),'actual_numbers','exec'),ns)
        values=array('f',[0.,-1.25,21474.837890625])
        ns['numbers'](values)
        expected=hashlib.blake2b(digest_size=12)
        expected.update(b'quantized-integers-v2\0[0, -125000, 2147483789]\0')
        self.assertEqual(ns['digest'].hexdigest(),expected.hexdigest())
        self.assertEqual(calls,[])

    def test_shape_key_coordinates_are_one_bulk_read_with_canonical_bytes(self):
        # 0.4.97: every point of every key in one foreach_get (no sampling, no per-point Python walk).
        import math
        import numpy as np
        reads=[]
        class Data(list):
            def foreach_get(self,attribute,out):reads.append((attribute,len(out)));out[:]=(1.234567,-0.0,0.000004)
            def __iter__(self):raise AssertionError('per-point walk')
        key=types.SimpleNamespace(name='Basis',value=0.125,mute=False,relative_key=None,vertex_group='',interpolation='KEY_LINEAR',data=Data([None]))
        mesh=types.SimpleNamespace(shape_keys=types.SimpleNamespace(key_blocks=[key],use_relative=True,eval_time=0))
        tree=ast.parse((ROOT/'tools/script.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_shape_keys_fingerprint')
        quantized={}
        exec(compile((ROOT/'quantized_hash.py').read_text(),'actual_quantized','exec'),quantized)
        ns={'MAX_HASH_VERTS':200000,'hashlib':hashlib,'math':math,
            'quantized_bytes':quantized['quantized_bytes'],'read_floats':quantized['read_floats']}
        exec(compile(ast.Module(body=[node],type_ignores=[]),'actual_shape_keys','exec'),ns)
        canonical=b'quantized-f64-v3\0'+np.array([123457.,0.,0.]).tobytes()+b'\0'
        point_digest=hashlib.blake2b(canonical,digest_size=8).hexdigest()
        self.assertEqual(ns['_shape_keys_fingerprint'](mesh),((True,0.,(('Basis',0.125,False,None,'','KEY_LINEAR',1,point_digest),)),False))
        self.assertEqual(reads,[('co',3)])

class ImagePixelFingerprint(unittest.TestCase):
    """The real bounded fingerprint consumes a slow external RNA pixel backend."""
    def setUp(self):
        import importlib, sys
        from unittest.mock import patch
        package=types.ModuleType('pixel_fingerprint_test_bridge');package.__path__=[str(ROOT)]
        tools=types.ModuleType(package.__name__+'.tools')
        render=types.ModuleType(tools.__name__+'.render');render._scene_revision=lambda **kwargs:'leaf-42'
        tools.render=render
        self.scene=types.SimpleNamespace(session_uid=42,objects=[],view_layers=[object()])
        self.images=[]
        bpy=types.SimpleNamespace(context=types.SimpleNamespace(temp_override=lambda **kwargs:nullcontext()),data=types.SimpleNamespace(images=self.images))
        patcher=patch.dict(sys.modules,{package.__name__:package,tools.__name__:tools,render.__name__:render,'bpy':bpy})
        patcher.start();self.addCleanup(patcher.stop)
        self.revision=importlib.import_module(package.__name__+'.revision_context')
    def install(self,count):
        class Pixels:
            def __init__(self):
                self.values=[float(i) for i in range(count)];self.reads=[];self.fail=False
                if count:self.values[0]=-0.0
            def __len__(self):return len(self.values)
            def __getitem__(self,key):
                self.reads.append(key)
                if self.fail:raise RuntimeError('RNA pixel read failed')
                return self.values[key]
        pixels=Pixels()
        self.images[:] = [types.SimpleNamespace(
            name='image', size=(count, 1), source='GENERATED', filepath_raw='',
            is_dirty=False, packed_file=None, pixels=pixels,
        )]
        return pixels
    def test_literal_sample_indices_and_full_fingerprint_use_one_bounded_read(self):
        import json
        cases={0:[],1:[0],15:list(range(15)),16:list(range(16)),17:list(range(16)),31:list(range(16)),
               32:list(range(0,32,2)),33:list(range(0,32,2)),63:list(range(0,48,3)),64:list(range(0,64,4)),65:list(range(0,64,4))}
        for count,indices in cases.items():
            with self.subTest(count=count):
                pixels=self.install(count)
                selected=[-0.0 if i==0 else float(i) for i in indices]
                payload = json.dumps([
                    'image', (count, 1), 'GENERATED', '', False, False, selected,
                ]).encode()
                expected=hashlib.blake2b(b'leaf-42',digest_size=16);expected.update(payload)
                self.assertEqual(self.revision._fingerprint(self.scene),expected.hexdigest())
                if count:
                    self.assertIn(b'-0.0',payload)
                    step={1:1,15:1,16:1,17:1,31:1,32:2,33:2,63:3,64:4,65:4}[count]
                    self.assertEqual(pixels.reads,[slice(0,min(count,16*step),step)])
                    self.assertLessEqual(len(pixels.values[pixels.reads[0]]),16)
                else:self.assertEqual(pixels.reads,[])
    def test_sampled_pixel_change_changes_full_fingerprint(self):
        pixels=self.install(65);before=self.revision._fingerprint(self.scene)
        pixels.values[4]=123.5
        self.assertNotEqual(self.revision._fingerprint(self.scene),before)
    def test_backend_read_error_propagates_instead_of_empty_or_reused_evidence(self):
        pixels=self.install(65);before=self.revision._fingerprint(self.scene)
        pixels.fail=True
        with self.assertRaisesRegex(RuntimeError,'RNA pixel read failed'):
            self.revision._fingerprint(self.scene)
        pixels.fail=False;pixels.values[4]=123.5
        self.assertNotEqual(self.revision._fingerprint(self.scene),before)

class ObjectList(list):
    active=None

if __name__=='__main__':unittest.main()
