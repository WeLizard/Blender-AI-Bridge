"""CPU-only revision parity gates; run in factory background Blender."""
import hashlib
import math
from pathlib import Path
import struct
import sys
import unittest
from types import SimpleNamespace

try:
    import bpy
except ImportError:
    bpy = None
if bpy:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
    from blender_ai_bridge.tools import render


def scalar_mesh(digest, numbers, mesh, max_verts=200_000, max_loops=200_000):
    """Reference scalar traversal keeps canonical order and sampling."""
    vertices = mesh.vertices
    digest.update(struct.pack("<4i", len(vertices), len(mesh.edges), len(mesh.loops), len(mesh.polygons)))
    step = max(1, math.ceil(len(vertices) / max_verts)) if len(vertices) else 1
    for index in range(0, len(vertices), step):
        vertex = vertices[index]
        numbers(vertex.co)
        for membership in vertex.groups:
            digest.update(struct.pack("<i", int(membership.group)))
            numbers((membership.weight,))
    uv_layer = mesh.uv_layers.active
    count = min(len(mesh.loops), len(uv_layer.data)) if uv_layer is not None else 0
    if uv_layer is not None and count:
        render._hash_string(digest, uv_layer.name)
        step = max(1, math.ceil(count / max_loops))
        for index in range(0, count, step):
            numbers(uv_layer.data[index].uv)
    shape_keys, _limited = render._shape_keys_fingerprint(mesh, max_verts)
    render._hash_string(digest, shape_keys)


@unittest.skipUnless(bpy, "requires isolated background Blender")
class RevisionBulk(unittest.TestCase):
    def setUp(self):
        self.objects = []
        self.meshes = []

    def tearDown(self):
        for obj in self.objects:
            bpy.data.objects.remove(obj, do_unlink=True)
        for mesh in self.meshes:
            bpy.data.meshes.remove(mesh)

    def mesh(self, points, faces=()):
        mesh = bpy.data.meshes.new("RevisionBulkTest")
        self.meshes.append(mesh)
        mesh.from_pydata(points, [], faces)
        obj = bpy.data.objects.new("RevisionBulkTest", mesh)
        self.objects.append(obj)
        bpy.context.scene.collection.objects.link(obj)
        bpy.context.view_layer.update()
        return obj

    def parity(self):
        new = render._hash_mesh
        try:
            candidate = render._scene_revision()
            render._hash_mesh = scalar_mesh
            self.assertEqual(candidate, render._scene_revision())
        finally:
            render._hash_mesh = new
        return candidate

    def test_shared_mesh_uv_weights_keys_and_sampling_parity(self):
        obj = self.mesh([(i/10, i%3, -i/7) for i in range(30)], [(i,i+1,i+2) for i in range(0,27,3)])
        other = bpy.data.objects.new("RevisionBulkShared", obj.data)
        self.objects.append(other); bpy.context.scene.collection.objects.link(other)
        group = obj.vertex_groups.new(name="Weight"); group.add(list(range(30)),0.3,'REPLACE')
        uv = obj.data.uv_layers.new(name="UV")
        for i,v in enumerate(uv.data): v.uv=(i/13, i/17)
        obj.shape_key_add(name="Basis"); obj.shape_key_add(name="Smile")
        obj.data.shape_keys.key_blocks[1].data[2].co.z += 0.5
        first = self.parity()
        uv.data[1].uv.x += 0.1
        self.assertNotEqual(first, self.parity())
        # Force sampling without allocating enormous scene data.
        def sampled(d,n,m): return new(d,n,m,max_verts=7,max_loops=9)
        def reference(d,n,m): return scalar_mesh(d,n,m,max_verts=7,max_loops=9)
        new = render._hash_mesh
        try:
            render._hash_mesh = sampled; a=render._scene_revision()
            render._hash_mesh = reference; self.assertEqual(a,render._scene_revision())
        finally: render._hash_mesh=new

    def test_empty_mesh_matches_scalar_outcome(self):
        self.mesh([])
        original=render._hash_mesh
        outcomes=[]
        try:
            for function in (original,scalar_mesh):
                render._hash_mesh=function
                try: outcomes.append(("digest",render._scene_revision()))
                except Exception as exc: outcomes.append(("error",type(exc),str(exc)))
            self.assertEqual(outcomes[0],outcomes[1])
        finally: render._hash_mesh=original

    def test_large_float32_and_rounding_boundaries(self):
        obj=self.mesh([(3.4028234663852886e38,-3.4028234663852886e38,0), (0.000005,-0.000005,0.000015),(-0.0,0.0,1)])
        obj.shape_key_add(name="Basis"); obj.shape_key_add(name="Extreme")
        self.parity()

    def test_nan_and_infinity_error_policy_matches_scalar(self):
        obj=self.mesh([(0,0,0)])
        for value in (float('nan'),float('inf'),-float('inf')):
            obj.data.vertices[0].co.x=value
            original=render._hash_mesh
            outcomes=[]
            try:
                for function in (original,scalar_mesh):
                    render._hash_mesh=function
                    try: outcomes.append(("digest",render._scene_revision()))
                    except (ValueError,OverflowError) as exc: outcomes.append(("error",type(exc)))
                # Blender may sanitize nonfinite RNA assignments; match its
                # scalar outcome rather than introducing a new NaN policy.
                self.assertEqual(outcomes[0],outcomes[1])
            finally: render._hash_mesh=original

    def test_many_keys_use_scalar_sampling_without_bulk_reads(self):
        mesh=SimpleNamespace(shape_keys=SimpleNamespace(key_blocks=[
            SimpleNamespace(data=range(130000)), SimpleNamespace(data=range(130000))]))
        original=render._shape_keys_fingerprint
        calls=[]
        try:
            def scalar(mesh_arg, budget):
                calls.append((mesh_arg,budget))
                return ("scalar", True)
            render._shape_keys_fingerprint=scalar
            self.assertEqual(render._revision_shape_keys(mesh,200000),("scalar",True))
            self.assertEqual(calls,[(mesh,200000)])
        finally: render._shape_keys_fingerprint=original

    def test_bulk_memory_limit_avoids_collection_read(self):
        class Oversized:
            def __len__(self): return 250001
            def foreach_get(self,*args): raise AssertionError("oversized RNA read")
        self.assertIsNone(render._bulk_coordinates(Oversized(),"co",3,250000))
        class OversizedUV(Oversized):
            def __len__(self): return 500001
        self.assertIsNone(render._bulk_coordinates(OversizedUV(),"uv",2,500000))


if __name__ == "__main__":
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(RevisionBulk)
    result=unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful(): raise RuntimeError("revision bulk parity failed")
