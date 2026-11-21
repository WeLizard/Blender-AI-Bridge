"""Which 3D Viewport the bridge reads and captures (viewport.select_view3d, 0.4.97).

The owner may have several windows; the bridge must take the area whose view changed most
recently, fall back to the largest one, and honour an explicit window/area."""

import ast
from pathlib import Path
import time
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "addon/blender_ai_bridge/tools/viewport.py"
NAMES = {"_focus_draw", "_usable", "select_view3d", "MAX_FOCUS_AREAS"}


class Attrs:
    def __init__(self, **values):
        self.__dict__.update(values)


class Area:
    _next = 1

    def __init__(self, kind="VIEW_3D", size=(100, 100), view=None):
        self.type = kind
        self.width, self.height = size
        self.regions = [Attrs(type="WINDOW", width=size[0], height=size[1])]
        self.region_3d = Attrs(view_matrix=view or [[1, 0], [0, 1]], view_perspective="PERSP")
        self.spaces = Attrs(active=Attrs(region_3d=self.region_3d if kind == "VIEW_3D" else None))
        self.pointer = Area._next
        Area._next += 1

    def as_pointer(self):
        return self.pointer


def window(*areas):
    return Attrs(screen=Attrs(areas=list(areas)))


def load(windows, background=False):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    body = [node for node in tree.body if
            (isinstance(node, ast.FunctionDef) and node.name in NAMES) or
            (isinstance(node, ast.Assign) and any(getattr(t, "id", None) in NAMES for t in node.targets))]
    context = Attrs(area=None, region_data=None)
    namespace = {"bpy": Attrs(app=Attrs(background=background), context=context), "time": time,
                 "_FOCUS": {}, "_windows": lambda: windows}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(SOURCE), "exec"), namespace)

    def draw(area):
        context.area, context.region_data = area, area.region_3d
        namespace["_focus_draw"]()
    return namespace["select_view3d"], draw, namespace["_FOCUS"]


class ViewportFocus(unittest.TestCase):
    def test_largest_area_across_windows_without_navigation(self):
        small, big = Area(size=(100, 100)), Area(size=(400, 300))
        select, draw, _focus = load([window(small), window(Area("PROPERTIES"), big)])
        draw(small); draw(big)  # first draw only registers the area
        chosen = select()
        self.assertEqual((chosen[1], chosen[2], chosen[5]), (1, 1, "largest_3d_area"))

    def test_area_whose_view_changed_last_wins_over_size(self):
        small, big = Area(size=(100, 100)), Area(size=(400, 300))
        select, draw, _focus = load([window(small), window(big)])
        draw(small); draw(big)
        small.region_3d.view_matrix = [[0, 1], [1, 0]]  # the owner orbits the small view
        draw(small); draw(big)
        chosen = select()
        self.assertIs(chosen[3], small)
        self.assertEqual((chosen[1], chosen[5]), (0, "last_navigated"))
        big.region_3d.view_perspective = "CAMERA"  # then toggles camera view in the big one
        draw(big)
        self.assertIs(select()[3], big)

    def test_explicit_window_and_area(self):
        first, second = Area(), Area(size=(50, 50))
        select, draw, _focus = load([window(first), window(Area("OUTLINER"), second)])
        first.region_3d.view_matrix = [[2]]
        draw(first); first.region_3d.view_matrix = [[3]]; draw(first)
        chosen = select(1, 1)
        self.assertIs(chosen[3], second)
        self.assertEqual(chosen[5], "explicit")
        self.assertEqual(select(1)[5], "largest_in_window")
        with self.assertRaisesRegex(ValueError, "not a VIEW_3D"):
            select(1, 0)
        with self.assertRaisesRegex(ValueError, "outside"):
            select(2)

    def test_no_view3d_and_headless(self):
        select, _draw, _focus = load([window(Area("OUTLINER"))])
        with self.assertRaisesRegex(LookupError, "No window"):
            select()
        select, _draw, _focus = load([window(Area())], background=True)
        with self.assertRaises(RuntimeError):
            select()

    def test_focus_table_is_bounded(self):
        areas = [Area() for _ in range(70)]
        _select, draw, focus = load([window(*areas)])
        for area in areas:
            draw(area)
        self.assertLessEqual(len(focus), 64)


if __name__ == "__main__":
    unittest.main()
