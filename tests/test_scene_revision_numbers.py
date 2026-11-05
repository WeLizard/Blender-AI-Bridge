"""Real numeric revision encoder handles the complete finite Blender float32 range."""
import ast
from array import array
import hashlib
from pathlib import Path
import struct
import math
import types
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "addon/blender_ai_bridge/tools/render.py"

class NumericRevisionTests(unittest.TestCase):
    def encode(self, values):
        tree = ast.parse(SOURCE.read_text(encoding="utf8"))
        revision = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_scene_revision")
        numbers = next(n for n in revision.body if isinstance(n, ast.FunctionDef) and n.name == "numbers")
        string = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_hash_string")
        digest = hashlib.blake2b(digest_size=12)
        namespace = {"digest": digest, "struct": struct, "array": array}
        helper = SOURCE.parent.parent / "quantized_hash.py"
        exec(compile(helper.read_text(), str(helper), "exec"), namespace)
        exec(compile(ast.Module(body=[string, numbers], type_ignores=[]), str(SOURCE), "exec"), namespace)
        namespace["numbers"](values)
        return digest.hexdigest()
    def script_fingerprint(self, kind, value):
        source = SOURCE.with_name("script.py")
        tree = ast.parse(source.read_text(encoding="utf8"))
        names = {"_shape_keys_fingerprint", "_mesh_fingerprint", "_pose_fingerprint", "_edit_bones_fingerprint"}
        namespace = {"hashlib": hashlib, "math": math, "struct": struct,
                     "MAX_HASH_VERTS": 200000, "MAX_HASH_LOOPS": 200000, "HASH_DIGITS": 100000}
        helper = SOURCE.parent.parent / "quantized_hash.py"
        if helper.is_file():
            exec(compile(helper.read_text(), str(helper), "exec"), namespace)
        nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), namespace)
        N = types.SimpleNamespace
        if kind in {"mesh", "uv"}:
            mesh = N(vertices=[N(co=[0, 0, value if kind == "mesh" else 0])], edges=[], polygons=[],
                     loops=[1], shape_keys=None, uv_layers=N(active=None))
            if kind == "uv": mesh.uv_layers.active = N(name="UV", data=[N(uv=[value, 0])])
            return namespace["_mesh_fingerprint"](mesh)
        if kind == "pose":
            bone = N(matrix=[[1, 0, 0, value]], location=[0, 0, 0], rotation_euler=[0]*3,
                     rotation_quaternion=[1, 0, 0, 0], scale=[1]*3, rotation_mode="QUATERNION", constraints=[])
            return namespace["_pose_fingerprint"](N(pose=N(bones=[bone])))
        bone = N(head_local=[0, 0, value], tail_local=[0, 1, value], roll=0, parent=None, use_connect=False, use_deform=True)
        return namespace["_edit_bones_fingerprint"](N(data=N(bones=[bone])))

    def test_script_mesh_uv_pose_and_bone_fingerprints_large_finite_values(self):
        for kind in ("mesh", "uv", "pose", "bone"):
            for value, neighbor in ((21474.83648, 21474.83649), (-21474.83649, -21474.83648),
                (1e8, 100000008.), (3.4028234663852886e38, 3.4028232635611926e38)):
                with self.subTest(kind=kind, value=value):
                    first = self.script_fingerprint(kind, value)
                    self.assertEqual(first, self.script_fingerprint(kind, value))
                    self.assertNotEqual(first, self.script_fingerprint(kind, neighbor))

    def test_large_finite_values_stable_and_quantized_changes_distinguishable(self):
        for value, neighbor in ((21474.83648, 21474.83649), (-21474.83649, -21474.83648),
            (1e8, 100000008.), (-1e8, -100000008.),
            (3.4028234663852886e38, 3.4028232635611926e38),
            (-3.4028234663852886e38, -3.4028232635611926e38)):
            with self.subTest(value=value):
                first = self.encode([value])
                self.assertEqual(first, self.encode([value]))
                self.assertNotEqual(first, self.encode([neighbor]))
        self.assertNotEqual(self.encode([1, 23]), self.encode([12, 3]))
        self.assertEqual(self.encode([1.00000001]), self.encode([1.00000002]))
if __name__ == "__main__": unittest.main()
