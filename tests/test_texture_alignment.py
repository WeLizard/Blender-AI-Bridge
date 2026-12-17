"""Texture-alignment core on surfaces with a known answer (numpy only, no Blender)."""
import importlib
import json
import math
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
PACKAGE = "texture_alignment_fixture_package"


class Loaded(unittest.TestCase):
    """The numpy modules of the tool, imported without Blender, and the surfaces with a known answer."""

    @classmethod
    def setUpClass(cls):
        package = types.ModuleType(PACKAGE)
        package.__path__ = [str(TOOLS)]
        sys.modules[PACKAGE] = package
        cls.core = importlib.import_module(PACKAGE + ".texture_alignment_core")
        cls.details = importlib.import_module(PACKAGE + ".texture_alignment_details")
        cls.views = importlib.import_module(PACKAGE + ".texture_alignment_views")
        sys.path.insert(0, str(TESTS))
        cls.fixtures = importlib.import_module("texture_alignment_fixtures")

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(str(TESTS))
        for name in [name for name in sys.modules if name.startswith(PACKAGE)]:
            del sys.modules[name]


@unittest.skipIf(np is None, "numpy is not installed")
class TextureAlignmentTests(Loaded):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.results = {}
        for name, fixture, options, expected in cls.fixtures.cases():
            result = cls.core.analyse(fixture["co"], fixture["tri"], fixture["tri_poly"], fixture["tri_uv"], fixture["image"], options)
            cls.results[name] = (fixture, result, expected)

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


@unittest.skipIf(np is None, "numpy is not installed")
class TextureDetailTests(Loaded):
    """Raised, sunk and painted details drawn at known places: each must be named, measured and nothing added."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.results = {}
        for name, fixture, expected in cls.fixtures.detail_cases():
            cls.results[name] = (fixture, cls.scan(fixture), expected)

    @classmethod
    def scan(cls, fixture, **more):
        return cls.details.analyse(fixture["co"], fixture["tri"], fixture["tri_poly"], fixture["tri_uv"], fixture["image"], **more)

    @staticmethod
    def place_of(item):
        return np.asarray(item.get("relief", item.get("paint"))["point"])

    def drawn(self, fixture, result, expected):
        """Every expected detail with the one found at its place."""
        found = result["details"]
        self.assertEqual(len(found), len(expected), [self.details.class_name(item) for item in found])
        pairs = []
        for wanted in expected:
            distance = [float(np.linalg.norm(self.place_of(item) - fixture["place"](*wanted["at"]))) for item in found]
            self.assertLess(min(distance), 0.0025, f"nothing was found at {wanted['at']}")
            pairs.append((wanted, found[int(np.argmin(distance))]))
        self.assertEqual(len({id(item) for _, item in pairs}), len(pairs), "one found detail answered for two drawn ones")
        return pairs

    def test_every_drawn_detail_is_found_and_nothing_else(self):
        for name, (fixture, result, expected) in self.results.items():
            for wanted, item in self.drawn(fixture, result, expected):
                with self.subTest(name, at=wanted["at"]):
                    self.assertEqual(item["class"], wanted["class"])
                    if "reading" in wanted:
                        self.assertEqual(item["reading"], wanted["reading"])
                    if "relief" in item:
                        self.assertEqual("sunk" if item["relief"]["sign"] < 0 else "raised", wanted.get("kind", "raised"))
                    if "relation" not in wanted:
                        continue
                    self.assertEqual(item["relation"], wanted["relation"])
                    at, shift = np.array(wanted["at"]), np.array(wanted["shift"])
                    truth = fixture["place"](*(at + shift)) - fixture["place"](*at)
                    self.assertLess(float(np.linalg.norm(np.array(item["pair"]["vector"]) - truth)), 0.0003, "the shift must be measured to 0.3 mm")
            self.assertFalse(result["timed_out"])

    def test_shade_is_told_from_paint_and_from_a_shadow_that_has_a_cause(self):
        fixture, result, expected = self.results["flat panel with eight details"]
        by_reading = {item["reading"]: item for _, item in self.drawn(fixture, result, expected) if item["class"] == "paint_only"}
        shade, patch = by_reading["shade_without_cause_in_form"], by_reading["patch_without_relief"]
        self.assertEqual((shade["paint"]["kind"], shade["edge"], shade["form"]["cause"]), ("shade", "soft", "none"))
        self.assertEqual((patch["paint"]["kind"], patch["edge"]), ("colour", "sharp"))
        self.assertLess(patch["paint"]["brightness_ratio"], 0.25, "a patch this dark is paint, whatever its hue")
        self.assertLess(shade["form"]["height_under_paint"], shade["limit_height"])
        beside = self.results["soft shade beside a hem"][1]["details"][0]
        self.assertEqual(beside["form"]["cause"], "step_beside")
        self.assertAlmostEqual(beside["form"]["step_beside"], 0.002, delta=0.0012)
        self.assertEqual(self.details.colour_kind((0.02, 0.02, 0.02), (0.6, 0.6, 0.6))[0], "colour")
        self.assertEqual(self.details.colour_kind((0.45, 0.45, 0.45), (0.6, 0.6, 0.6))[0], "shade")
        self.assertEqual(self.details.colour_kind((0.6, 0.3, 0.3), (0.6, 0.6, 0.6))[0], "colour")

    def test_report_gives_sizes_and_mesh_addresses(self):
        fixture, result, expected = self.results["flat panel with eight details"]
        summary = self.details.summarise(result, max_details=40)
        json.dumps(summary)  # numbers and lists only
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["count"], 8)
        self.assertEqual(summary["by_class"], {"relief_with_paint_shifted": 2, "relief_with_paint_in_place": 3, "relief_only": 1,
                                               "paint_only_shade_without_cause_in_form": 1, "paint_only_patch_without_relief": 1})
        self.assertEqual([item["id"] for item in summary["listed"]], list(range(8)))
        self.assertEqual([item.get("relation") for item in summary["listed"][:2]], ["shifted", "shifted"], "what is out of place is listed first")
        self.assertGreater(summary["searched"]["surface_seen_square_on"], 0.95)
        self.assertEqual(self.details.summarise(result, max_details=3)["count"], 8)
        self.assertEqual(len(self.details.summarise(result, max_details=3)["listed"]), 3)
        size = 0.2
        for record in summary["listed"]:
            for part in ("relief", "paint"):
                if part not in record:
                    continue
                at = record[part]["at"]
                rebuilt = (fixture["co"][fixture["tri"][at["triangle"]]] * np.array(at["barycentric"])[:, None]).sum(axis=0)
                self.assertLess(float(np.linalg.norm(rebuilt - at["point"])), 3e-4, "the address must rebuild the reported point")
                self.assertEqual(at["polygon"], int(fixture["tri_poly"][at["triangle"]]))
                self.assertLess(float(np.linalg.norm(np.array(at["uv"]) * size - np.array(at["point"])[:2])), 3e-4, "the UV must be that of the point")
        button = next(record for record in summary["listed"] if record.get("relation") == "shifted" and record["paint"]["colour"] != record["paint"]["colour_around"]
                      and abs(record["shift"]["distance"] - math.hypot(0.002, 0.001)) < 0.0003)
        self.assertEqual(button["relief"]["kind"], "raised")
        self.assertAlmostEqual(button["relief"]["height"], 0.0015, delta=0.0002)
        self.assertAlmostEqual(button["relief"]["width"], 0.007, delta=0.001)
        self.assertAlmostEqual(button["paint"]["width"], 0.007, delta=0.001)
        self.assertGreater(button["shift"]["distance"], button["shift"]["tolerance"])
        self.assertLess(button["overlap"]["overlap"], 0.7)
        self.assertGreater(button["overlap"]["overlap_when_moved_back"], 0.8)

    def test_region_and_time_limit(self):
        fixture, _, expected = self.results["flat panel with eight details"]
        first_row = fixture["co"][fixture["tri"]].mean(axis=1)[:, 1] < 0.07
        inside = self.scan(fixture, triangle_mask=first_row)
        self.drawn(fixture, inside, [wanted for wanted in expected if wanted["at"][1] < 0.07])
        stopped = self.scan(fixture, clock=lambda: 1.0, deadline=0.0)
        self.assertTrue(stopped["timed_out"])
        self.assertEqual(stopped["details"], [])
        self.assertFalse(self.details.summarise(stopped)["complete"])

    def test_corners_of_a_coarse_mesh_stripes_and_stitches_are_not_details(self):
        cuff, cuff_arc = self.fixtures.cuff_profile()
        fold, fold_arc = self.fixtures.bend_profile(0.04, 0.04, 35.0)
        for name, fixture in (("a cuff of 13 flat sides with a rib", self.fixtures.tube(cuff, cuff_arc, self.fixtures.wave(0.004), "rib")),
                              ("a stitch beside a fold", self.fixtures.panel(fold, fold_arc, self.fixtures.constant(0.002), "stitch"))):
            with self.subTest(name):
                self.assertEqual([self.details.class_name(item) for item in self.scan(fixture)["details"]], [])

    def test_faces_without_a_picture_show_relief_only(self):
        fixture, _, expected = self.results["the same details on a bent panel"]
        result = self.details.analyse(fixture["co"], fixture["tri"], fixture["tri_poly"], fixture["tri_uv"], [fixture["image"]],
                                      tri_image=np.full(len(fixture["tri"]), -1))
        self.assertEqual({item["class"] for item in result["details"]}, {"relief_only"})
        self.assertEqual(len(result["details"]), len(expected))

    def test_pictures_show_both_outlines(self):
        yellow, red = np.array(self.views.FORM_COLOR), np.array(self.views.TEXTURE_COLOR)
        fixture, result, expected = self.results["flat panel with eight details"]
        shifted = result["details"][0]
        picture, about = self.views.detail_picture(shifted)
        self.assertEqual(picture.dtype, np.uint8)
        half = (picture.shape[1] - 6) // 2
        for panel in (picture[:, :half], picture[:, half + 6:]):
            relief = np.argwhere((panel == yellow).all(axis=2))
            paint = np.argwhere((panel == red).all(axis=2))
            self.assertTrue(len(relief) and len(paint), "each panel shows both outlines")
            apart = float(np.linalg.norm(paint.mean(axis=0) - relief.mean(axis=0))) * about["per_pixel"]
            self.assertAlmostEqual(apart, shifted["pair"]["distance"], delta=0.0006, msg="the outlines are drawn as far apart as was measured")
        self.assertAlmostEqual(about["view_width"], 4 * max(shifted["relief"]["length"], shifted["paint"]["length"]), delta=0.02)
        marks = [(self.place_of(item), number) for number, item in enumerate(result["details"])]
        lines = {"topology": result["topology"], "tri_uv": result["tri_uv"]}
        overview, about = self.views.overview_picture(lines, [], fixture["image"], marks=marks)
        self.assertEqual(about["labels"], "detail id")
        self.assertTrue((overview == red).all(axis=2).any() and (overview == yellow).all(axis=2).any())


if __name__ == "__main__":
    unittest.main()
