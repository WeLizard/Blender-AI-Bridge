"""Texture-alignment core on surfaces with a known answer (numpy only, no Blender)."""
import importlib
import sys
import types
import unittest
from pathlib import Path

try:
    import numpy as np
except ImportError:  # the portable runner may have no numpy; Blender always does
    np = None

TESTS = Path(__file__).resolve().parent
TOOLS = TESTS.parent / "addon/blender_ai_bridge/tools"


@unittest.skipIf(np is None, "numpy is not installed")
class TextureAlignmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        package = types.ModuleType("texture_alignment_fixture_package")
        package.__path__ = [str(TOOLS)]
        sys.modules[package.__name__] = package
        cls.core = importlib.import_module(package.__name__ + ".texture_alignment_core")
        cls.views = importlib.import_module(package.__name__ + ".texture_alignment_views")
        sys.path.insert(0, str(TESTS))
        cls.fixtures = importlib.import_module("texture_alignment_fixtures")
        cls.results = {}
        for name, fixture, options, expected in cls.fixtures.cases():
            result = cls.core.analyse(fixture["co"], fixture["tri"], fixture["tri_poly"], fixture["tri_uv"], fixture["image"], options)
            cls.results[name] = (fixture, result, expected)

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(str(TESTS))
        for name in [name for name in sys.modules if name.startswith("texture_alignment_fixture_package")]:
            del sys.modules[name]

    def errors(self, fixture, item):
        strip, measure = item["strip"], item["measure"]
        sign = 1.0 if float(strip.plus_direction @ fixture["across_axis"]) > 0 else -1.0
        return sign * measure["offset"] - fixture["truth"](strip.origin[measure["rows"]])

    def test_every_control_is_found_or_left_alone(self):
        for name, (fixture, result, expected) in self.results.items():
            with self.subTest(name):
                if expected is None:
                    self.assertEqual(result["findings"], [], "a line was reported where the texture has none beside a form line")
                    continue
                self.assertEqual(len(result["findings"]), 1)
                item = result["findings"][0]
                self.assertTrue(item["seed"])
                self.assertGreaterEqual(item["measure"]["form_fraction"], 0.9, "the texture line must be followed along the whole form line")
                error = self.errors(fixture, item)
                self.assertLessEqual(abs(float(error.mean())), expected["mean"])
                self.assertLessEqual(float(np.abs(error).max()), expected["worst"])
                self.assertEqual(item["track"].kind, expected.get("kind", "boundary"))

    def test_form_lines(self):
        def rails(name):
            return self.results[name][1]["rails"]

        self.assertEqual(rails("round tube with a painted ring"), [], "facets of a round tube are not form lines")
        self.assertEqual(rails("flat sheet with random diagonals"), [], "diagonals of flat quads are not form lines")
        cuff = rails("cuff, one texture everywhere")
        self.assertEqual(sorted((rail.describe()["kind"], rail.closed) for rail in cuff), [("ridge", True), ("valley", True)])
        described = [rails(f"soft fold of 8 small creases, diagonals {d}")[0].describe() for d in ("fixed", "other", "random")]
        for one in described:
            self.assertEqual(len(rails("soft fold of 8 small creases, diagonals random")), 1)
            self.assertAlmostEqual(one["length"], 0.12, places=6)
            self.assertAlmostEqual(one["band_width"], 0.007, places=4)
            self.assertAlmostEqual(abs(one["middle_offset"]), 0.0005, places=5)
            self.assertAlmostEqual(one["angle_degrees"]["median"], 40.0, places=3)

    def test_the_same_fold_is_measured_the_same_whatever_the_triangulation(self):
        offsets = [self.results[f"soft fold of 8 small creases, diagonals {d}"][1]["findings"][0]["measure"]["median"] for d in ("fixed", "other", "random")]
        self.assertLess(max(offsets) - min(offsets), 1e-4)
        self.assertAlmostEqual(abs(offsets[0]), 0.003, delta=3e-4)

    def test_report_names_relation_and_mesh_address(self):
        fixture, result, _ = self.results["cuff, rib ends 0 to 4 mm past the edge"]
        summary = self.core.summarise(result)
        finding = summary["findings"][0]
        self.assertEqual(finding["relation"], "meets_and_departs")
        self.assertEqual({segment["state"] for segment in finding["segments"]} - {"coincident", "texture_toward_plus", "texture_toward_minus"}, set())
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["form_lines"]["by_state"], {"texture_line_found": 1, "texture_line_nearer_another_form_line": 1})
        arc_total = fixture["arc"][-1]
        for station in finding["stations"]:
            triangle = fixture["tri"][station["triangle"]]
            rebuilt = (fixture["co"][triangle] * np.array(station["barycentric"])[:, None]).sum(axis=0)
            self.assertLess(float(np.linalg.norm(rebuilt - station["texture_point"])), 2e-4, "the address must rebuild the reported point")
            self.assertEqual(station["polygon"], int(fixture["tri_poly"][station["triangle"]]))
            painted = fixture["form_arc"] + fixture["truth"](np.array(station["texture_point"]))
            self.assertLess(abs(station["uv"][1] * arc_total - painted), 7e-4, "the reported UV must lie on the painted boundary")
        self.assertEqual(self.core.summarise(self.results["cuff, rib ends on the edge"][1])["findings"][0]["relation"], "coincident")
        self.assertEqual(self.core.summarise(self.results["sharp fold, paint 7.4 mm away"][1])["findings"][0]["relation"], "parallel_offset")
        empty = self.core.summarise(self.results["sharp fold, one texture everywhere"][1])
        self.assertEqual((empty["findings"], empty["form_lines"]["by_state"]), ([], {"no_texture_line_in_corridor": 1}))

    def test_region_and_chosen_lines(self):
        fixture, result, _ = self.results["cuff, rib ends 0 to 4 mm past the edge"]
        arguments = (fixture["co"], fixture["tri"], fixture["tri_poly"], fixture["tri_uv"], fixture["image"])
        found = result["findings"][0]["rail"].index
        only = self.core.analyse(*arguments, rail_filter=lambda rail: rail.index == found)
        self.assertEqual([rail.index for rail in only["rails"] if rail.strip is not None], [found])
        self.assertEqual([item["rail"].index for item in only["findings"]], [found])
        # Choosing the other edge of the bevel must not hand it the rib's boundary: the boundary
        # still belongs to the nearer edge, and the chosen one is reported beside it.
        other = self.core.analyse(*arguments, rail_filter=lambda rail: rail.index != found)
        self.assertEqual([item["rail"].index for item in other["findings"]], [found])
        beside = [pair["rail"].index for pair in other["findings"][0]["alternates"]]
        self.assertEqual(len(beside), 1)
        self.assertNotEqual(beside[0], found)
        states = {line["index"]: line["state"] for line in self.core.summarise(other)["form_lines"]["listed"]}
        self.assertEqual(states, {found: "texture_line_found", beside[0]: "texture_line_nearer_another_form_line"})
        none = self.core.analyse(*arguments, rail_filter=lambda rail: False)
        self.assertEqual(none["findings"], [])
        self.assertEqual(self.core.summarise(none)["form_lines"]["by_state"], {"not_chosen": 2})
        self.assertTrue(self.core.summarise(none)["complete"])
        sleeve = fixture["co"][fixture["tri"]].mean(axis=1)[:, 0] > 0.05  # faces far from the cuff edge
        self.assertEqual(self.core.analyse(*arguments, triangle_mask=sleeve)["rails"], [])

    def test_time_limit_reports_what_was_left(self):
        fixture, _, _ = self.results["cuff, rib ends 0 to 4 mm past the edge"]
        result = self.core.analyse(fixture["co"], fixture["tri"], fixture["tri_poly"], fixture["tri_uv"], fixture["image"], clock=lambda: 1.0, deadline=0.0)
        summary = self.core.summarise(result)
        self.assertTrue(summary["stopped_by_time_limit"])
        self.assertFalse(summary["complete"])
        self.assertEqual(summary["form_lines"]["by_state"], {"not_examined": 2})

    def test_faces_without_a_picture_are_not_compared(self):
        fixture, _, _ = self.results["sharp fold, paint on it"]
        none = np.full(len(fixture["tri"]), -1)
        result = self.core.analyse(fixture["co"], fixture["tri"], fixture["tri_poly"], fixture["tri_uv"], [fixture["image"]], tri_image=none)
        self.assertEqual(result["findings"], [])
        both = self.core.analyse(fixture["co"], fixture["tri"], fixture["tri_poly"], fixture["tri_uv"], [fixture["image"]], tri_image=np.zeros(len(fixture["tri"]), dtype=int))
        self.assertEqual(len(both["findings"]), 1)

    def test_pictures_show_both_lines(self):
        yellow, red = np.array(self.views.FORM_COLOR), np.array(self.views.TEXTURE_COLOR)
        fixture, result, _ = self.results["cuff, rib ends 0 to 4 mm past the edge"]
        item = result["findings"][0]
        strip, scale = self.views.strip_picture(item)
        self.assertEqual(strip.dtype, np.uint8)
        self.assertEqual(scale["plus_side"], "top")
        form_rows = np.flatnonzero((strip == yellow).all(axis=2).any(axis=1))
        texture_rows = np.flatnonzero((strip == red).all(axis=2).any(axis=1))
        self.assertLessEqual(form_rows.max() - form_rows.min(), 6, "the form line is straight in its own strip")
        measured = (texture_rows.max() - texture_rows.min()) * scale["across_per_pixel"]
        self.assertAlmostEqual(measured, 0.004, delta=0.0008)
        surface, about = self.views.surface_picture(result, item, fixture["image"])
        self.assertTrue((surface == yellow).all(axis=2).any() and (surface == red).all(axis=2).any())
        self.assertGreater(about["view_width"], 0)
        overview, _ = self.views.overview_picture(result, [item], fixture["image"])
        self.assertEqual(overview.shape[1], 2 * overview.shape[0])
        self.assertTrue((overview == red).all(axis=2).any())


if __name__ == "__main__":
    unittest.main()
