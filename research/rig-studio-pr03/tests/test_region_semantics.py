"""Semantic ring stations and directed intervals remain profile-only data."""
import copy
import unittest
import uuid
from unittest.mock import patch

from rig_studio import core, model, region_semantics
from test_landmarks import LandmarkFixture


class RegionSemanticsTests(LandmarkFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.context = object()
        self.model_patch = patch.object(model, "current_model", return_value=self.source)
        self.model_patch.start()
        self.addCleanup(self.model_patch.stop)
        self.guide_ids = [str(uuid.uuid4()) for _ in range(3)]
        guides = {}
        for index, guide_id in enumerate(self.guide_ids):
            guides[guide_id] = {"id": guide_id, "type": "ring_guide", "version": 1,
                "source": {"object_uuid": self.anchor, "fingerprint": "d" * 64},
                "polygon_indices": [index], "axis_origin": [0.0, 0.0, float(index)],
                "axis_direction": [0.0, 0.0, 1.0],
                "boundaries": [[0.0, 0.0, float(index)], [0.0, 0.0, float(index + 1)]],
                "provenance": "selected_annular_patch_centroid_axis",
                "anatomical_validity": "unverified"}
        self.write({"regions": guides})

    def station(self, index, name=None, role=None):
        guide_id = self.guide_ids[index]
        command = {"command": "region.assign_station", "character_id": self.id,
            "expected_revision": self.profile["revision"], "expected_scene_token": "token",
            "expected_source_fingerprint": "d" * 64, "guide_id": guide_id,
            "expected_guide_fingerprint": region_semantics.fingerprint(self.profile["regions"][guide_id]),
            "station_id": None, "name": name or f"Station {index}",
            "semantic_role": role or f"user.role.{index}"}
        mutation = region_semantics.assign_station(self.profile, command, self.context)
        mutation.pop("expected_scene_token")
        self.store, result = core.apply(self.store, mutation)
        self.assertTrue(result["ok"], result)
        return next(key for key, row in self.profile["regions"].items()
                    if row.get("type") == "ring_station" and row["region_ids"] == [guide_id])

    def preview(self, first, second, name="Limb interval"):
        return region_semantics.preview_interval(self.profile, {
            "command": "region.preview_interval", "character_id": self.id,
            "expected_revision": self.profile["revision"], "expected_scene_token": "token",
            "expected_source_fingerprint": "d" * 64, "from_station_id": first,
            "to_station_id": second, "name": name}, self.context)

    def accept(self, preview):
        mutation = region_semantics.accept_interval(self.profile, preview["accept_command"], self.context)
        mutation.pop("expected_scene_token")
        self.store, result = core.apply(self.store, mutation)
        self.assertTrue(result["ok"], result)

    def test_three_stations_two_directed_intervals_roundtrip(self):
        ids = [self.station(i) for i in range(3)]
        forward = self.preview(ids[0], ids[1], "Shoulder to elbow")
        self.assertEqual(forward["distance_world"], 1.0)
        self.accept(forward)
        backward = self.preview(ids[2], ids[1], "Wrist to elbow")
        self.accept(backward)
        intervals = [row for row in self.profile["regions"].values() if row["type"] == "ring_interval"]
        self.assertEqual([row["region_ids"] for row in intervals], [[ids[0], ids[1]], [ids[2], ids[1]]])
        self.assertTrue(core.validate_store(core.loads(core.dumps(self.store))))
        observed = region_semantics.inspect(self.profile, self.context)
        self.assertEqual(len(observed["stations"]), 3)
        self.assertEqual(len(observed["intervals"]), 2)
        self.assertFalse(observed["weights_assigned"])

    def test_preview_and_accept_reject_changed_records_without_profile_write(self):
        first, second = self.station(0), self.station(1)
        preview = self.preview(first, second)
        before = copy.deepcopy(self.store)
        changed = copy.deepcopy(preview["accept_command"])
        changed["expected_records_fingerprint"] = "0" * 64
        with self.assertRaises(core.StudioError) as raised:
            region_semantics.accept_interval(self.profile, changed, self.context)
        self.assertEqual(raised.exception.code, "stale_region")
        self.assertEqual(self.store, before)

    def test_duplicate_directed_interval_refused_but_reverse_is_distinct(self):
        first, second = self.station(0), self.station(1)
        forward = self.preview(first, second)
        self.accept(forward)
        before = copy.deepcopy(self.store)
        with self.assertRaises(core.StudioError) as raised:
            region_semantics.accept_interval(self.profile, self.preview(first, second)["accept_command"], self.context)
        self.assertEqual(raised.exception.code, "duplicate_region")
        self.assertEqual(self.store, before)
        self.accept(self.preview(second, first))
        self.assertEqual(sum(row["type"] == "ring_interval" for row in self.profile["regions"].values()), 2)

    def test_same_station_and_stale_working_refuse_preview(self):
        station = self.station(0)
        other = self.station(1)
        with self.assertRaises(core.StudioError) as raised:
            self.preview(station, station)
        self.assertEqual(raised.exception.code, "region_invalid")
        with patch.object(model, "current_model", side_effect=core.StudioError("stale_working", "edited")):
            with self.assertRaises(core.StudioError) as raised:
                self.preview(station, other)
        self.assertEqual(raised.exception.code, "stale_working")

    def test_core_rejects_invalid_imported_semantics(self):
        station = self.station(0)
        profile = copy.deepcopy(self.profile)
        profile["regions"][station]["version"] = 2
        with self.assertRaises(core.StudioError) as raised:
            core.validate_profile(profile)
        self.assertEqual(raised.exception.code, "region_version")
        profile = copy.deepcopy(self.profile)
        profile["regions"][station]["region_ids"] = ["missing"]
        with self.assertRaises(core.StudioError) as raised:
            core.validate_profile(profile)
        self.assertEqual(raised.exception.code, "dangling_ref")
        profile = copy.deepcopy(self.profile)
        profile["regions"][self.guide_ids[0]]["source"]["fingerprint"] = "e" * 64
        core.validate_profile(profile)
        with self.assertRaises(core.StudioError) as raised:
            region_semantics._station(profile, station)
        self.assertEqual(raised.exception.code, "stale_source")

    def test_guide_version_and_cross_object_are_rejected(self):
        first = self.station(0)
        second = self.station(1)
        profile = copy.deepcopy(self.profile)
        profile["regions"][self.guide_ids[1]]["version"] = 2
        with self.assertRaises(core.StudioError) as raised:
            region_semantics.preview_interval(profile, {
                "command": "region.preview_interval", "character_id": self.id,
                "expected_revision": profile["revision"], "expected_scene_token": "token",
                "expected_source_fingerprint": "d" * 64, "from_station_id": first,
                "to_station_id": second, "name": "Invalid"}, self.context)
        self.assertEqual(raised.exception.code, "region_version")
        profile["regions"][self.guide_ids[1]]["version"] = 1
        profile["regions"][self.guide_ids[1]]["source"]["object_uuid"] = str(uuid.uuid4())
        core.validate_profile(profile)
        with self.assertRaises(core.StudioError) as raised:
            region_semantics._station(profile, second)
        self.assertEqual(raised.exception.code, "source_invalid")

    def test_invalid_command_ids_are_schema_errors(self):
        with self.assertRaises(core.StudioError) as raised:
            region_semantics._guide(self.profile, [])
        self.assertEqual(raised.exception.code, "schema")
        with self.assertRaises(core.StudioError) as raised:
            region_semantics._station(self.profile, [])
        self.assertEqual(raised.exception.code, "schema")

    def test_stale_saved_guide_remains_structurally_readable(self):
        station = self.station(0)
        profile = copy.deepcopy(self.profile)
        profile["settings"]["model"]["source"]["fingerprint"] = "e" * 64
        core.validate_profile(profile)
        with self.assertRaises(core.StudioError) as raised:
            region_semantics._station(profile, station)
        self.assertEqual(raised.exception.code, "stale_source")
        observed = region_semantics.inspect(profile, self.context)
        self.assertEqual(observed["stations"][0]["status"], "stale_source")
        self.assertIsNone(observed["stations"][0]["world_position"])

    def test_core_rejects_duplicate_or_zero_length_interval(self):
        first, second = self.station(0), self.station(1)
        self.accept(self.preview(first, second))
        profile = copy.deepcopy(self.profile)
        original = next(row for row in profile["regions"].values() if row["type"] == "ring_interval")
        duplicate = copy.deepcopy(original)
        duplicate["id"] = str(uuid.uuid4())
        profile["regions"][duplicate["id"]] = duplicate
        with self.assertRaises(core.StudioError) as raised:
            core.validate_profile(profile)
        self.assertEqual(raised.exception.code, "duplicate_region")
        profile = copy.deepcopy(self.profile)
        profile["regions"][self.guide_ids[1]]["axis_origin"] = [0.0, 0.0, 0.0]
        with self.assertRaises(core.StudioError) as raised:
            core.validate_profile(profile)
        self.assertEqual(raised.exception.code, "region_invalid")


if __name__ == "__main__":
    unittest.main()
