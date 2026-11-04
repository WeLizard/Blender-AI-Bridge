"""Integrity versions exclude only exact transient fields; legacy recovery is SHA gated."""
import copy
import sys
import unittest
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import patch, Mock

from rig_studio import core, model, weights_candidate


def payload():
    return {"matrix": [1., 0., 0., 0.], "settings": {"hide_render": False, "hide_custom": 5},
            "props": {}, "weights": [[(0, 1.)]], "materials": [{"material": "Skin"}],
            "mesh": {"settings": {"total_vert_sel": 1, "custom": 3},
                "geometry": {"vertices": [[0., 0., 0.]], "edges": [],
                             "polygons": [{"select": True, "hide": False, "material_index": 0}]},
                "attributes": [{"name": ".select_vert", "type": "BOOLEAN", "domain": "POINT",
                                "data": [{"value": True}]},
                               {"name": "custom", "type": "FLOAT", "domain": "POINT", "data": [{"value": 1.}]}],
                "uv": [{"data": [{"vector": [0., 1.]}]}],
                "keys": {"coordinates": [[0., 0., 0.]]}}}


class WorkingIntegrity(unittest.TestCase):
    def setUp(self):
        self.obj, self.original = object(), object()
        self.uuids = {self.obj: "source"}
        self.base = payload()

    def fingerprint(self, value, version=2):
        with patch.object(weights_candidate, "_object_payload", side_effect=lambda obj: copy.deepcopy(value)):
            return model._working_content_fingerprint([self.obj], self.uuids, version)

    def selected_payload(self):
        changed = copy.deepcopy(self.base)
        changed["settings"]["hide_render"] = True
        changed["mesh"]["settings"]["total_vert_sel"] = 0
        changed["mesh"]["geometry"]["polygons"][0]["select"] = False
        changed["mesh"]["geometry"]["polygons"][0]["hide"] = True
        changed["mesh"]["attributes"][0]["data"][0]["value"] = False
        return changed

    def test_selection_and_visibility_only_are_transient_without_mutation(self):
        changed = self.selected_payload()
        before = copy.deepcopy(changed)
        self.assertEqual(self.fingerprint(self.base), self.fingerprint(changed))
        self.assertEqual(before, changed)
        self.assertNotEqual(self.fingerprint(self.base, 1), self.fingerprint(changed, 1))

    def test_selection_plus_authored_edit_is_never_ignored(self):
        mutations = [
            lambda p: p["mesh"]["geometry"]["vertices"][0].__setitem__(0, 5.),
            lambda p: p["mesh"]["uv"][0]["data"][0]["vector"].__setitem__(0, .5),
            lambda p: p["weights"][0].__setitem__(0, (0, .5)),
            lambda p: p["materials"][0].__setitem__("material", "Other"),
            lambda p: p["mesh"]["keys"]["coordinates"][0].__setitem__(0, 2.),
            lambda p: p["mesh"]["attributes"][1]["data"][0].__setitem__("value", 2.),
            lambda p: p["settings"].__setitem__("hide_custom", 6),
            lambda p: p["mesh"]["geometry"]["polygons"][0].__setitem__("material_index", 1),
        ]
        baseline = self.fingerprint(self.base)
        for mutate in mutations:
            changed = self.selected_payload()
            mutate(changed)
            self.assertNotEqual(baseline, self.fingerprint(changed))

    def recovery(self, changed, canonical=None):
        with patch.object(weights_candidate, "_object_payload", side_effect=lambda obj:
                copy.deepcopy(changed if obj is self.obj else canonical or self.base)), \
                patch.object(model, "_mesh_hashes", return_value=("topology", "positions", "matrix")):
            return model._legacy_selection_fingerprint([self.obj], [self.original], self.uuids)

    def test_legacy_recovery_requires_exact_original_sha(self):
        changed = self.selected_payload()
        # Historical hash already excluded object visibility.
        expected = self.fingerprint(self.base, 1)
        before = copy.deepcopy(changed)
        self.assertEqual(self.recovery(changed), expected)
        self.assertEqual(changed, before)
        changed["mesh"]["uv"][0]["data"][0]["vector"][0] = .2
        self.assertNotEqual(self.recovery(changed), expected)

    def test_legacy_recovery_does_not_replace_custom_attribute_with_reserved_name(self):
        changed = self.selected_payload()
        changed["mesh"]["attributes"][0]["type"] = "FLOAT"
        self.assertNotEqual(self.recovery(changed), self.fingerprint(self.base, 1))

    def test_legacy_recovery_checks_topology(self):
        with patch.object(model, "_mesh_hashes", side_effect=[("a",), ("b",)]):
            self.assertIsNone(model._legacy_selection_fingerprint([self.obj], [self.original], self.uuids))

    def test_legacy_refresh_guard_covers_empty_landmarks_with_space(self):
        profile = {"settings": {"model": {"version": 1}, "landmark_space": {}},
                   "landmarks": {}, "regions": {}}
        with patch.object(model, "_build_working") as build:
            with self.assertRaises(core.StudioError) as error:
                model.refreshed_model(profile, NS())
        self.assertEqual(error.exception.code, "legacy_guides")
        build.assert_not_called()

    def test_unit_refresh_with_guides_fails_before_scene_reads_or_build(self):
        profile = {"settings": {"model": {"version": 2, "source": {"unit_scale_m": 1.}},
                                "landmark_space": {}}, "landmarks": {}, "regions": {}}
        context = NS(scene=NS(unit_settings=NS(scale_length=.01)))
        with patch.object(model, "_build_working") as build, patch.object(model, "_uuid_map") as read:
            with self.assertRaises(core.StudioError) as error:
                model.refreshed_model(profile, context)
        self.assertEqual(error.exception.code, "landmark_space")
        build.assert_not_called()
        read.assert_not_called()

    def test_commit_hides_render_and_rollback_restores_flags_once(self):
        class Obj(dict):
            __hash__ = object.__hash__
            hide_viewport = False
            hide_render = False
            hide_select = False
            hidden = False
            def hide_get(self): return self.hidden
            def hide_set(self, value): self.hidden = value
        source, old = Obj(), Obj({model.WORKING_OWNER_TAG: "owner"})
        context = NS()
        txn = {"sources": [source], "old_working": [old], "working": [],
               "visibility": model._visibility_snapshot([source, old], context)}
        model.commit_registration(txn)
        self.assertTrue(source.hide_render)
        self.assertTrue(old.hide_render)
        with patch.object(model, "_remove_working") as remove:
            model.rollback_registration(txn)
            model.rollback_registration(txn)
        self.assertFalse(source.hide_render)
        self.assertFalse(old.hide_render)
        self.assertEqual(old[model.WORKING_OWNER_TAG], "owner")
        remove.assert_called_once()


if __name__ == "__main__":
    unittest.main()
