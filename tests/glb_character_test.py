# SPDX-License-Identifier: GPL-3.0-or-later
"""Stdlib-only artifact checks; fixtures never touch a running Blender scene."""
import copy
import base64
import importlib.util
import json
from pathlib import Path
import shutil
import struct
import unittest
import uuid

PROJECT = Path(__file__).resolve().parents[1]
MODULE = PROJECT / "addon/blender_ai_bridge/tools/glb_character.py"
# Independent literal vocabulary, so an accidental production omission is caught.
NAMES = "eyeBlinkLeft eyeLookDownLeft eyeLookInLeft eyeLookOutLeft eyeLookUpLeft eyeSquintLeft eyeWideLeft eyeBlinkRight eyeLookDownRight eyeLookInRight eyeLookOutRight eyeLookUpRight eyeSquintRight eyeWideRight jawForward jawLeft jawRight jawOpen mouthClose mouthFunnel mouthPucker mouthLeft mouthRight mouthSmileLeft mouthSmileRight mouthFrownLeft mouthFrownRight mouthDimpleLeft mouthDimpleRight mouthStretchLeft mouthStretchRight mouthRollLower mouthRollUpper mouthShrugLower mouthShrugUpper mouthPressLeft mouthPressRight mouthLowerDownLeft mouthLowerDownRight mouthUpperUpLeft mouthUpperUpRight browDownLeft browDownRight browInnerUp browOuterUpLeft browOuterUpRight cheekPuff cheekSquintLeft cheekSquintRight noseSneerLeft noseSneerRight tongueOut".split()


def fixture():
    payload = bytearray()
    doc = {"asset": {"version": "2.0"}, "buffers": [], "bufferViews": [], "accessors": [],
           "nodes": [{"mesh": 0, "skin": 0}, {}], "scenes": [{"nodes": [0, 1]}], "scene": 0,
           "skins": [{"joints": [1]}]}

    def accessor(rows, component=5126, kind="VEC3"):
        while len(payload) % 4:
            payload.append(0)
        offset = len(payload)
        fmt = {5126: "f", 5123: "H"}[component]
        flat = [value for row in rows for value in row]
        payload.extend(struct.pack("<" + fmt * len(flat), *flat))
        doc["bufferViews"].append({"buffer": 0, "byteOffset": offset, "byteLength": len(payload) - offset})
        doc["accessors"].append({"bufferView": len(doc["bufferViews"]) - 1,
                                 "componentType": component, "type": kind, "count": len(rows)})
        return len(doc["accessors"]) - 1

    position = accessor([(0, 0, 0), (1, 0, 0), (0, 1, 0)])
    joints = accessor([(0, 0, 0, 0)] * 3, 5123, "VEC4")
    weights = accessor([(1, 0, 0, 0)] * 3, kind="VEC4")
    indices = accessor([(0,), (1,), (2,)], 5123, "SCALAR")
    targets = [{"POSITION": accessor([(0, 0, (i + 1) / 100), (0, 0, 0), (0, 0, 0)])} for i in range(52)]
    uv = accessor([(0, 0), (1, 0), (0, 1)], kind="VEC2")
    doc["materials"] = [{"name": "FixtureMaterial"}]
    doc["meshes"] = [{"extras": {"targetNames": NAMES.copy()}, "primitives": [
        {"attributes": {"POSITION": position, "JOINTS_0": joints, "WEIGHTS_0": weights, "TEXCOORD_0": uv},
         "indices": indices, "targets": targets, "material": 0}]}]
    doc["buffers"] = [{"byteLength": len(payload)}]
    return doc, payload


def glb(doc, payload):
    encoded = json.dumps(doc, separators=(",", ":")).encode()
    encoded += b" " * (-len(encoded) % 4)
    payload = bytes(payload) + b"\0" * (-len(payload) % 4)
    body = struct.pack("<II", len(encoded), 0x4E4F534A) + encoded
    body += struct.pack("<II", len(payload), 0x004E4942) + payload
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


class GlbCharacterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if MODULE.exists():
            spec = importlib.util.spec_from_file_location("glb_character", MODULE)
            cls.gate = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.gate)
        else:
            cls.gate = None

    def inspect(self, doc=None, payload=None, raw=None, **kwargs):
        self.assertIsNotNone(self.gate, "GLB artifact inspection has not been implemented")
        if doc is None:
            doc, payload = fixture()
        root = PROJECT / ".test-tmp"
        root.mkdir(exist_ok=True)
        directory = root / ("glb-" + uuid.uuid4().hex)
        directory.mkdir()
        try:
            path = Path(directory) / "character.glb"
            data = glb(doc, payload) if raw is None else raw
            path.write_bytes(data)
            before = path.read_bytes()
            result = self.gate.inspect_glb_character_data(str(path), **kwargs)
            self.assertEqual(path.read_bytes(), before, "Inspection must never rewrite the artifact")
            self.assertEqual(list(Path(directory).iterdir()), [path])
            return result
        finally:
            shutil.rmtree(directory)

    def test_named_but_zero_position_delta_fails_export_gate(self):
        doc, payload = fixture()
        acc = doc["accessors"][doc["meshes"][0]["primitives"][0]["targets"][17]["POSITION"]]
        view = doc["bufferViews"][acc["bufferView"]]
        payload[view["byteOffset"]:view["byteOffset"] + view["byteLength"]] = b"\0" * view["byteLength"]
        result = self.inspect(doc, payload)
        self.assertEqual(result["export_verdict"], "fail", result)
        jaw = next(row for row in result["channels"] if row["name"] == "jawOpen")
        self.assertEqual(jaw["verdict"], "fail")

    def test_complete_artifact_passes_structure_but_delivery_stays_unverified(self):
        result = self.inspect()
        self.assertEqual(result["export_verdict"], "pass", result)
        self.assertEqual(result["verdict"], "unverified")
        self.assertEqual(len(result["channels"]), 52)
        self.assertTrue(all(row["verdict"] == "pass" for row in result["channels"]))

    def test_uv_or_material_missing_on_any_primitive_fails_character_profile(self):
        for field in ("TEXCOORD_0", "material"):
            with self.subTest(field=field):
                doc, payload = fixture()
                primitives = doc["meshes"][0]["primitives"]
                primitives.append(copy.deepcopy(primitives[0]))
                if field == "TEXCOORD_0":
                    del primitives[1]["attributes"][field]
                else:
                    del primitives[1][field]
                self.assertEqual(self.inspect(doc, payload)["export_verdict"], "fail")

    def test_exported_uv_must_be_readable_finite_vec2_for_every_vertex(self):
        for issue in ("type", "count", "nonfinite"):
            with self.subTest(issue=issue):
                doc, payload = fixture()
                uv_index = doc["meshes"][0]["primitives"][0]["attributes"]["TEXCOORD_0"]
                uv = doc["accessors"][uv_index]
                if issue == "type":
                    # Same bytes/count and a valid scalar layout: only the UV
                    # semantic can catch this wrong accessor type.
                    uv["type"] = "SCALAR"
                elif issue == "count":
                    uv["count"] = 2
                else:
                    view = doc["bufferViews"][uv["bufferView"]]
                    struct.pack_into("<f", payload, view["byteOffset"], float("nan"))
                self.assertEqual(self.inspect(doc, payload)["export_verdict"], "fail")

    def test_exported_material_reference_must_resolve(self):
        doc, payload = fixture()
        doc["meshes"][0]["primitives"][0]["material"] = 1
        self.assertEqual(self.inspect(doc, payload)["export_verdict"], "fail")

    def test_mesh_local_name_mapping_cannot_be_replaced_by_union_across_meshes(self):
        doc, payload = fixture()
        doc["meshes"].append(copy.deepcopy(doc["meshes"][0]))
        doc["meshes"][0]["extras"]["targetNames"][17] = "NotJawOpen"
        doc["meshes"][1]["extras"]["targetNames"][0] = "NotEyeBlinkLeft"
        result = self.inspect(doc, payload, mesh_index=0)
        self.assertEqual(result["export_verdict"], "fail")

    def test_out_of_range_skin_palette_index_fails(self):
        doc, payload = fixture()
        view = doc["bufferViews"][doc["accessors"][1]["bufferView"]]
        struct.pack_into("<H", payload, view["byteOffset"], 7)
        self.assertEqual(self.inspect(doc, payload)["export_verdict"], "fail")

    def test_vertex_with_no_skin_influence_fails(self):
        doc, payload = fixture()
        view = doc["bufferViews"][doc["accessors"][2]["bufferView"]]
        payload[view["byteOffset"]:view["byteOffset"] + 16] = b"\0" * 16
        self.assertEqual(self.inspect(doc, payload)["export_verdict"], "fail")

    def test_duplicate_positive_influences_for_one_joint_fail(self):
        doc, payload = fixture()
        view = doc["bufferViews"][doc["accessors"][2]["bufferView"]]
        struct.pack_into("<ffff", payload, view["byteOffset"], 0.5, 0.5, 0, 0)
        self.assertEqual(self.inspect(doc, payload)["export_verdict"], "fail")

    def test_broken_joint_node_or_missing_weight_accessor_fails(self):
        for issue in ("joint", "weights"):
            doc, payload = fixture()
            if issue == "joint":
                doc["skins"][0]["joints"] = [99]
            else:
                del doc["meshes"][0]["primitives"][0]["attributes"]["WEIGHTS_0"]
            self.assertEqual(self.inspect(doc, payload)["export_verdict"], "fail")

    def test_duplicate_names_or_name_target_count_mismatch_fails(self):
        for issue in ("name", "count"):
            doc, payload = fixture()
            if issue == "name":
                doc["meshes"][0]["extras"]["targetNames"][0] = "jawOpen"
            else:
                doc["meshes"][0]["primitives"][0]["targets"].pop()
            self.assertEqual(self.inspect(doc, payload)["export_verdict"], "fail")

    def test_nonfinite_morph_bytes_fail(self):
        doc, payload = fixture()
        view = doc["bufferViews"][doc["accessors"][4]["bufferView"]]
        struct.pack_into("<f", payload, view["byteOffset"], float("nan"))
        self.assertEqual(self.inspect(doc, payload)["export_verdict"], "fail")

    def test_embedded_gltf_data_uri_is_inspected_without_sibling_io(self):
        self.assertIsNotNone(self.gate)
        doc, payload = fixture()
        doc["buffers"][0]["uri"] = "data:application/octet-stream;base64," + base64.b64encode(payload).decode()
        path = PROJECT / ".test-tmp" / ("character-" + uuid.uuid4().hex + ".gltf")
        path.parent.mkdir(exist_ok=True)
        try:
            path.write_text(json.dumps(doc), encoding="utf-8")
            self.assertEqual(self.gate.inspect_glb_character_data(str(path))["export_verdict"], "pass")
        finally:
            path.unlink()

    def test_broken_primitive_index_and_accessor_range_fail(self):
        for mutation in ("indices", "bufferView"):
            with self.subTest(mutation=mutation):
                doc, payload = fixture()
                if mutation == "indices":
                    view = doc["bufferViews"][doc["accessors"][3]["bufferView"]]
                    struct.pack_into("<H", payload, view["byteOffset"], 3)
                else:
                    doc["accessors"][0]["byteOffset"] = 65536
                self.assertEqual(self.inspect(doc, payload)["export_verdict"], "fail")

    def test_missing_node_skin_does_not_pass_from_loose_skin_definition(self):
        doc, payload = fixture()
        del doc["nodes"][0]["skin"]
        self.assertEqual(self.inspect(doc, payload)["export_verdict"], "fail")

    def test_external_uri_is_unverified_and_never_fetched(self):
        doc, payload = fixture()
        doc["buffers"][0]["uri"] = "https://127.0.0.1:1/do-not-fetch.bin"
        result = self.inspect(doc, payload)
        self.assertEqual(result["export_verdict"], "unverified", result)
        self.assertIn("external", str(result).lower())

    def test_budget_cannot_turn_skipped_binary_evidence_into_pass(self):
        result = self.inspect(max_accessor_elements=5)
        self.assertEqual(result["export_verdict"], "unverified", result)

    def test_interleaved_morph_position_uses_stride(self):
        doc, payload = fixture()
        accessor = doc["accessors"][4]
        offset = len(payload)
        payload.extend(struct.pack("<ffffffffffff", 0, 0, 0.25, 99, 0, 0, 0, 99, 0, 0, 0, 99))
        doc["bufferViews"].append({"buffer": 0, "byteOffset": offset, "byteLength": 48, "byteStride": 16})
        accessor["bufferView"] = len(doc["bufferViews"]) - 1
        doc["buffers"][0]["byteLength"] = len(payload)
        result = self.inspect(doc, payload)
        self.assertEqual(result["export_verdict"], "pass", result)
        self.assertAlmostEqual(result["channels"][0]["max_position_delta"], 0.25)

    def test_attribute_count_mismatch_fails_even_when_morphs_and_skin_are_valid(self):
        doc, payload = fixture()
        doc["accessors"].append(dict(doc["accessors"][0], count=2))
        doc["meshes"][0]["primitives"][0]["attributes"]["NORMAL"] = len(doc["accessors"]) - 1
        self.assertEqual(self.inspect(doc, payload)["export_verdict"], "fail")

    def test_compressed_buffer_with_metadata_only_stays_unverified(self):
        doc, payload = fixture()
        doc["bufferViews"][0]["extensions"] = {"EXT_meshopt_compression": {"buffer": 0}}
        self.assertEqual(self.inspect(doc, payload)["export_verdict"], "unverified")

    def test_malformed_glb_chunk_or_header_fails_without_exception(self):
        doc, payload = fixture()
        original = glb(doc, payload)
        for raw in (b"bad", original[:-1], original[:12] + struct.pack("<II", 0xFFFFFFFC, 0x4E4F534A) + original[20:]):
            with self.subTest(length=len(raw)):
                self.assertEqual(self.inspect(raw=raw)["export_verdict"], "fail")

    def test_sparse_morph_deltas_are_decoded(self):
        doc, payload = fixture()
        accessor = doc["accessors"][4]
        del accessor["bufferView"]
        while len(payload) % 4:
            payload.append(0)
        offset = len(payload)
        payload.extend(struct.pack("<Ifff", 0, 0, 0, 0.25))
        index_view = len(doc["bufferViews"])
        doc["bufferViews"].extend([{"buffer": 0, "byteOffset": offset, "byteLength": 4},
                                    {"buffer": 0, "byteOffset": offset + 4, "byteLength": 12}])
        accessor["sparse"] = {"count": 1, "indices": {"bufferView": index_view, "componentType": 5125},
                              "values": {"bufferView": index_view + 1}}
        doc["buffers"][0]["byteLength"] = len(payload)
        self.assertEqual(self.inspect(doc, payload)["export_verdict"], "pass")


if __name__ == "__main__":
    unittest.main()
