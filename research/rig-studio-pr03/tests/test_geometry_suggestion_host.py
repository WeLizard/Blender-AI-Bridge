"""Geometry suggestion dispatch and source collection without starting Blender."""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from rig_studio import core, landmarks, model
from rig_studio import geometry_suggestion as real_geometry
from test_landmarks import LandmarkFixture


class _WorldMatrix:
    def __matmul__(self, xyz):
        return [xyz[0] + 10, xyz[1], xyz[2]]

    def inverted(self):
        return _InverseMatrix()


class _InverseMatrix:
    def __matmul__(self, xyz):
        return [xyz[0] - 10, xyz[1], xyz[2]]


class GeometrySuggestionHostTests(LandmarkFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        handlers = ModuleType("bpy.app.handlers")
        handlers.persistent = lambda fn: fn
        fake_bpy = ModuleType("bpy")
        fake_bpy.app = NS(handlers=handlers)
        self.fake_kernel = ModuleType("rig_studio.geometry_suggestion")
        self.fake_kernel.ring_guide = real_geometry.ring_guide
        self.fake_kernel.suggest = Mock(return_value={"status": "suggested",
            "world_position": [10.5, 0.5, 0], "diagnostics": {"hit_count": 2}})
        self.modules = patch.dict(sys.modules, {"bpy": fake_bpy,
            "bpy.app.handlers": handlers, "rig_studio.geometry_suggestion": self.fake_kernel})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        # Full discovery may have already imported the real kernel onto the package.
        import rig_studio
        self.kernel_attribute = patch.object(rig_studio, "geometry_suggestion", self.fake_kernel, create=True)
        self.kernel_attribute.start()
        self.addCleanup(self.kernel_attribute.stop)
        spec = importlib.util.spec_from_file_location("rig_studio._geometry_adapter_test",
            Path(__file__).resolve().parents[1] / "rig_studio" / "adapter.py")
        self.adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.adapter)
        self.context = NS(scene=NS(rig_studio_profiles=core.dumps(self.store),
                                  as_pointer=lambda: 914, objects={"Body": object()}))
        self.mesh = NS(vertices=[NS(co=xyz) for xyz in ([0, 0, 0], [1, 0, 0],
            [1, 1, 0], [0, 1, 0], [99, 99, 99])],
            polygons=[NS(vertices=(0, 1, 2, 3)), NS(vertices=(2, 3, 4))],
            loop_triangles=[NS(polygon_index=0, vertices=(0, 1, 2)),
                NS(polygon_index=0, vertices=(0, 2, 3)),
                NS(polygon_index=1, vertices=(2, 3, 4))],
            calc_loop_triangles=Mock(), shape_keys=None)
        self.obj = NS(type="MESH", name="Body", mode="OBJECT", data=self.mesh,
                      matrix_world=_WorldMatrix(), modifiers=[])
        self.preflight = patch.object(landmarks, "preflight", return_value=self.obj)
        self.preflight_mock = self.preflight.start()
        self.addCleanup(self.preflight.stop)
        self.uuid_map = patch.object(model, "_uuid_map", return_value={self.anchor: self.obj})
        self.uuid_map.start()
        self.addCleanup(self.uuid_map.stop)
        self.current_model = patch.object(model, "current_model", return_value=self.profile["settings"]["model"])
        self.current_model.start()
        self.addCleanup(self.current_model.stop)

    def command(self, **values):
        token = self.adapter.execute({"command": "profile.read", "character_id": self.id},
                                     self.context)["result"]["scene_token"]
        return dict(command="landmark.suggest_geometry", character_id=self.id,
            expected_revision=self.profile["revision"], expected_scene_token=token,
            expected_source_fingerprint="d" * 64, role="elbow.L",
            selection={"object_uuid": self.anchor, "polygon_indices": [0]},
            method="ray_midpoint", query={"start_world": [10, 0, -1],
                                           "end_world": [10, 0, 1]}, **values)

    def execute(self, command=None):
        before = self.context.scene.rig_studio_profiles
        result = self.adapter.execute(command or self.command(), self.context)
        self.assertEqual(self.context.scene.rig_studio_profiles, before)
        return result

    def ring_command(self):
        token = self.adapter.execute({"command": "profile.read", "character_id": self.id},
                                     self.context)["result"]["scene_token"]
        return {"command": "region.preview_ring", "character_id": self.id,
            "expected_revision": self.profile["revision"], "expected_scene_token": token,
            "expected_source_fingerprint": "d" * 64,
            "selection": {"object_uuid": self.anchor, "polygon_indices": [0, 1, 2, 3]}}

    def make_ring_mesh(self):
        coords = [[-1,-1,0], [1,-1,0], [1,1,0], [-1,1,0],
                  [-1,-1,2], [1,-1,2], [1,1,2], [-1,1,2]]
        self.mesh.vertices = [NS(co=xyz) for xyz in coords]
        self.mesh.polygons = [NS(vertices=tuple(face)) for face in
            ([0,1,5,4], [1,2,6,5], [2,3,7,6], [3,0,4,7])]

    def test_ring_preview_and_accept_persist_typed_record_once(self):
        self.make_ring_mesh()
        preview_command = self.ring_command()
        preview = self.adapter.execute(preview_command, self.context)
        self.assertTrue(preview["ok"], preview)
        result = preview["result"]
        self.assertEqual(result["status"], "suggested")
        self.assertFalse(result["saved"])
        accept = result["accept_command"]
        response = self.adapter.execute(accept, self.context)
        self.assertTrue(response["ok"], response)
        saved = core.read_store(self.context.scene.rig_studio_profiles)["characters"][self.id]
        record = next(iter(saved["regions"].values()))
        self.assertEqual(record["type"], "ring_guide")
        self.assertEqual(record["version"], 1)
        self.assertEqual(record["source"]["object_uuid"], self.anchor)
        self.assertEqual(record["polygon_indices"], [0, 1, 2, 3])
        self.assertEqual(record["anatomical_validity"], "unverified")

    def test_ring_accept_rejects_changed_preview_and_unregistered_source(self):
        self.make_ring_mesh()
        result = self.adapter.execute(self.ring_command(), self.context)["result"]
        accept = result["accept_command"]
        accept["expected_preview"]["axis_origin"][2] += 0.1
        rejected = self.adapter.execute(accept, self.context)
        self.assertEqual(rejected["error"]["code"], "stale_geometry_suggestion")
        accept["expected_preview"]["axis_origin"][2] -= 0.1
        accept["selection"]["object_uuid"] = "00000000-0000-4000-8000-000000000000"
        rejected = self.adapter.execute(accept, self.context)
        self.assertIn(rejected["error"]["code"], {"source_invalid", "source_missing"})

    def test_generic_region_write_requires_token_and_live_model_but_removal_does_not(self):
        self.make_ring_mesh()
        ring = self.adapter.execute(self.ring_command(), self.context)["result"]
        saved = self.adapter.execute(ring["accept_command"], self.context)
        self.assertTrue(saved["ok"], saved)
        read = self.adapter.execute({"command": "profile.read", "character_id": self.id}, self.context)["result"]
        guide_id = next(iter(read["profile"]["regions"]))
        station_id = "00000000-0000-4000-8000-000000000001"
        regions = dict(read["profile"]["regions"])
        regions[station_id] = {"id": station_id, "type": "ring_station", "version": 1,
            "name": "Shoulder", "semantic_role": "shoulder.upper",
            "region_ids": [guide_id], "anatomical_validity": "unverified"}
        command = {"command": "profile.update", "character_id": self.id,
                   "expected_revision": read["profile"]["revision"], "patch": {"regions": regions}}
        before = self.context.scene.rig_studio_profiles
        rejected = self.adapter.execute(command, self.context)
        self.assertEqual(rejected["error"]["code"], "stale_session")
        self.assertEqual(before, self.context.scene.rig_studio_profiles)
        command["expected_scene_token"] = read["scene_token"]
        with patch.object(model, "current_model", side_effect=core.StudioError("stale_working", "edited")):
            rejected = self.adapter.execute(command, self.context)
        self.assertEqual(rejected["error"]["code"], "stale_working")
        self.assertEqual(before, self.context.scene.rig_studio_profiles)
        accepted = self.adapter.execute(command, self.context)
        self.assertTrue(accepted["ok"], accepted)
        current = self.adapter.execute({"command": "profile.read", "character_id": self.id}, self.context)["result"]
        removal = {"command": "profile.update", "character_id": self.id,
                   "expected_revision": current["profile"]["revision"],
                   "patch": {"regions": {guide_id: current["profile"]["regions"][guide_id]}}}
        with patch.object(model, "current_model", side_effect=core.StudioError("stale_working", "edited")):
            removed = self.adapter.execute(removal, self.context)
        self.assertTrue(removed["ok"], removed)

    def test_suggestion_collects_only_selected_base_triangles_and_is_read_only(self):
        result = self.execute()
        self.assertTrue(result["ok"], result)
        result = result["result"]
        self.assertEqual(result["status"], "suggested")
        self.assertFalse(result["saved"])
        self.assertEqual(result["anatomical_validity"], "unverified")
        vertices, triangles, method, query = self.fake_kernel.suggest.call_args.args
        self.assertEqual(vertices, [[10, 0, 0], [11, 0, 0], [11, 1, 0], [10, 1, 0]])
        self.assertEqual(triangles, [[0, 1, 2], [0, 2, 3]])
        self.assertEqual(method, "ray_midpoint")
        self.assertEqual(query, self.command()["query"])
        self.mesh.calc_loop_triangles.assert_called_once_with()
        accept = result["accept_command"]
        self.assertEqual(accept["command"], "landmark.accept_geometry")
        self.assertEqual(accept["role"], "elbow.L")
        self.assertEqual(accept["expected_world_position"], result["world_position"])
        self.assertEqual(accept["selection"], self.command()["selection"])
        self.assertEqual(accept["expected_scene_token"], self.command()["expected_scene_token"])

    def test_kernel_unsupported_and_invalid_inputs_never_offer_accept(self):
        self.fake_kernel.suggest.return_value = {"status": "unsupported",
            "reason": "open_surface", "diagnostics": {"hit_count": 1}}
        result = self.execute()["result"]
        self.assertEqual(result["status"], "unsupported")
        self.assertEqual(result["reason"], "open_surface")
        self.assertNotIn("accept_command", result)
        self.fake_kernel.suggest.side_effect = ValueError("Degenerate query")
        result = self.execute()
        self.assertEqual(result["error"]["code"], "schema")

    def test_section_query_uses_same_world_coordinate_contract(self):
        command = self.command()
        command.update(method="section_centroid", query={"origin_world": [10, 0, 0],
            "normal_world": [0, 0, 1]})
        self.assertTrue(self.execute(command)["ok"])
        self.assertEqual(self.fake_kernel.suggest.call_args.args[2:],
                         ("section_centroid", command["query"]))

    def test_explicit_accept_writes_once_and_replays_fail_with_stale_token(self):
        accept = self.execute()["result"]["accept_command"]
        accept["name"] = "Локоть"
        fake_math = ModuleType("mathutils")
        fake_math.Vector = list
        with patch.dict(sys.modules, {"mathutils": fake_math}):
            result = self.adapter.execute(accept, self.context)
        self.assertTrue(result["ok"], result)
        saved = core.read_store(self.context.scene.rig_studio_profiles)["characters"][self.id]
        point = next(iter(landmarks.points(saved).values()))
        self.assertEqual(point["position"], [0.5, 0.5, 0])
        self.assertEqual(point["role"], "elbow.L")
        self.assertEqual(point["name"], "Локоть")
        self.assertEqual(self.fake_kernel.suggest.call_count, 2)
        self.assertEqual(self.adapter.execute(accept, self.context)["error"]["code"], "stale_session")

    def test_accept_rechecks_visible_shape_before_any_write(self):
        accept = self.execute()["result"]["accept_command"]
        self.obj.modifiers = [NS(show_viewport=True, type="ARMATURE")]
        self.assertEqual(self.execute(accept)["error"]["code"], "geometry_unsupported")
        self.obj.modifiers = []
        basis = NS(value=0)
        self.mesh.shape_keys = NS(use_relative=True, reference_key=basis,
            key_blocks=[basis, NS(value=0.3)])
        self.assertEqual(self.execute(accept)["error"]["code"], "geometry_unsupported")
        self.mesh.shape_keys.key_blocks[1].value = 0
        self.obj.show_only_shape_key = True
        self.assertEqual(self.execute(accept)["error"]["code"], "geometry_unsupported")
        self.assertEqual(self.fake_kernel.suggest.call_count, 1)

    def test_accept_rejects_stale_geometry_query_or_expected_position(self):
        accept = self.execute()["result"]["accept_command"]
        self.preflight_mock.side_effect = core.StudioError("stale_source", "Geometry changed")
        self.assertEqual(self.execute(accept)["error"]["code"], "stale_source")
        self.preflight_mock.side_effect = None
        self.fake_kernel.suggest.return_value["world_position"] = [10.8, 0.5, 0]
        accept["query"]["start_world"][0] = 10.8
        self.assertEqual(self.execute(accept)["error"]["code"], "stale_geometry_suggestion")
        self.fake_kernel.suggest.return_value["world_position"] = [1e9, 0.5, 0]
        accept["expected_world_position"] = [1e9 + 0.01, 0.5, 0]
        self.assertEqual(self.execute(accept)["error"]["code"], "stale_geometry_suggestion")

    def test_accept_schema_and_unsupported_kernel_fail_without_write(self):
        accept = self.execute()["result"]["accept_command"]
        for field in ("selection", "method", "query", "expected_source_fingerprint",
                      "expected_world_position", "expected_revision", "expected_scene_token"):
            invalid = dict(accept)
            del invalid[field]
            self.assertEqual(self.execute(invalid)["error"]["code"], "schema")
        for change in ({"extra": 1}, {"name": " "}, {"expected_world_position": [1, 2]},
                       {"landmark_id": "joint"}, {"position": [1, 2, 3]}):
            self.assertEqual(self.execute(dict(accept, **change))["error"]["code"], "schema")
        self.fake_kernel.suggest.return_value = {"status": "unsupported", "reason": "open_surface",
                                                "diagnostics": {}}
        self.assertEqual(self.execute(accept)["error"]["code"], "geometry_unsupported")

    def test_accept_keeps_revision_token_source_and_lock_guards(self):
        accept = self.execute()["result"]["accept_command"]
        for changes, code in (({"expected_revision": 99}, "stale_revision"),
                ({"expected_scene_token": "old"}, "stale_session"),
                ({"expected_source_fingerprint": "e" * 64}, "stale_source")):
            self.assertEqual(self.execute(dict(accept, **changes))["error"]["code"], code)
        self.assertEqual(self.fake_kernel.suggest.call_count, 1)
        self.obj.show_only_shape_key = True
        preview = self.execute()["result"]
        self.assertEqual(preview["reason"], "show_only_shape_key")
        self.assertNotIn("accept_command", preview)

    def test_guards_reject_before_reading_geometry(self):
        for changes, code in (({"expected_scene_token": "old"}, "stale_session"),
                ({"expected_revision": 99}, "stale_revision"),
                ({"expected_source_fingerprint": "e" * 64}, "stale_source"),
                ({"extra": 1}, "schema"), ({"role": "unknown"}, "schema")):
            command = self.command()
            command.update(changes)
            self.assertEqual(self.execute(command)["error"]["code"], code)
        for field in ("expected_revision", "expected_scene_token", "expected_source_fingerprint"):
            command = self.command()
            del command[field]
            self.assertFalse(self.execute(command)["ok"])
        self.fake_kernel.suggest.assert_not_called()
        self.mesh.calc_loop_triangles.assert_not_called()

    def test_explicit_selection_and_query_schema_is_strict(self):
        invalid = [dict(object_uuid=self.anchor, polygon_indices=indices) for indices in
            ([], [True], [-1], [2], [0, 0], list(range(4097)))]
        invalid += [{"object_uuid": "unknown", "polygon_indices": [0]},
            {"object_uuid": self.anchor, "polygon_indices": [0], "extra": 1}]
        for selection in invalid:
            command = self.command()
            command["selection"] = selection
            self.assertFalse(self.execute(command)["ok"], selection)
        for method, query in (("unknown", {}), ("ray_midpoint", {"start_world": [0, 0, 0]}),
                ("section_centroid", {"origin_world": [0, 0, 0], "normal_world": [0, 0, 1], "extra": 1})):
            command = self.command()
            command.update(method=method, query=query)
            self.assertEqual(self.execute(command)["error"]["code"], "schema")
        self.fake_kernel.suggest.assert_not_called()

    def test_deformed_or_non_body_source_is_explicitly_unsupported(self):
        self.obj.modifiers = [NS(show_viewport=True, type="ARMATURE")]
        result = self.execute()["result"]
        self.assertEqual(result["status"], "unsupported")
        self.assertNotIn("accept_command", result)
        self.obj.modifiers = []
        basis = NS(data=[NS(co=v.co) for v in self.mesh.vertices], value=0)
        self.mesh.shape_keys = NS(reference_key=basis,
            key_blocks=[basis, NS(value=0.4, mute=False)], use_relative=True)
        self.assertEqual(self.execute()["result"]["status"], "unsupported")
        self.fake_kernel.suggest.assert_not_called()

    def test_base_coordinates_with_inactive_keys_and_disabled_modifier(self):
        basis = NS(data=[NS(co=v.co) for v in self.mesh.vertices], value=0)
        self.mesh.shape_keys = NS(reference_key=basis,
            key_blocks=[basis, NS(value=0, mute=False)], use_relative=True)
        self.obj.modifiers = [NS(show_viewport=False, type="ARMATURE")]
        self.assertTrue(self.execute()["ok"])
        self.assertEqual(self.fake_kernel.suggest.call_args.args[0][0], [10, 0, 0])

    def test_absolute_shape_keys_and_oversized_regions_are_unsupported_before_triangulating(self):
        self.mesh.shape_keys = NS(use_relative=False)
        self.assertEqual(self.execute()["result"]["reason"], "absolute_shape_keys")
        self.mesh.shape_keys = None
        self.mesh.polygons[0].vertices = range(200003)
        result = self.execute()["result"]
        self.assertEqual(result["reason"], "selected_triangle_limit")
        self.assertNotIn("accept_command", result)
        self.mesh.calc_loop_triangles.assert_not_called()

    def test_locked_role_and_stale_source_preflight_fail_closed(self):
        self.point["role"] = "elbow.L"
        self.add()
        self.write({"landmarks": {"joint": dict(self.point, locked=True)}}, "landmark.lock")
        self.context.scene.rig_studio_profiles = core.dumps(self.store)
        self.assertEqual(self.execute()["error"]["code"], "landmark_locked")
        self.fake_kernel.suggest.assert_not_called()
        self.preflight_mock.side_effect = core.StudioError("stale_source", "Source changed")
        self.assertEqual(self.execute()["error"]["code"], "stale_source")

    def test_existing_role_accepts_move_and_non_body_is_rejected(self):
        self.point["role"] = "elbow.L"
        self.add()
        self.context.scene.rig_studio_profiles = core.dumps(self.store)
        accept = self.execute()["result"]["accept_command"]
        self.assertEqual(accept["command"], "landmark.accept_geometry")
        fake_math = ModuleType("mathutils")
        fake_math.Vector = list
        with patch.dict(sys.modules, {"mathutils": fake_math}):
            response = self.adapter.execute(accept, self.context)
        self.assertTrue(response["ok"], response)
        saved = core.read_store(self.context.scene.rig_studio_profiles)["characters"][self.id]
        self.assertEqual(set(saved["landmarks"]), {"joint"})
        self.assertEqual(saved["landmarks"]["joint"]["name"], "Elbow")
        profile = core.read_store(self.context.scene.rig_studio_profiles)
        profile["characters"][self.id]["settings"]["model"]["source"]["objects"][0]["role"] = "other"
        # Direct host call exercises membership without inventing an invalid model store.
        from rig_studio import geometry_suggestion_host
        with self.assertRaises(core.StudioError) as caught:
            geometry_suggestion_host.suggest(profile["characters"][self.id], self.command(), self.context)
        self.assertEqual(caught.exception.code, "source_invalid")


if __name__ == "__main__":
    unittest.main()
