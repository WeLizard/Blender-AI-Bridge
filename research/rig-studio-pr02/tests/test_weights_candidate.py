"""Numeric weight contracts independent of Blender; host transactions use smoke."""
import copy
import math
import unittest
import sys
from types import SimpleNamespace
from unittest.mock import patch

from rig_studio import core, weights_candidate as weights


class WeightContracts(unittest.TestCase):
    def test_schema3_selects_semantic_plan_among_multiple_roots_after_revision_change(self):
        class Root(dict):
            __hash__ = object.__hash__
        def root(owner, dependency):
            result = {"weights_id": owner, "source_revision": 2,
                      "plan_fingerprint": "a" * 64, "dependency_fingerprint": dependency}
            return Root({weights.OWNER: owner, "rig_studio_character_id": "character",
                weights.MANIFEST: core.dumps({"schema_version": 3, "plan": "a" * 64,
                    "dependency_fingerprint": dependency, "resources": {}, "result": result})})
        first, other = root("first", "b" * 64), root("other", "c" * 64)
        collections = [first, other]
        data = SimpleNamespace(**{kind: collections if kind == "collections" else [] for kind in weights.GROUPS})
        context = SimpleNamespace(scene=SimpleNamespace(collection=SimpleNamespace(children=collections)))
        plan = {"plan_fingerprint": "d" * 64, "dependency_fingerprint": "b" * 64, "source_revision": 3}
        before = first[weights.MANIFEST]
        with patch.dict(sys.modules, {"bpy": SimpleNamespace(data=data)}), patch.object(
                weights, "_manifest", return_value={}):
            result = weights.inspect(context, {"id": "character"}, plan)
            self.assertEqual(result["weights_id"], "first")
            self.assertEqual(result["source_revision"], 2)
            self.assertEqual(result["current_profile_revision"], 3)
            self.assertEqual(first[weights.MANIFEST], before)
            self.assertFalse(weights.inspect(context, {"id": "character"}, {
                **plan, "dependency_fingerprint": "e" * 64})["exists"])
            legacy = core.loads(other[weights.MANIFEST])
            del legacy["schema_version"]
            other[weights.MANIFEST] = core.dumps(legacy)
            with self.assertRaises(core.StudioError) as error:
                weights.inspect(context, {"id": "character"}, plan)
            self.assertEqual(error.exception.code, "weights_incompatible")

    def test_semantic_dependency_is_stable_across_revision_only_changes(self):
        evidence = {"fit_dependency_fingerprint": "a" * 64,
                    "source_hashes": {"source": "b" * 64}, "top_k": 4}
        dependency, request = weights._fingerprints(evidence, 3)
        fresh_dependency, fresh_request = weights._fingerprints(evidence, 4)
        self.assertEqual(dependency, fresh_dependency)
        self.assertNotEqual(request, fresh_request)
        for field, value in (("top_k", 3), ("fit_dependency_fingerprint", "c" * 64),
                             ("source_hashes", {"source": "d" * 64})):
            self.assertNotEqual(dependency, weights._fingerprints({**evidence, field: value}, 3)[0])

    def test_top_k_stable_ties_normalizes_without_mutating_input(self):
        rows = [[(2, .4), (0, .4), (1, .2)], [(1, 2), (0, 2)]]
        saved = copy.deepcopy(rows)
        final, raw, qa = weights.normalize_rows(rows, 3, 2)
        self.assertEqual(final, [[(0, .5), (2, .5)], [(0, .5), (1, .5)]])
        self.assertEqual(raw["max_influences"], 3)
        self.assertEqual(qa["max_influences"], 2)
        self.assertEqual(qa["cleanup"]["pruned_vertices"], 1)
        self.assertAlmostEqual(qa["cleanup"]["removed_weight_mass"], .2)
        self.assertAlmostEqual(qa["cleanup"]["max_removed_fraction"], .2)
        self.assertEqual(qa["cleanup"]["changed_vertices"], 2)
        self.assertTrue(qa["passed"])
        self.assertEqual(rows, saved)

    def test_zero_nonfinite_negative_duplicate_and_invalid_bone_rejected(self):
        for row in ([], [(0, 0)], [(0, math.nan)], [(0, math.inf)],
                    [(0, -.1)], [(0, .5), (0, .5)], [(3, 1)]):
            with self.subTest(row=row), self.assertRaises(core.StudioError):
                weights.normalize_rows([row], 3, 2)

    def test_limits_strict_and_tiny_positive_weights_are_preserved(self):
        for count in (0, True, 9, 1.2):
            with self.assertRaises(core.StudioError):
                weights.normalize_rows([[(0, 1)]], 1, count)
        final, _, qa = weights.normalize_rows([[(0, 1e-30)]], 1, 1)
        self.assertEqual(final, [[(0, 1.0)]])
        self.assertTrue(qa["passed"])

    def test_domains_are_explicit_complete_body_only_and_canonical(self):
        sources = [{"uuid": "b", "role": "body"}, {"uuid": "a", "role": "body"},
                   {"uuid": "c", "role": "other"}]
        domains = [{"source_uuid": key, "domain": "body", "scope": "OBJECT"}
                   for key in ("b", "a")]
        self.assertEqual([r["source_uuid"] for r in weights.validate_domains(sources, domains)],
                         ["a", "b"])
        for bad in (None, [], domains[:1], domains + [domains[0]],
                    [dict(domains[0], scope="VERTICES"), domains[1]],
                    [dict(domains[0], source_uuid="c"), domains[1]],
                    [dict(domains[0], extra=True), domains[1]]):
            with self.subTest(bad=bad), self.assertRaises(core.StudioError):
                weights.validate_domains(sources, bad)


if __name__ == "__main__":
    unittest.main()
