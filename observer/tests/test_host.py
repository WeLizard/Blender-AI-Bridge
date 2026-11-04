"""Blender backend/lifecycle tests against an explicit bpy test double, NOT native Blender."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from baib import host
from baib.core import BridgeError


class ID(types.SimpleNamespace):
    @property
    def name_full(self): return self.name


def fake_bpy(background=False):
    key = ID(name='Basis', value=0.0, mute=False, relative_key=None)
    keys = ID(name='Keys', key_blocks=[key], animation_data=types.SimpleNamespace(action=ID(name='BlinkAction'), drivers=[1], nla_tracks=[]))
    mesh = ID(name='MeshData', shape_keys=keys, vertices=[1, 2, 3], edges=[1,2,3], polygons=[1], loops=[1,2,3], uv_layers=[ID(name='UVMap')])
    rig = ID(name='Rig', type='ARMATURE', data=ID(name='RigData', shape_keys=None, bones=[]))
    obj = ID(name='Body', type='MESH', data=mesh)
    for item in (obj, rig):
        item.parent=None; item.parent_type='OBJECT'; item.parent_bone=''; item.library=None
        item.matrix_world=[[1,0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]
        item.mode='OBJECT'; item.hide_render=False; item.hide_viewport=False
        item.animation_data=None; item.modifiers=[]; item.constraints=[]
        item.material_slots=[]; item.vertex_groups=[]
    obj.modifiers=[ID(name='Deform',type='ARMATURE',object=rig,show_viewport=True,show_render=True)]
    scene=ID(name='Test Scene', objects=[obj,rig], frame_current=1, frame_subframe=0.0,
             unit_settings=types.SimpleNamespace(system='METRIC',scale_length=1.0), camera=None)
    enabled=[types.SimpleNamespace(module='unknown_enabled_addon')]
    registered=[]
    def register(callback, **kwargs): registered.append(callback)
    timers=types.SimpleNamespace(register=register, is_registered=lambda fn:fn in registered,
                                 unregister=lambda fn:registered.remove(fn))
    handlers=types.SimpleNamespace(load_post=[],undo_post=[],redo_post=[],persistent=lambda fn:fn)
    bpy=types.SimpleNamespace(context=types.SimpleNamespace(scene=scene,preferences=types.SimpleNamespace(addons=enabled)),
                              app=types.SimpleNamespace(version_string='MOCK bpy - NOT Blender', background=background,
                                                        timers=timers,handlers=handlers),
                              data=types.SimpleNamespace(filepath=''))
    return bpy, obj, registered


class HostTests(unittest.TestCase):
    def tearDown(self):
        # Every lifecycle test stops while its bpy patch is still active.
        self.assertIsNone(host._runtime)

    def test_capture_is_readonly_and_reports_dependencies(self):
        bpy, obj, _ = fake_bpy()
        before=repr(vars(obj))
        with patch.dict(sys.modules, {'bpy':bpy}):
            data=host.BlenderBackend().capture()
        body=next(x for x in data['objects'] if x['name']=='Body')
        self.assertEqual(body['modifiers']['items'][0]['target_name'],'Rig')
        self.assertEqual(body['shape_key_animation']['action'],'BlinkAction')
        self.assertEqual(body['shape_key_animation']['drivers'],1)
        self.assertEqual(body['mesh']['vertices'],3)
        self.assertEqual(repr(vars(obj)),before)

    def test_detail_truncation_is_explicit(self):
        result=host._details(list(range(100)),lambda x:x)
        self.assertEqual(result['total'],100)
        self.assertTrue(result['truncated'])
        self.assertEqual(len(result['items']),64)

    def test_enabled_addon_is_not_imported_or_qualified(self):
        bpy,_,_=fake_bpy()
        with patch.dict(sys.modules, {'bpy':bpy}):
            result=host.BlenderBackend().addons()
        self.assertNotIn('unknown_enabled_addon',sys.modules)
        self.assertFalse(result['addons'][0]['loaded'])
        self.assertEqual(result['addons'][0]['qualification'],'not_tested')

    def test_native_budget_and_nonfinite(self):
        bpy,obj,_=fake_bpy()
        with patch.dict(sys.modules, {'bpy':bpy}):
            backend=host.BlenderBackend()
            obj.matrix_world[0][0]=float('nan')
            with self.assertRaises(BridgeError): backend.capture()
            bpy.context.scene.objects=[obj]*1001
            with self.assertRaises(BridgeError): backend.capture()

    def test_start_stop_and_handlers(self):
        bpy,_,timers=fake_bpy()
        with patch.dict(sys.modules, {'bpy':bpy}), tempfile.TemporaryDirectory() as directory:
            try:
                state=host.start(directory)
                first_epoch=host._runtime['service'].epoch
                self.assertEqual(host.start(directory),state)
                self.assertEqual(len(timers),1)
                self.assertEqual(len(bpy.app.handlers.load_post),1)
                bpy.app.handlers.load_post[0](None)
                self.assertNotEqual(host._runtime['service'].epoch,first_epoch)
                self.assertTrue(Path(state['connection_file']).exists())
                self.assertNotIn('token',state)
            finally:
                host.stop()
            self.assertFalse(Path(state['connection_file']).exists())
            self.assertEqual(timers,[])
            self.assertEqual(bpy.app.handlers.load_post,[])
            self.assertEqual(bpy.app.handlers.undo_post,[])
            self.assertEqual(bpy.app.handlers.redo_post,[])
            host.stop()

    def test_headless_requires_explicit_poll(self):
        bpy,_,timers=fake_bpy(background=True)
        with patch.dict(sys.modules, {'bpy':bpy}), tempfile.TemporaryDirectory() as directory:
            try:
                host.start(directory)
                self.assertEqual(timers,[])
                self.assertGreater(host.poll(),0)
            finally: host.stop()

    def test_failed_timer_registration_cleans_up(self):
        bpy,_,_=fake_bpy()
        def fail(*args,**kwargs): raise RuntimeError('timer failure')
        bpy.app.timers.register=fail
        with patch.dict(sys.modules, {'bpy':bpy}), tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(RuntimeError): host.start(directory)
            self.assertEqual(list(Path(directory).iterdir()),[])
            self.assertEqual(bpy.app.handlers.load_post,[])
