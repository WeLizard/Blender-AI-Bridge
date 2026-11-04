"""Facial evidence must detect authoring edits without changing its inputs."""
import copy
import threading
import unittest
from types import SimpleNamespace as NS

from rig_studio import core, face_inventory, model

UUID = "7b74c824-1fdc-4af1-a317-9de32a91d3ca"
SOURCE = {"objects": [{"uuid": UUID, "role": "body"}]}


class ID(dict):
    def __init__(self, name, kind, **attrs):
        super().__init__()
        self.name = self.name_full = name
        self.library = None
        self.bl_rna = NS(identifier=kind, properties=[])
        self.animation_data = None
        self.__dict__.update(attrs)


def fixture():
    basis = NS(name="Basis", data=[NS(co=[0., 0., 0.])], value=0., slider_min=0.,
               slider_max=1., mute=False, vertex_group="", interpolation="KEY_LINEAR", frame=0.)
    basis.relative_key = basis
    smile = copy.copy(basis)
    smile.name, smile.data, smile.relative_key = "Smile", [NS(co=[0., .5, 0.])], basis
    keys = ID("Keys", "Key", key_blocks=[basis, smile], use_relative=True,
              eval_time=0., reference_key=basis)
    mesh = ID("Mesh", "Mesh", vertices=[NS(co=[0., 0., 0.])], edges=[], polygons=[], shape_keys=keys)
    obj = ID("Face", "Object", data=mesh, type="MESH", mode="OBJECT", matrix_world=[[1., 0.], [0., 1.]])
    obj[model.UUID_TAG] = UUID
    return obj


class FaceInventoryTests(unittest.TestCase):
    def test_inventory_is_compatible_and_read_only(self):
        obj = fixture()
        before = copy.deepcopy(obj.__dict__)
        result = face_inventory.collect(SOURCE, objects=[obj])
        self.assertEqual(result["inventory"], {UUID: {"shape_keys": ["Basis", "Smile"]}})
        self.assertEqual(result["unsupported"], [])
        self.assertEqual(obj.data.shape_keys.key_blocks[1].data[0].co,
                         before["data"].shape_keys.key_blocks[1].data[0].co)
        self.assertEqual(result, face_inventory.collect(SOURCE, objects=[obj]))

    def test_geometry_relative_mode_and_key_metadata_change_evidence(self):
        for mutate in (
            lambda obj: obj.data.vertices[0].co.__setitem__(0, .2),
            lambda obj: obj.data.shape_keys.key_blocks[1].data[0].co.__setitem__(1, .8),
            lambda obj: setattr(obj.data.shape_keys, "use_relative", False),
            lambda obj: setattr(obj.data.shape_keys.key_blocks[1], "relative_key", obj.data.shape_keys.key_blocks[1]),
            lambda obj: setattr(obj.data.shape_keys.key_blocks[1], "slider_max", 2.),
            lambda obj: setattr(obj.data.shape_keys.key_blocks[1], "mute", True),
            lambda obj: setattr(obj.data.shape_keys.key_blocks[1], "vertex_group", "Mask"),
        ):
            obj = fixture()
            before = face_inventory.collect(SOURCE, objects=[obj])["source_evidence"]["fingerprint"]
            mutate(obj)
            self.assertNotEqual(before, face_inventory.collect(SOURCE, objects=[obj])["source_evidence"]["fingerprint"])

    def test_evaluated_values_do_not_invalidate_structural_evidence(self):
        obj = fixture()
        before = face_inventory.collect(SOURCE, objects=[obj])
        obj.data.shape_keys.key_blocks[1].value = .7
        obj.data.shape_keys.eval_time = 8.
        after = face_inventory.collect(SOURCE, objects=[obj])
        self.assertEqual(before["source_evidence"], after["source_evidence"])
        self.assertNotEqual(before["evaluation"], after["evaluation"])

    def test_world_transform_changes_structural_guard(self):
        obj = fixture()
        before = face_inventory.collect(SOURCE, objects=[obj])
        obj.matrix_world[0][1] = 3.
        after = face_inventory.collect(SOURCE, objects=[obj])
        self.assertNotEqual(before["source_evidence"], after["source_evidence"])

    def test_animation_content_is_included_for_all_three_owners(self):
        for owner in (lambda obj: obj, lambda obj: obj.data, lambda obj: obj.data.shape_keys):
            obj = fixture()
            animation = NS(bl_rna=NS(identifier="AnimData", properties=[NS(identifier="influence", type="FLOAT")]), influence=.5)
            owner(obj).animation_data = animation
            before = face_inventory.collect(SOURCE, objects=[obj])["source_evidence"]["fingerprint"]
            animation.influence = .7
            self.assertNotEqual(before, face_inventory.collect(SOURCE, objects=[obj])["source_evidence"]["fingerprint"])

    def test_unsupported_animation_structure_is_reported_explicitly(self):
        obj = fixture()
        obj.animation_data = NS(bl_rna=NS(identifier="AnimData", properties=[NS(identifier="unknown", type="POINTER")]), unknown=object())
        result = face_inventory.collect(SOURCE, objects=[obj])
        self.assertIn("Unsupported value type", result["unsupported"][0]["reason"])
        self.assertEqual(result["unsupported"], result["source_evidence"]["unsupported"])

    def test_collection_contents_and_referenced_action_content_are_hashed(self):
        class Collection(list):
            bl_rna = NS(identifier="ActionLayers", properties=[])
        obj = fixture()
        point = NS(bl_rna=NS(identifier="Keyframe", properties=[NS(identifier="co", type="FLOAT")]), co=[1., .2])
        action = ID("Expression", "Action", layers=Collection([point]))
        action.bl_rna.properties = [NS(identifier="layers", type="COLLECTION")]
        obj.animation_data = NS(bl_rna=NS(identifier="AnimData", properties=[NS(identifier="action", type="POINTER")]), action=action)
        before = face_inventory.collect(SOURCE, objects=[obj])
        point.co[1] = .9
        after = face_inventory.collect(SOURCE, objects=[obj])
        self.assertEqual(after["unsupported"], [])
        self.assertEqual(len(after["source_evidence"]["actions"]), 1)
        self.assertNotEqual(before["source_evidence"]["fingerprint"], after["source_evidence"]["fingerprint"])

    def test_missing_duplicate_edit_mode_and_worker_thread_reject(self):
        for objects, code in (([], "source_missing"), ([fixture(), fixture()], "duplicate_id")):
            with self.assertRaises(core.StudioError) as exc:
                face_inventory.collect(SOURCE, objects=objects)
            self.assertEqual(exc.exception.code, code)
        obj = fixture()
        obj.mode = "EDIT"
        with self.assertRaises(core.StudioError):
            face_inventory.collect(SOURCE, objects=[obj])
        errors = []
        def worker():
            try:
                face_inventory.collect(SOURCE, objects=[fixture()])
            except core.StudioError as exc:
                errors.append(exc.code)
        task = threading.Thread(target=worker)
        task.start()
        task.join()
        self.assertEqual(errors, ["context"])


if __name__ == "__main__":
    unittest.main()
