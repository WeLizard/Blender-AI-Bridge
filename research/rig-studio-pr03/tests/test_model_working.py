"""Working-copy lifecycle protections that run without Blender."""
import sys
import copy
import importlib.util
from pathlib import Path
import hashlib
import json
import uuid
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import patch, Mock

from rig_studio import core, model


class _Object:
    def __init__(self, name, **properties):
        self.name = name
        self.properties = properties

    def get(self, key, default=None):
        return self.properties.get(key, default)

    def __contains__(self, key):
        return key in self.properties

    def __setitem__(self, key, value):
        self.properties[key] = value

    def __delitem__(self, key):
        del self.properties[key]


class WorkingCopyLifecycle(unittest.TestCase):
    def test_v1_transform_hash_stays_world_based_while_v2_uses_stable_basis(self):
        class Vertex:
            co = (1.0, 2.0, 3.0)

        class Mesh:
            vertices = [Vertex()]
            edges = []
            polygons = []

        class MeshObject:
            data = Mesh()
            mode = "OBJECT"
            matrix_world = ((1., 0., 0., 8.), (0., 1., 0., 0.),
                            (0., 0., 1., 0.), (0., 0., 0., 1.))
            matrix_basis = ((1., 0., 0., 2.), (0., 1., 0., 0.),
                            (0., 0., 1., 0.), (0., 0., 0., 1.))
            name = "Test"

        legacy_matrix_hash = model._digest(model._bytes_for_numbers(
            value for row in MeshObject.matrix_world for value in row))
        self.assertEqual(model._mesh_hashes(MeshObject())[2], legacy_matrix_hash)
        self.assertNotEqual(model._mesh_hashes(MeshObject(), use_basis=True)[2],
                            legacy_matrix_hash)

    def test_transform_matrix_components_use_stable_seven_decimal_precision(self):
        self.assertEqual(model._stable_matrix_component(4.371138828673793e-08), 0.0)
        self.assertEqual(model._stable_matrix_component(-4.371138828673793e-08), 0.0)
        self.assertEqual(model._stable_matrix_component(1.234567891), 1.2345679)

    def setUp(self):
        self.character_id = "character"
        self.source_uuid = "source"
        self.source = _Object("Original")
        self.working = _Object("Original · Working",
            **{model.WORKING_SOURCE_TAG: self.source_uuid,
               model.WORKING_OWNER_TAG: self.character_id})
        self.saved_model = {
            "version": 2,
            "source": {"objects": [{"uuid": self.source_uuid, "role": "body"}],
                       "fingerprint": "source-fingerprint", "up_axis": "Z"},
            "source_height": {"measured_m": 1.0, "minimum_m": 0., "maximum_m": 1.},
            "height": {"measured_m": 1.69, "minimum_m": 0., "maximum_m": 1.69},
            "target_height_m": 1.69,
            "working": {"version": 2, "source_fingerprint": "source-fingerprint",
                        "working_fingerprint": "saved-working-fingerprint",
                        "scale_ratio": 1.69},
        }
        self.profile = {"id": self.character_id,
                        "settings": {"model": self.saved_model}}
        self.context = NS(scene=NS(objects={self.source.name}),
                          view_layer=NS(update=lambda: None))
        self.fake_bpy = ModuleType("bpy")
        self.fake_bpy.data = NS(objects=[self.source, self.working])
        self.bpy = patch.dict(sys.modules, {"bpy": self.fake_bpy})
        self.bpy.start()
        self.addCleanup(self.bpy.stop)
        self.source_map = patch.object(model, "_uuid_map",
                                       return_value={self.source_uuid: self.source})
        self.source_map.start()
        self.addCleanup(self.source_map.stop)
        self.working_map = patch.object(model, "working_uuid_map",
            return_value={self.source_uuid: self.working})
        self.working_map.start()
        self.addCleanup(self.working_map.stop)
        self.dependencies = patch.object(model, "_dependencies")
        self.dependencies.start()
        self.addCleanup(self.dependencies.stop)
        self.source_reads = patch.object(model, "_source", side_effect=lambda objects, *args, **kwargs:
            ({"fingerprint": "source-fingerprint"},
             {"measured_m": 1.0, "minimum_m": 0., "maximum_m": 1.}) if objects == [self.source] else
            ({"fingerprint": "edited-working-fingerprint"},
             {"measured_m": 1.69, "minimum_m": 0., "maximum_m": 1.69}))
        self.source_reads.start()
        self.addCleanup(self.source_reads.stop)
        self.content_fingerprint = patch.object(model, "_working_content_fingerprint",
                                                return_value="edited-working-fingerprint")
        self.content_fingerprint.start()
        self.addCleanup(self.content_fingerprint.stop)

    def test_set_height_preserves_edited_working_mesh(self):
        with patch.object(model, "_build_working") as build:
            with self.assertRaises(core.StudioError) as error:
                model.set_height({"target_height_m": 1.8}, self.context, self.profile)
        self.assertEqual(error.exception.code, "stale_working")
        self.assertIn("edits are preserved", str(error.exception))
        build.assert_not_called()
        self.assertIs(self.working, self.fake_bpy.data.objects[1])

    def legacy_profile(self):
        profile = copy.deepcopy(self.profile)
        profile["settings"]["model"]["version"] = 1
        profile["landmarks"], profile["regions"] = {}, {}
        return profile

    def test_legacy_set_height_builds_requested_target_directly(self):
        profile = self.legacy_profile()
        original = copy.deepcopy(profile)
        self.fake_bpy.data.objects = [self.source]
        fresh = {"version": 2}
        with patch.object(model, "current_model", return_value=profile["settings"]["model"]), \
                patch.object(model, "_build_working", return_value=(fresh, [self.working])) as build, \
                patch.object(model, "_visibility_snapshot", return_value={}), \
                patch.object(model, "_selection_snapshot", return_value={}):
            result, transaction = model.set_height({"target_height_m": 1.8}, self.context, profile)
        self.assertIs(result, fresh)
        self.assertEqual(build.call_args.args[-1], 1.8)
        self.assertEqual(transaction["old_working"], [])
        self.assertEqual(profile, original)

    def test_legacy_guides_fail_before_build(self):
        for field in ("landmarks", "regions"):
            profile = self.legacy_profile()
            profile[field] = {"existing": {"position": [0, 0, 1]}}
            with patch.object(model, "current_model", return_value=profile["settings"]["model"]), \
                    patch.object(model, "_build_working") as build:
                with self.assertRaises(core.StudioError) as error:
                    model.set_height({"target_height_m": 1.8}, self.context, profile)
            self.assertEqual(error.exception.code, "legacy_guides")
            build.assert_not_called()

    def test_legacy_existing_working_copy_is_preserved(self):
        profile = self.legacy_profile()
        with patch.object(model, "current_model", return_value=profile["settings"]["model"]), \
                patch.object(model, "_build_working") as build:
            with self.assertRaises(core.StudioError) as error:
                model.set_height({"target_height_m": 1.8}, self.context, profile)
        self.assertEqual(error.exception.code, "working_duplicate")
        build.assert_not_called()

    def test_commit_retires_old_owner_and_rollback_restores_it(self):
        self.working.hide_set = Mock()
        transaction = {"sources": [], "working": [], "old_working": [self.working]}
        model.commit_registration(transaction)
        self.assertIsNone(self.working.get(model.WORKING_OWNER_TAG))
        with patch.object(model, "_remove_working"):
            model.rollback_registration(transaction)
        self.assertEqual(self.working.get(model.WORKING_OWNER_TAG), self.character_id)

    def test_commit_readback_failure_propagates_to_outer_rollback_owner(self):
        handlers = ModuleType("bpy.app.handlers")
        handlers.persistent = lambda fn: fn
        with patch.dict(sys.modules, {"bpy.app.handlers": handlers}):
            spec = importlib.util.spec_from_file_location("rig_studio._model_adapter_test",
                Path(__file__).resolve().parents[1] / "rig_studio" / "adapter.py")
            adapter = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(adapter)
        scene = NS(as_pointer=lambda: 1)
        context = NS(scene=scene, selected_objects=[],
                     view_layer=NS(update=lambda: None))
        response = {"result": {"character_id": self.character_id}}
        transaction = {"working": [], "old_working": []}
        with patch.object(core, "dumps", return_value="candidate"), \
                patch.object(core, "_profile", return_value=self.profile), \
                patch.object(model, "commit_registration"), \
                patch.object(model, "current_model", side_effect=core.StudioError("stale_working", "changed")) as read, \
                patch.object(model, "finalize_registration") as finalize, \
                patch.object(model, "rollback_registration") as rollback:
            with self.assertRaises(core.StudioError):
                adapter._commit_model_store(context, "original", "token", {}, response, transaction)
        read.assert_called_once_with(self.profile, context)
        finalize.assert_not_called()
        rollback.assert_not_called()
        self.assertEqual(scene.rig_studio_profiles, "original")

    def test_refresh_preserves_edited_working_mesh(self):
        with patch.object(model, "_build_working") as build:
            with self.assertRaises(core.StudioError) as error:
                model.refreshed_model(self.profile, self.context)
        self.assertEqual(error.exception.code, "stale_working")
        self.assertIn("edits are preserved", str(error.exception))
        build.assert_not_called()
        self.assertIs(self.working, self.fake_bpy.data.objects[1])

    def test_unit_refresh_validates_old_units_and_builds_in_current_units(self):
        self.saved_model["source"]["unit_scale_m"] = 1.
        self.context.scene.unit_settings = NS(scale_length=.01)
        self.content_fingerprint.stop()
        self.source_reads.stop()
        reads = []
        def source_read(objects, *args, **kwargs):
            reads.append((objects, kwargs.get("unit_scale")))
            return ({"fingerprint": "source-fingerprint"},
                    {"measured_m": 1.69 if objects == [self.working] else 1.})
        fresh = {"working": {"version": 2}}
        with patch.object(model, "_source", side_effect=source_read), \
                patch.object(model, "_working_content_fingerprint", return_value="saved-working-fingerprint"), \
                patch.object(model, "_build_working", return_value=(fresh, [])) as build, \
                patch.object(model, "_visibility_snapshot", return_value={}), \
                patch.object(model, "_selection_snapshot", return_value={}):
            result, transaction = model.refreshed_model(self.profile, self.context)
        self.assertIs(result, fresh)
        self.assertEqual(reads, [([self.source], None), ([self.source], 1.), ([self.working], 1.)])
        self.assertEqual(build.call_args.args[-1], 1.69)
        self.assertEqual(transaction["old_working"], [self.working])

    def test_profile_validation_checks_working_manifest_and_scale_ratio(self):
        _, created = core.apply(core.empty_store(),
            {"command": "profile.create", "name": "Working manifest"})
        profile = created["result"]["profile"]
        source_uuid = str(uuid.uuid4())
        source = {"objects": [{"uuid": source_uuid, "role": "body",
            "topology_hash": "a" * 64, "positions_hash": "b" * 64,
            "matrix_hash": "c" * 64}], "fingerprint": "d" * 64,
            "unit_scale_m": 1.0, "up_axis": "Z"}
        working = {"version": 1, "source_fingerprint": source["fingerprint"],
            "working_fingerprint": "e" * 64, "target_height_m": 1.69,
            "scale_ratio": 1.69, "pivot_world": [0., 0., 0.],
            "objects": [{"uuid": source_uuid, "role": "body", "name": "Body · Working"}]}
        working["fingerprint"] = hashlib.sha256(json.dumps(working, sort_keys=True,
            allow_nan=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        profile["settings"]["model"] = {"version": 2, "source": source,
            "source_height": {"measured_m": 1., "minimum_m": 0., "maximum_m": 1.},
            "height": {"measured_m": 1.69, "minimum_m": 0., "maximum_m": 1.69},
            "target_height_m": 1.69, "working": working}
        self.assertTrue(core.validate_profile(profile)["valid"])
        bad_manifest = json.loads(json.dumps(profile))
        bad_manifest["settings"]["model"]["working"]["scale_ratio"] = 2.0
        with self.assertRaises(core.StudioError):
            core.validate_profile(bad_manifest)
        bad_ratio = json.loads(json.dumps(profile))
        bad_ratio["settings"]["model"]["working"]["objects"][0]["name"] = "Altered"
        with self.assertRaises(core.StudioError):
            core.validate_profile(bad_ratio)


if __name__ == "__main__":
    unittest.main()
