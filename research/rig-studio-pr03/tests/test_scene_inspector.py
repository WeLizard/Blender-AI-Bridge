"""Pure Python read-only scene inspector tests; no Blender process required."""
import math
import types
import unittest

from rig_studio import scene_inspector as inspector
from rig_studio.core import StudioError


class Item(types.SimpleNamespace):
    pass


class Collection(list):
    def get(self, key):
        return next((obj for obj in self if obj.name == key), None)


I4 = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


def fixture():
    rig = Item(name='Neyri Rig', type='ARMATURE', data=Item(name='Neyri Bones', bones=[
        Item(name='root', parent=None), Item(name='head', parent=Item(name='root'))]),
        parent=None, modifiers=[], hide_viewport=False, hide_render=False, library=None)
    mesh_data = Item(name='Neyri Body', vertices=range(8), edges=range(12),
                     polygons=range(6), loops=range(24),
                     shape_keys=Item(key_blocks=[Item(name='Basis', value=0.0),
                                                 Item(name='Blink', value=.5)]),
                     uv_layers=[Item(name='UVMap', active=True)])
    mesh = Item(name='Neyri Body', type='MESH', data=mesh_data, parent=rig,
                modifiers=[Item(name='Armature', type='ARMATURE', show_viewport=True, show_render=True)],
                hide_viewport=False, hide_render=False, library=None,
                bound_box=[(x, y, z) for x in (-1, 1) for y in (-2, 2) for z in (-3, 3)],
                matrix_world=[[2, 0, 0, 10], [0, 1, 0, 0], [0, 0, 1, 5], [0, 0, 0, 1]],
                location=(10, 0, 5), scale=(2, 1, 1), animation_data=None,
                material_slots=[Item(material=Item(name='Skin'))],
                vertex_groups=[Item(name='head')], constraints=[], children=[])
    rig.location=(0,0,0); rig.scale=(1,1,1);rig.matrix_world=I4;rig.animation_data=None
    rig.children=[mesh];rig.constraints=[];rig.vertex_groups=[];rig.material_slots=[]
    scene = Item(name='Neyri Scene', objects=Collection([mesh, rig]), frame_current=1,
                 camera=None, unit_settings=Item(system='METRIC', scale_length=1.0))
    return Item(scene=scene), rig, mesh


class SceneInspectorTests(unittest.TestCase):
    def test_list_and_pagination(self):
        context, _, _ = fixture()
        result = inspector.inspect(context, {'command':'scene.inspect', 'limit':1})
        self.assertEqual(result['objects']['total'], 2)
        self.assertEqual(result['objects']['items'][0]['type'], 'ARMATURE')
        page2 = inspector.inspect(context, {'command':'scene.inspect','offset':1,'limit':1,
                                             'expected_inventory_hash':result['inventory_hash']})
        self.assertEqual(page2['objects']['items'][0]['type'], 'MESH')
        context.scene.objects[0].name = 'Renamed'
        with self.assertRaises(StudioError) as ctx:
            inspector.inspect(context, {'command':'scene.inspect','offset':1,'limit':1,
                                         'expected_inventory_hash':result['inventory_hash']})
        self.assertEqual(ctx.exception.code, 'stale_inventory')

    def test_rigged_object_is_read_without_character_registration(self):
        context, rig, mesh = fixture()
        result = inspector.object_inspect(context, {'command':'scene.object.inspect',
                                                     'object_name':'Neyri Body'})
        self.assertEqual(result['mesh']['vertices'], 8)
        self.assertEqual(result['details']['shape_keys']['items'][1]['name'], 'Blink')
        self.assertEqual(result['details']['modifiers']['items'][0]['type'], 'ARMATURE')
        self.assertEqual(result['bounds_world_static']['min'], [8, -2, 2])
        self.assertEqual(result['bounds_world_static']['max'], [12, 2, 8])
        self.assertEqual(result['object']['parent'], 'Neyri Rig')
        self.assertIs(mesh.parent, rig)
        self.assertEqual(mesh_data_len(mesh), (8, 12, 6, 24))

    def test_bones_and_null_bounds(self):
        context, _, _ = fixture()
        result = inspector.object_inspect(context, {'command':'scene.object.inspect',
                                                     'object_name':'Neyri Rig','limit':1})
        self.assertIsNone(result['bounds_world_static'])
        self.assertEqual(result['details']['bones']['total'], 2)
        self.assertTrue(result['details']['bones']['has_more'])
        self.assertEqual(result['details']['bones']['items'][0]['name'], 'root')

    def test_bad_schemas_are_rejected(self):
        context, _, _ = fixture()
        examples = [{'command':'scene.inspect','offset':1},
                    {'command':'scene.inspect','limit':True},
                    {'command':'scene.inspect','offset':-1},
                    {'command':'scene.inspect','limit':81},
                    {'command':'scene.inspect','arbitrary_python':'print(1)'}]
        for command in examples:
            with self.subTest(command=command), self.assertRaises(StudioError):
                inspector.inspect(context, command)
        with self.assertRaises(StudioError):
            inspector.object_inspect(context, {'command':'scene.object.inspect',
                                                'object_name':'Bad'})

    def test_nonfinite_geometry_does_not_leak_nan(self):
        context, _, mesh = fixture()
        mesh.bound_box[0] = (float('nan'), 1, 1)
        result = inspector.object_inspect(context, {'command':'scene.object.inspect',
                                                     'object_name':'Neyri Body'})
        self.assertIsNone(result['bounds_world_static'])
        mesh.bound_box[0] = (-1, -2, -3)
        mesh.matrix_world[0][0] = float('inf')
        result = inspector.object_inspect(context, {'command':'scene.object.inspect',
                                                     'object_name':'Neyri Body'})
        self.assertIsNone(result['bounds_world_static'])


def mesh_data_len(obj):
    return len(obj.data.vertices), len(obj.data.edges), len(obj.data.polygons), len(obj.data.loops)


if __name__ == '__main__':
    unittest.main()
