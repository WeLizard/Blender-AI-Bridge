"""Analytic geometry fixtures for read-only joint-center suggestions."""
import copy
import math
import unittest

from rig_studio import geometry_suggestion as geometry


def prism(polygon, caps=True):
    count = len(polygon)
    vertices = [[x, y, z] for z in (-1, 1) for x, y in polygon]
    triangles = []
    for i in range(count):
        j = (i + 1) % count
        triangles.extend(((i, j, count + j), (i, count + j, count + i)))
    if caps:
        for j in range(1, count - 1):
            triangles.extend(((0, j + 1, j), (count, count + j, count + j + 1)))
    return vertices, triangles


BOX = [(0, 0), (4, 0), (4, 2), (0, 2)]
RAY = {"start_world": [-1, .7, .1], "end_world": [5, .7, .1]}
PLANE = {"origin_world": [0, 0, 0], "normal_world": [0, 0, 1]}


class GeometrySuggestionTests(unittest.TestCase):
    def test_annular_ring_preview_returns_geometry_only_candidate(self):
        vertices = [[-1,-1,0], [1,-1,0], [1,1,0], [-1,1,0],
                    [-1,-1,2], [1,-1,2], [1,1,2], [-1,1,2]]
        faces = [[0,1,5,4], [1,2,6,5], [2,3,7,6], [3,0,4,7]]
        result = geometry.ring_guide(vertices, faces)
        self.assertEqual(result["status"], "suggested")
        self.assertEqual(result["axis_origin"], [0.0, 0.0, 1.0])
        self.assertEqual(result["axis_direction"], [0.0, 0.0, 1.0])
        self.assertEqual(result["label"], "geometric_candidate_not_anatomical_center")

    def test_ring_preview_rejects_disconnected_patch_and_wrong_cycle_count(self):
        vertices = [[-1,-1,0], [1,-1,0], [1,1,0], [-1,1,0],
                    [-1,-1,2], [1,-1,2], [1,1,2], [-1,1,2]]
        faces = [[0,1,5,4], [1,2,6,5], [2,3,7,6], [3,0,4,7]]
        self.assertEqual(geometry.ring_guide(vertices, faces[:2])["reason"], "expected_two_boundary_cycles")
        self.assertEqual(geometry.ring_guide(vertices, faces + [faces[0]])["status"], "unsupported")

    def assertPosition(self, result, expected):
        self.assertEqual(result["status"], "suggested", result)
        for actual, target in zip(result["world_position"], expected):
            self.assertAlmostEqual(actual, target, places=8)
        self.assertEqual(result["diagnostics"]["anatomical_validity"], "unverified")

    def test_closed_box_ray_midpoint(self):
        result = geometry.suggest(*prism(BOX), "ray_midpoint", RAY)
        self.assertPosition(result, [2, .7, .1])
        self.assertEqual(result["diagnostics"]["hit_count"], 2)
        self.assertEqual(result["diagnostics"]["surface_enclosure"], "verified")

    def test_ray_reversed_direction_and_winding(self):
        vertices, triangles = prism(BOX)
        reversed_query = dict(start_world=RAY["end_world"], end_world=RAY["start_world"])
        self.assertPosition(geometry.suggest(vertices, [t[::-1] for t in triangles],
                                            "ray_midpoint", reversed_query), [2, .7, .1])

    def test_ray_transformed_coordinates_and_unused_distant_vertex(self):
        vertices, triangles = prism(BOX)
        vertices = [[10 + 2 * z, -3 + 3 * x, 7 + 4 * y] for x, y, z in vertices]
        vertices.append([1e100, 1e100, 1e100])
        query = dict(start_world=[10.2, -6, 9.8], end_world=[10.2, 12, 9.8])
        self.assertPosition(geometry.suggest(vertices, triangles, "ray_midpoint", query),
                            [10.2, 3, 9.8])

    def test_ray_shared_diagonal_is_one_transversal_hit(self):
        query = {"start_world": [-1, 1, 0], "end_world": [5, 1, 0]}
        self.assertPosition(geometry.suggest(*prism(BOX), "ray_midpoint", query), [2, 1, 0])

    def test_ray_rejects_open_mask_even_with_two_hits(self):
        result = geometry.suggest(*prism(BOX, caps=False), "ray_midpoint", RAY)
        self.assertEqual(result["status"], "unsupported")

    def test_ray_rejects_inconsistent_winding(self):
        vertices, triangles = prism(BOX)
        triangles[0] = triangles[0][::-1]
        self.assertEqual(geometry.suggest(vertices, triangles, "ray_midpoint", RAY)["status"],
                         "unsupported")

    def test_ray_is_bounded_and_rejects_endpoint_on_surface(self):
        for start, end in (([-1, .7, .1], [-.1, .7, .1]),
                           ([1, .7, .1], [5, .7, .1]),
                           ([0, .7, .1], [5, .7, .1])):
            with self.subTest(start=start, end=end):
                result = geometry.suggest(*prism(BOX), "ray_midpoint",
                                          dict(start_world=start, end_world=end))
                self.assertEqual(result["status"], "unsupported")

    def test_ray_rejects_coplanar_and_tangent_contacts(self):
        for start, end in (([-1, 0, 0], [5, 0, 0]), ([-1, 1, 0], [1, -1, 0])):
            with self.subTest(start=start):
                result = geometry.suggest(*prism(BOX), "ray_midpoint",
                                          dict(start_world=start, end_world=end))
                self.assertEqual(result["status"], "unsupported")

    def test_ray_rejects_extra_hits_from_two_closed_shells(self):
        vertices, triangles = prism(BOX)
        other_vertices, other_triangles = prism(BOX)
        vertices += [[x + 6, y, z] for x, y, z in other_vertices]
        triangles += [tuple(i + 8 for i in t) for t in other_triangles]
        query = dict(start_world=[-1, .7, .1], end_world=[11, .7, .1])
        self.assertEqual(geometry.suggest(vertices, triangles, "ray_midpoint", query)["status"],
                         "unsupported")

    def test_section_symmetric_box(self):
        result = geometry.suggest(*prism(BOX), "section_centroid", PLANE)
        self.assertPosition(result, [2, 1, 0])
        self.assertTrue(result["diagnostics"]["section_closed"])
        self.assertEqual(result["diagnostics"]["surface_enclosure"], "unverified")

    def test_section_uses_area_centroid_of_asymmetric_trapezoid(self):
        result = geometry.suggest(*prism([(0, 0), (4, 0), (4, 1), (0, 3)]),
                                  "section_centroid", PLANE)
        self.assertPosition(result, [5 / 3, 13 / 12, 0])

    def test_section_allows_open_mask_with_closed_section(self):
        self.assertPosition(geometry.suggest(*prism(BOX, caps=False), "section_centroid", PLANE),
                            [2, 1, 0])

    def test_section_rejects_area_centroid_outside_concave_polygon(self):
        polygon = [(0, 0), (3, 0), (3, 3), (2, 3), (2, 1), (1, 1), (1, 3), (0, 3)]
        result = geometry.suggest(*prism(polygon, caps=False), "section_centroid", PLANE)
        self.assertEqual(result["status"], "unsupported")
        self.assertEqual(result["reason"], "centroid_outside_section")

    def test_section_accepts_concave_polygon_with_inside_area_centroid(self):
        polygon = [(0, 0), (4, 0), (4, 3), (2.5, 3), (2.5, 2),
                   (1.5, 2), (1.5, 3), (0, 3)]
        self.assertPosition(geometry.suggest(*prism(polygon, caps=False), "section_centroid", PLANE),
                            [2, 31 / 22, 0])

    def test_section_world_coordinates_under_rotation_and_nonuniform_scale(self):
        vertices, triangles = prism([(0, 0), (4, 0), (4, 1), (0, 3)])
        vertices = [[10 + 2 * z, -3 + 3 * x, 7 + 4 * y] for x, y, z in vertices]
        query = dict(origin_world=[10, -3, 7], normal_world=[5, 0, 0])
        self.assertPosition(geometry.suggest(vertices, triangles, "section_centroid", query),
                            [10, 2, 34 / 3])

    def test_normal_magnitude_does_not_change_plane(self):
        for normal in ([1.5e308, 1.2e308, 7e307], [0, 0, 5e-324]):
            with self.subTest(normal=normal):
                query = dict(origin_world=[2, 1, 0], normal_world=normal)
                self.assertPosition(geometry.suggest(*prism(BOX), "section_centroid", query),
                                    [2, 1, 0])

    def test_section_rejects_open_or_branching_graph(self):
        vertices, triangles = prism(BOX, caps=False)
        for mask in (triangles[:-1], triangles + [triangles[0]]):
            self.assertEqual(geometry.suggest(vertices, mask, "section_centroid", PLANE)["status"],
                             "unsupported")

    def test_section_does_not_weld_unrelated_source_edges(self):
        vertices, triangles = prism(BOX, caps=False)
        split_vertices = [vertices[i] for triangle in triangles for i in triangle]
        split_triangles = [tuple(range(i, i + 3)) for i in range(0, len(split_vertices), 3)]
        self.assertEqual(geometry.suggest(split_vertices, split_triangles,
                                         "section_centroid", PLANE)["status"], "unsupported")

    def test_section_rejects_multiple_loops(self):
        vertices, triangles = prism(BOX, caps=False)
        other_vertices, other_triangles = prism(BOX, caps=False)
        vertices += [[x + 6, y, z] for x, y, z in other_vertices]
        triangles += [tuple(i + 8 for i in t) for t in other_triangles]
        self.assertEqual(geometry.suggest(vertices, triangles, "section_centroid", PLANE)["status"],
                         "unsupported")

    def test_section_rejects_crossing_and_coplanar_sections(self):
        self.assertEqual(geometry.suggest(*prism([(0, 0), (4, 3), (0, 2), (3, 0)]),
                                         "section_centroid", PLANE)["status"], "unsupported")
        query = dict(origin_world=[0, 0, 1], normal_world=[0, 0, 1])
        self.assertEqual(geometry.suggest(*prism(BOX), "section_centroid", query)["status"],
                         "unsupported")

    def test_empty_and_degenerate_geometry_is_unsupported(self):
        for vertices, triangles in (([], []), ([[0, 0, 0]], []),
                                     ([[0, 0, 0], [1, 0, 0], [2, 0, 0]], [(0, 1, 2)])):
            self.assertEqual(geometry.suggest(vertices, triangles, "section_centroid", PLANE)["status"],
                             "unsupported")

    def test_invalid_inputs_raise_value_error(self):
        vertices, triangles = prism(BOX)
        cases = ((vertices, triangles, "unknown", PLANE),
                 (vertices, triangles, "section_centroid", {}),
                 (vertices, triangles, "section_centroid", dict(PLANE, extra=1)),
                 (vertices, triangles, "section_centroid", dict(PLANE, normal_world=[0, 0, 0])),
                 (vertices, triangles, "ray_midpoint", dict(start_world=[0, 0, 0], end_world=[0, 0, 0])),
                 ([[math.nan, 0, 0]], [], "section_centroid", PLANE),
                 ([[True, 0, 0]], [], "section_centroid", PLANE),
                 (vertices, [(0, 1, 999)], "section_centroid", PLANE),
                 (vertices, [(0, 1, 1.0)], "section_centroid", PLANE),
                 (vertices, [(0, 1)], "section_centroid", PLANE),
                 (None, triangles, "section_centroid", PLANE))
        for args in cases:
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    geometry.suggest(*args)

    def test_limits_fail_before_unbounded_processing(self):
        with self.assertRaises(ValueError):
            geometry.suggest([[0, 0, 0]] * (geometry.MAX_VERTICES + 1), [],
                             "section_centroid", PLANE)

    def test_section_complexity_is_bounded(self):
        count = geometry.MAX_SECTION_SEGMENTS // 2 + 1
        polygon = [(math.cos(i * 2 * math.pi / count), math.sin(i * 2 * math.pi / count))
                   for i in range(count)]
        with self.assertRaises(ValueError):
            geometry.suggest(*prism(polygon, caps=False), "section_centroid", PLANE)
        with self.assertRaises(ValueError):
            geometry.suggest([[0, 0, 0]], [(0, 0, 0)] * (geometry.MAX_TRIANGLES + 1),
                             "section_centroid", PLANE)

    def test_inputs_unchanged_and_output_deterministic(self):
        vertices, triangles = prism(BOX)
        before = copy.deepcopy((vertices, triangles, PLANE))
        first = geometry.suggest(vertices, triangles, "section_centroid", PLANE)
        second = geometry.suggest(vertices, list(reversed(triangles)), "section_centroid", PLANE)
        self.assertEqual((vertices, triangles, PLANE), before)
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
