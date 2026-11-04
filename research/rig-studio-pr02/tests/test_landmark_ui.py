"""Blender-free contract tests for modal write boundaries and owned UI resources.

These test lifecycle/control flow, not actual GPU drawing or native Blender undo.
"""
import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import rig_studio
from rig_studio import core, landmarks, live_view, model


class Fake:
    def __init__(self, pointer=1, **attributes):
        self.pointer = pointer
        self.__dict__.update(attributes)

    def as_pointer(self):
        return self.pointer


def load_ui():
    handlers = types.ModuleType("bpy.app.handlers")
    handlers.persistent = lambda callback: callback
    for name in ("undo_pre", "redo_pre", "load_pre", "depsgraph_update_post"):
        setattr(handlers, name, [])
    bpy = types.ModuleType("bpy")
    props = types.ModuleType("bpy.props")
    props.StringProperty = props.EnumProperty = props.FloatVectorProperty = props.BoolProperty = lambda **kw: None
    bpy.props = props
    bpy.app = types.ModuleType("bpy.app")
    bpy.app.handlers = handlers
    bpy.types = Fake(Scene=type("Scene", (), {}), Operator=type("Operator", (), {"is_registered": False, "report": Mock()}),
                     SpaceView3D=Fake(draw_handler_remove=Mock(), draw_handler_add=Mock(return_value="draw")))
    bpy.utils = Fake(register_class=lambda cls: setattr(cls, "is_registered", True),
                     unregister_class=lambda cls: setattr(cls, "is_registered", False))
    adapter = types.ModuleType("rig_studio.adapter")
    adapter.STORE_PROPERTY = "rig_studio_profiles"
    adapter.execute = Mock()
    path = Path(__file__).resolve().parents[1] / "rig_studio" / "landmark_ui.py"
    spec = importlib.util.spec_from_file_location("rig_studio._test_landmark_ui", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"bpy": bpy, "bpy.props": props, "bpy.app": bpy.app,
                                  "bpy.app.handlers": handlers, "rig_studio.adapter": adapter}), \
            patch.object(rig_studio, "adapter", adapter, create=True):
        spec.loader.exec_module(module)
    return module


def load_main_ui(landmark_ui):
    bpy = landmark_ui.bpy
    bpy.types.Panel = type("Panel", (), {})
    bpy.props.FloatProperty = lambda **kw: None
    io_utils = types.ModuleType("bpy_extras.io_utils")
    io_utils.ImportHelper = type("ImportHelper", (), {})
    io_utils.ExportHelper = type("ExportHelper", (), {})
    path = Path(__file__).resolve().parents[1] / "rig_studio" / "ui.py"
    spec = importlib.util.spec_from_file_location("rig_studio._test_main_ui", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"bpy": bpy, "bpy.props": bpy.props,
                                  "bpy_extras.io_utils": io_utils,
                                  "rig_studio.adapter": landmark_ui.adapter,
                                  "rig_studio.landmark_ui": landmark_ui}), \
            patch.object(rig_studio, "adapter", landmark_ui.adapter, create=True), \
            patch.object(rig_studio, "landmark_ui", landmark_ui, create=True):
        spec.loader.exec_module(module)
    return module


class Vector(list):
    def copy(self):
        return Vector(self)

    def normalized(self):
        length = sum(value * value for value in self) ** .5
        return Vector(value / length for value in self)


class Matrix:
    def __init__(self, offset=(0, 0, 0)):
        self.offset = offset

    def __matmul__(self, value):
        return Vector(a + b for a, b in zip(value, self.offset))

    def __iter__(self):
        x, y, z = self.offset
        return iter(((1, 0, 0, x), (0, 1, 0, y), (0, 0, 1, z), (0, 0, 0, 1)))


class Rotation:
    def __init__(self, direction):
        self.direction = direction

    def __matmul__(self, value):
        return Vector(self.direction)


def fixture(ui):
    region = Fake(30, x=0, y=0, width=300, height=200, type="WINDOW")
    area = Fake(20, regions=[region], type="VIEW_3D", spaces=Fake(active=Fake(21)),
                header_text_set=Mock(), tag_redraw=Mock())
    scene = Fake(40, rig_studio_active_id="character", rig_studio_profiles="snapshot",
                 unit_settings=Fake(scale_length=1.0), objects=[], rig_studio_show_points=True)
    window = Fake(10, scene=scene, workspace=Fake(11), screen=Fake(12, areas=[area]))
    manager = Fake(windows=[window], event_timer_remove=Mock(), event_timer_add=Mock(return_value="timer"),
                   modal_handler_add=Mock())
    context = Fake(window_manager=manager, window=window, area=area, scene=scene,
                   region=region, region_data=Fake(31))
    session = ui._Session.__new__(ui._Session)
    session.closed = False
    session.window, session.area, session.scene, session.manager = window, area, scene, manager
    session.workspace, session.screen, session.space = 11, 12, 21
    session.base = {"character_id": "character", "expected_revision": 7, "expected_scene_token": "token"}
    session.serialized, session.unit_scale = "snapshot", 1.0
    session.sources, session.source_ids = [], set()
    session.timer = "timer"
    session.points, session.directions, session.placement_regions = [], [], {}
    session.initial, session.draft = Vector((0, 0, 0)), Vector((1, 2, 3))
    session.clicked = False
    session.dragging = False
    session.navigating = False
    session.role, session.name, session.landmark_id = "shoulder.L", "Левое плечо", ""
    return context, session, region


def result_fixture():
    return {"profile": {"id": "character", "revision": 7, "settings": {
        "model": {"source": {"objects": []}}}}, "scene_token": "token"}



class LandmarkUITests(unittest.TestCase):
    def setUp(self):
        self.ui = load_ui()
        self.context, self.session, self.region = fixture(self.ui)
        self.ui.bpy.context = self.context
        self.ui._ACTIVE = self.session
        mathutils = types.ModuleType("mathutils")
        mathutils.Vector = Vector
        views = types.ModuleType("bpy_extras.view3d_utils")
        def to_world(region, view, mouse, depth):
            if view.axis == "side":
                return Vector((depth[0], mouse[0], mouse[1]))
            return Vector((mouse[0], depth[1], mouse[1]))
        views.region_2d_to_location_3d = Mock(side_effect=to_world)
        views.location_3d_to_region_2d = lambda region, view, value: (value[0] + 100, value[2] + 100)
        self.viewutils = views
        self.modules = patch.dict(sys.modules, {"mathutils": mathutils, "bpy_extras.view3d_utils": views})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def tearDown(self):
        self.ui.unregister()

    def import_operator(self):
        main = load_main_ui(self.ui)
        store, response = core.apply(core.empty_store(), {"command": "profile.create", "name": "Test"})
        profile = response["result"]["profile"]
        self.context.scene.rig_studio_profiles = core.dumps(store, core.MAX_STORE_BYTES)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "character.json"
        path.write_text(core.dumps(profile), encoding="utf-8")
        operator = main.RIGSTUDIO_OT_import()
        operator.filepath = str(path)
        return operator, profile

    def test_character_enum_reuses_items_and_strings_for_same_signature(self):
        main = load_main_ui(self.ui)
        store, response = core.apply(core.empty_store(), {"command": "profile.create", "name": "Нейри · разметка"})
        self.context.scene.rig_studio_profiles = core.dumps(store, core.MAX_STORE_BYTES)
        first = main._characters(self.context.scene, self.context)
        for _ in range(10):
            repeated = main._characters(self.context.scene, self.context)
            self.assertIs(repeated, first)
            self.assertIs(repeated[1][1], first[1][1])
        self.assertEqual(first[1][1], "Нейри · разметка")
        profile = response["result"]["profile"]
        store, updated = core.apply(store, {"command": "profile.update",
            "character_id": profile["id"], "expected_revision": profile["revision"],
            "patch": {"name": "Новое имя"}})
        self.assertTrue(updated["ok"])
        self.context.scene.rig_studio_profiles = core.dumps(store, core.MAX_STORE_BYTES)
        changed = main._characters(self.context.scene, self.context)
        self.assertIsNot(changed, first)
        self.assertEqual(changed[1][1], "Новое имя")
        self.assertIs(main._characters(self.context.scene, self.context), changed)

    def test_character_getter_and_setter_never_replace_enum_string_cache(self):
        main = load_main_ui(self.ui)
        store, response = core.apply(core.empty_store(), {"command": "profile.create", "name": "Нейри · разметка"})
        profile = response["result"]["profile"]
        scene = self.context.scene
        scene.rig_studio_profiles = core.dumps(store, core.MAX_STORE_BYTES)
        scene.rig_studio_active_id = profile["id"]
        items = main._characters(scene, self.context)
        signature = main._characters.signature
        # Changing metadata makes a callback rebuild necessary, but the property
        # getter must not release strings returned by the previous callback.
        store["characters"][profile["id"]]["name"] = "Переименован"
        scene.rig_studio_profiles = core.dumps(store, core.MAX_STORE_BYTES)
        with patch.object(main, "_characters", wraps=main._characters) as callback:
            self.assertEqual(main._get_character(scene), 1)
            main._set_character(scene, 0)
            self.assertEqual(scene.rig_studio_active_id, "")
            main._set_character(scene, 1)
            self.assertEqual(scene.rig_studio_active_id, profile["id"])
            callback.assert_not_called()
        self.assertIs(main._characters.items, items)
        self.assertIs(main._characters.signature, signature)
        self.assertEqual(items[1][1], "Нейри · разметка")

    def test_character_enum_strings_survive_scene_switch_and_edits_without_revision_pool_growth(self):
        main = load_main_ui(self.ui)
        scene_a = self.context.scene
        store, created = core.apply(core.empty_store(), {"command": "profile.create", "name": "Первый"})
        profile_a = created["result"]["profile"]
        scene_a.rig_studio_profiles = core.dumps(store, core.MAX_STORE_BYTES)
        items_a = main._characters(scene_a, self.context)
        old_identifier, old_name = items_a[1][0], items_a[1][1]
        initial_pool_size = len(main._CHARACTER_ENUM_STRINGS)

        # A second scene has its own profile list. Returning to the first scene
        # must still reuse the same string objects Blender saw earlier.
        other_scene = Fake(rig_studio_profiles=core.dumps(core.empty_store(), core.MAX_STORE_BYTES))
        main._characters(other_scene, self.context)
        self.assertIs(main._character_enum_string(old_identifier), old_identifier)
        self.assertIs(main._character_enum_string(old_name), old_name)
        self.assertIs(main._characters(scene_a, self.context)[1][0], old_identifier)
        self.assertIs(main._characters(scene_a, self.context)[1][1], old_name)

        # Revision-only changes invalidate the current items tuple but add no
        # per-revision description strings to the lifetime pool.
        store, updated = core.apply(store, {"command": "profile.update",
            "character_id": profile_a["id"], "expected_revision": profile_a["revision"],
            "patch": {"name": "Новое имя"}})
        self.assertTrue(updated["ok"])
        scene_a.rig_studio_profiles = core.dumps(store, core.MAX_STORE_BYTES)
        changed = main._characters(scene_a, self.context)
        self.assertIsNot(changed, items_a)
        self.assertEqual(len(main._CHARACTER_ENUM_STRINGS), initial_pool_size + 1)
        self.assertIs(changed[1][0], old_identifier)
        self.assertIsNot(changed[1][1], old_name)
        self.assertIs(main._CHARACTER_ENUM_STRINGS["Первый"], old_name)

        # A further revision with the same name does not grow the pool.
        current_revision = updated["result"]["profile"]["revision"]
        store, updated = core.apply(store, {"command": "profile.update",
            "character_id": profile_a["id"], "expected_revision": current_revision,
            "patch": {"name": "Новое имя"}})
        self.assertTrue(updated["ok"])
        scene_a.rig_studio_profiles = core.dumps(store, core.MAX_STORE_BYTES)
        main._characters(scene_a, self.context)
        self.assertEqual(len(main._CHARACTER_ENUM_STRINGS), initial_pool_size + 1)

    def test_gui_import_passes_fresh_token_and_existing_revision(self):
        operator, profile = self.import_operator()
        self.ui.adapter.execute.side_effect = [
            {"ok": True, "result": {"characters": [], "scene_token": "fresh-token"}},
            {"ok": True, "result": {"profile": profile, "character_id": profile["id"]}}]
        self.assertEqual(operator.execute(self.context), {"FINISHED"})
        calls = self.ui.adapter.execute.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].args[0], {"command": "profile.read"})
        self.assertEqual(calls[1].args[0]["expected_scene_token"], "fresh-token")
        self.assertEqual(calls[1].args[0]["expected_revision"], profile["revision"])
        self.assertEqual(calls[1].args[0]["command"], "profile.import")

    def test_gui_import_stale_session_is_reported_without_retry(self):
        operator, profile = self.import_operator()
        self.ui.adapter.execute.side_effect = [
            {"ok": True, "result": {"scene_token": "fresh-token"}},
            {"ok": False, "error": {"code": "stale_session", "message": "changed"}}]
        self.assertEqual(operator.execute(self.context), {"CANCELLED"})
        self.assertEqual(self.ui.adapter.execute.call_count, 2)
        self.assertIn("Сцена изменилась", operator.report.call_args.args[1])

    def test_gui_import_does_not_write_when_token_read_fails(self):
        operator, profile = self.import_operator()
        self.ui.adapter.execute.return_value = {
            "ok": False, "error": {"code": "stale_session", "message": "changed"}}
        self.assertEqual(operator.execute(self.context), {"CANCELLED"})
        self.ui.adapter.execute.assert_called_once_with({"command": "profile.read"}, self.context)

    def view(self, axis="front"):
        direction = (1, 0, 0) if axis == "side" else (0, -1, 0)
        return Fake(31 if axis == "front" else 32, axis=axis, view_rotation=Rotation(direction))

    def modal(self, event_type, value="PRESS", x=100, y=100):
        operator = self.ui.RIGSTUDIO_OT_landmark_place()
        operator._session = self.session
        self.last_operator = operator
        return operator.modal(self.context, Fake(type=event_type, value=value, mouse_x=x, mouse_y=y))

    def gpu(self):
        shader = Fake(bind=Mock(), uniform_float=Mock())
        gpu = types.ModuleType("gpu")
        gpu.shader = Fake(from_builtin=Mock(return_value=shader))
        batch = types.ModuleType("gpu_extras.batch")
        batch.batch_for_shader = Mock(return_value=Fake(draw=Mock()))
        blf = types.ModuleType("blf")
        blf.position, blf.size, blf.color, blf.draw = Mock(), Mock(), Mock(), Mock()
        return shader, batch, blf, patch.dict(sys.modules, {"gpu": gpu, "gpu_extras.batch": batch, "blf": blf})

    def test_marker_disk_uses_indexed_triangles_and_readable_label(self):
        shader, batch, blf, modules = self.gpu()
        with modules:
            self.ui._draw_marker(shader, (100, 100), (1, 1, 1, 1), "Левое плечо")
        calls = batch.batch_for_shader.call_args_list
        self.assertEqual([call.args[1] for call in calls], ["LINE_STRIP", "TRIS"])
        self.assertEqual(len(calls[1].args[2]["pos"]), 17)
        triangles = calls[1].kwargs["indices"]
        self.assertEqual(len(triangles), 16)
        self.assertEqual(triangles[-1], (0, 16, 1))
        blf.draw.assert_called_with(0, "Левое плечо")

    def test_hover_before_first_click_is_ephemeral_and_uses_initial_body_depth(self):
        self.session.initial = Vector((0, 8, 0))
        self.session.place(self.region, self.view(), 12, 34)
        self.assertEqual(self.session.draft, [12, 8, 34])
        self.assertFalse(self.session.clicked)
        self.assertIsNone(self.session.command())
        self.ui.adapter.execute.assert_not_called()

    def test_hover_after_first_click_cannot_move_draft(self):
        self.session.place(self.region, self.view(), 12, 34, click=True)
        saved = self.session.draft.copy()
        count = self.viewutils.region_2d_to_location_3d.call_count
        self.session.place(self.region, self.view("side"), 500, 600)
        self.assertEqual(self.session.draft, saved)
        self.assertEqual(self.viewutils.region_2d_to_location_3d.call_count, count)

    def test_side_click_refines_same_draft_preserving_front_coordinate(self):
        self.session.place(self.region, self.view(), 12, 34, click=True)
        self.assertFalse(self.session.depth_confirmed)
        side = Fake(33, x=300, y=0, width=300, height=200)
        self.session.place(side, self.view("side"), 56, 34, click=True)
        self.assertEqual(self.session.draft, [12, 56, 34])
        self.assertTrue(self.session.depth_confirmed)
        command = self.session.command()
        self.assertEqual(command["command"], "landmark.add")
        self.assertEqual(command["role"], "shoulder.L")
        self.assertEqual(command["position"], [12, 56, 34])
        self.ui.adapter.execute.assert_not_called()

    def test_opposite_and_repeated_views_do_not_claim_refined_depth(self):
        self.assertFalse(self.ui._nonparallel([(0, 1, 0), (0, -1, 0)]))
        self.assertFalse(self.ui._nonparallel([(0, 1, 0), (0, 1, 0)]))
        self.assertTrue(self.ui._nonparallel([(0, 1, 0), (1, 0, 0)]))

    def test_enter_before_first_click_does_not_create_or_end_draft(self):
        self.assertEqual(self.modal("RET"), {"RUNNING_MODAL"})
        self.assertFalse(self.session.closed)
        self.ui.adapter.execute.assert_not_called()

    def test_click_and_release_do_not_write_until_enter(self):
        self.session.target = Mock(return_value=self.view())
        self.assertEqual(self.modal("LEFTMOUSE"), {"RUNNING_MODAL"})
        self.assertTrue(self.session.clicked)
        self.assertEqual(self.modal("LEFTMOUSE", "RELEASE"), {"RUNNING_MODAL"})
        self.ui.adapter.execute.assert_not_called()

    def test_middle_mouse_navigation_and_motion_pass_through_without_moving_draft(self):
        self.session.place = Mock()
        before = self.session.draft.copy()
        self.assertEqual(self.modal("MOUSEMOVE", x=210, y=110), {"PASS_THROUGH"})
        self.assertEqual(self.session.draft, before)
        self.session.clicked = True
        self.assertEqual(self.modal("MIDDLEMOUSE", "PRESS"), {"PASS_THROUGH"})
        self.assertEqual(self.modal("MOUSEMOVE", x=210, y=110), {"PASS_THROUGH"})
        self.assertEqual(self.session.draft, before)
        self.session.place.assert_not_called()
        self.assertEqual(self.modal("MIDDLEMOUSE", "RELEASE"), {"PASS_THROUGH"})

    def test_left_mouse_drag_updates_the_placed_draft(self):
        self.session.target = Mock(return_value=self.view())
        self.assertEqual(self.modal("LEFTMOUSE", x=50, y=60), {"RUNNING_MODAL"})
        placed = self.session.draft.copy()
        self.assertTrue(self.session.dragging)
        self.assertEqual(self.modal("MOUSEMOVE", x=80, y=90), {"RUNNING_MODAL"})
        self.assertNotEqual(self.session.draft, placed)
        self.assertEqual(self.modal("LEFTMOUSE", "RELEASE", x=80, y=90), {"RUNNING_MODAL"})
        self.assertFalse(self.session.dragging)
        self.ui.adapter.execute.assert_not_called()

    def test_left_mouse_release_without_owned_drag_passes_through(self):
        self.session.dragging = False
        self.assertEqual(self.modal("LEFTMOUSE", "RELEASE"), {"PASS_THROUGH"})
        self.assertFalse(self.session.dragging)

    def test_enter_commits_once_and_closes_timer_before_backend(self):
        self.session.clicked = True
        self.session.directions = [(0, 1, 0), (1, 0, 0)]
        def execute(command, context):
            self.assertTrue(self.session.closed)
            self.assertIsNone(self.session.timer)
            self.assertIsNone(self.session.draft)
            return {"ok": True, "result": {}}
        self.ui.adapter.execute.side_effect = execute
        self.assertEqual(self.modal("RET"), {"FINISHED"})
        self.ui.adapter.execute.assert_called_once_with(
            {"command": "landmark.add", "character_id": "character", "expected_revision": 7,
             "expected_scene_token": "token", "role": "shoulder.L", "name": "Левое плечо",
             "position": [1, 2, 3]}, self.context)
        self.assertEqual(self.last_operator.report.call_args.args,
                         ({"INFO"}, "Положение сохранено; глубина уточнена по двум видам"))

    def test_enter_allows_explicit_unrefined_depth(self):
        self.session.clicked = True
        self.ui.adapter.execute.return_value = {"ok": True, "result": {}}
        self.assertEqual(self.session.status, "Глубина задана вручную")
        self.assertEqual(self.modal("RET"), {"FINISHED"})
        self.ui.adapter.execute.assert_called_once()

    def test_existing_role_command_moves_original_and_unchanged_is_noop(self):
        self.session.landmark_id = "existing"
        self.session.clicked = True
        command = self.session.command()
        self.assertEqual(command["command"], "landmark.move")
        self.assertEqual(command["landmark_id"], "existing")
        self.assertNotIn("role", command)
        self.session.draft = self.session.initial.copy()
        self.assertEqual(self.modal("RET"), {"CANCELLED"})
        self.assertIn("не изменилось", self.last_operator.report.call_args.args[1])
        self.ui.adapter.execute.assert_not_called()

    def test_escape_discards_draft_keeps_selected_pin_and_overlay(self):
        self.session.clicked = True
        self.ui._OVERLAY_HANDLE = "persistent"
        self.ui._select(self.context, "character", "existing")
        self.assertEqual(self.modal("ESC"), {"CANCELLED"})
        self.assertIsNone(self.session.draft)
        self.assertEqual(self.ui.selected(self.context, "character"), "existing")
        self.assertEqual(self.ui._OVERLAY_HANDLE, "persistent")
        self.ui.bpy.types.SpaceView3D.draw_handler_remove.assert_not_called()
        self.ui.adapter.execute.assert_not_called()

    def test_repeated_session_cleanup_releases_only_its_timer(self):
        self.ui._OVERLAY_HANDLE = "persistent"
        for _ in range(25):
            self.session.closed = False
            self.session.timer, self.session.draft = "timer", Vector((1, 2, 3))
            self.ui._ACTIVE = self.session
            self.session.close()
            self.session.close()
            self.assertIsNone(self.session.timer)
            self.assertIsNone(self.session.draft)
            self.assertEqual(self.ui._OVERLAY_HANDLE, "persistent")
        self.assertEqual(self.context.window_manager.event_timer_remove.call_count, 25)
        self.ui.bpy.types.SpaceView3D.draw_handler_remove.assert_not_called()

    def test_timer_remove_failure_still_clears_draft(self):
        self.context.window_manager.event_timer_remove.side_effect = RuntimeError("gone")
        self.session.close()
        self.assertTrue(self.session.closed)
        self.assertIsNone(self.session.timer)
        self.assertIsNone(self.session.draft)
        self.assertIsNone(self.ui._ACTIVE)

    def test_overlay_register_unregister_repeated_lifecycle_has_one_handle(self):
        self.session.close()
        add = self.ui.bpy.types.SpaceView3D.draw_handler_add
        remove = self.ui.bpy.types.SpaceView3D.draw_handler_remove
        for _ in range(20):
            self.ui.register()
            self.ui.register()
            self.assertEqual(self.ui._OVERLAY_HANDLE, "draw")
            for name in ("undo_pre", "redo_pre", "load_pre", "depsgraph_update_post"):
                self.assertEqual(len(getattr(self.ui.bpy.app.handlers, name)), 1)
            self.ui.unregister()
            self.ui.unregister()
            self.assertIsNone(self.ui._OVERLAY_HANDLE)
        self.assertEqual(add.call_count, 20)
        self.assertEqual(remove.call_count, 20)

    def test_partial_timer_acquisition_failure_keeps_overlay_but_no_draft(self):
        self.session.close()
        self.context.window_manager.event_timer_add.side_effect = RuntimeError("timer failed")
        operator = self.ui.RIGSTUDIO_OT_landmark_place()
        operator.role, operator.landmark_id = "shoulder.L", ""
        with patch.object(self.ui, "_read_preview", return_value=(result_fixture(), [])), \
                patch.object(self.ui, "_bounds_center", return_value=Vector((0, 0, 0))):
            self.assertEqual(operator.invoke(self.context, Fake()), {"CANCELLED"})
        self.assertIsNone(self.ui._ACTIVE)
        self.assertIsNotNone(self.ui._OVERLAY_HANDLE)
        self.ui.adapter.execute.assert_not_called()

    def test_quad_target_uses_exact_runtime_ids(self):
        view = self.view()
        with patch.object(live_view, "_target", return_value=(None, None, None, view)) as target:
            self.assertIs(self.session.target(self.context, self.region), view)
        target.assert_called_once_with(self.context,
            {"window_id": "0xa", "area_id": "0x14", "region_id": "0x1e"})

    def test_stale_profile_scene_and_workspace_cancel_without_write(self):
        changes = [(self.context.window, "workspace", Fake(99)),
                   (self.context.window, "screen", Fake(99)),
                   (self.context.scene, "rig_studio_active_id", "other"),
                   (self.context.scene, "rig_studio_profiles", "changed")]
        for owner, name, value in changes:
            old = getattr(owner, name)
            with self.subTest(name=name):
                setattr(owner, name, value)
                self.assertFalse(self.session.valid(self.context))
                setattr(owner, name, old)
        self.session.clicked = True
        self.context.scene = Fake(99)
        self.assertEqual(self.modal("RET"), {"CANCELLED"})
        self.ui.adapter.execute.assert_not_called()

    def test_clicked_quad_region_disappears_or_resizes_cancels(self):
        self.session.placement_regions[30] = self.session.rect(self.region)
        self.region.width += 1
        self.assertFalse(self.session.valid(self.context))
        self.region.width -= 1
        self.context.area.regions.clear()
        self.assertEqual(self.modal("TIMER"), {"CANCELLED"})
        self.assertIsNone(self.session.draft)

    def test_watchdog_releases_draft_if_workspace_disappears(self):
        self.context.window.screen.areas.clear()
        self.assertEqual(self.modal("TIMER"), {"CANCELLED"})
        self.assertTrue(self.session.closed)
        self.assertIsNone(self.session.timer)

    def test_overlay_points_stay_visible_without_modal_and_selected_is_highlighted(self):
        self.session.close()
        point = {"id": "existing", "name": "shoulder.L", "role": "shoulder.L",
                 "world_position": [1, 2, 3], "locked": False}
        display = self.ui._cache_display(self.context, result_fixture(), [point])
        self.ui._select(self.context, "character", "existing")
        shader, batch, blf, modules = self.gpu()
        with modules, patch.object(self.ui, "_draw_marker") as marker:
            self.ui._draw()
            self.ui._draw()
        self.assertEqual(marker.call_count, 2)
        self.assertEqual(marker.call_args.args[2], (1.0, .65, .1, 1.0))
        self.assertEqual(marker.call_args.args[3], "Левое плечо")
        self.assertIs(self.ui._DISPLAYS[40], display)
        self.ui.adapter.execute.assert_not_called()

    def test_overlay_cache_validates_only_first_draw_or_changed_profile(self):
        self.session.close()
        with patch.object(self.ui, "_read_preview", return_value=(result_fixture(), [])) as read:
            first = self.ui._display_for(self.context)
            for _ in range(100):
                self.assertIs(self.ui._display_for(self.context), first)
                self.assertTrue(first.current())
            self.assertEqual(read.call_count, 1)
            self.context.scene.rig_studio_profiles = "updated"
            self.ui._display_for(self.context)
            self.assertEqual(read.call_count, 2)

    def test_geometry_invalidation_hides_cache_without_rehashing_on_draw(self):
        display = self.ui._cache_display(self.context, result_fixture(), [
            {"id": "existing", "world_position": [1, 2, 3]}])
        self.session.source_ids = display.source_ids = {500}
        self.ui._source_update(self.context.scene, Fake(updates=[Fake(id=Fake(500),
            is_updated_geometry=True, is_updated_transform=False)]))
        self.assertTrue(self.session.closed)
        self.assertEqual(display.points, [])
        with patch.object(self.ui, "_read_preview") as read:
            for _ in range(20):
                self.assertIs(self.ui._display_for(self.context), display)
                self.assertFalse(display.current())
            read.assert_not_called()

    def body(self, pointer, identifier, offset):
        obj = Fake(pointer, data=Fake(pointer + 100, shape_keys=None), matrix_world=Matrix(offset),
                   mode="OBJECT", bound_box=[(x, y, z) for x in (0, 2) for y in (0, 2) for z in (0, 2)])
        obj.get = lambda key: identifier
        return obj

    def preview_fixture(self):
        self.session.close()
        body = self.body(100, "body", (1, 2, 3))
        body.type = "MESH"
        tags = {model.WORKING_SOURCE_TAG: "body", model.WORKING_OWNER_TAG: "character"}
        body.get = tags.get
        self.context.scene.objects = [body]
        self.context.view_layer = Fake(objects=[body])
        self.ui.bpy.data = Fake(objects=[body])
        result = result_fixture()
        profile = result["profile"]
        profile["settings"]["model"].update(version=2)
        profile["settings"]["model"]["source"].update(
            objects=[{"uuid": "body", "role": "body"}], fingerprint="a" * 64)
        profile["frame"] = {}
        profile["landmarks"] = {}
        self.ui.adapter.execute.return_value = {"ok": True, "result": result}
        return body, tags, result

    def test_role_click_without_geometry_preflight(self):
        body, tags, result = self.preview_fixture()
        operator = self.ui.RIGSTUDIO_OT_landmark_place()
        operator.role, operator.landmark_id = "shoulder.L", ""
        with patch.object(model, "current_model", side_effect=AssertionError("full scan")), \
                patch.object(model, "_authoring_uuid_map_for_validated_model", side_effect=AssertionError("unvalidated")):
            self.assertEqual(operator.invoke(self.context, Fake()), {"RUNNING_MODAL"})
        self.assertFalse(operator._session.verified)
        self.assertFalse(self.ui._DISPLAYS[40].verified)
        self.assertEqual([call.args[0]["command"] for call in self.ui.adapter.execute.call_args_list], ["profile.read"])

    def test_preview_rejects_invalid_working_identities_without_writes(self):
        for corruption in ("missing", "duplicate", "extra", "mode", "type", "layer", "matrix", "tag"):
            with self.subTest(corruption=corruption):
                body, tags, result = self.preview_fixture()
                if corruption == "missing": self.ui.bpy.data.objects = []
                if corruption == "duplicate": self.ui.bpy.data.objects = [body, body]
                if corruption == "extra": tags[model.WORKING_SOURCE_TAG] = "extra"
                if corruption == "mode": body.mode = "EDIT"
                if corruption == "type": body.type = "EMPTY"
                if corruption == "layer": self.context.view_layer.objects = []
                if corruption == "matrix": body.matrix_world = Matrix((float("nan"), 0, 0))
                if corruption == "tag": tags[model.WORKING_SOURCE_TAG] = None
                before = self.context.scene.rig_studio_profiles
                with self.assertRaises(ValueError): self.ui._read_preview(self.context)
                self.assertEqual(self.context.scene.rig_studio_profiles, before)
                self.assertEqual(result["profile"]["revision"], 7)
                self.assertTrue(all(call.args[0]["command"] == "profile.read"
                                    for call in self.ui.adapter.execute.call_args_list))
                self.ui.adapter.execute.reset_mock()

    def test_preview_world_points_are_unverified_and_finite(self):
        body, tags, result = self.preview_fixture()
        profile = result["profile"]
        profile["settings"]["landmark_space"] = {"version": 1, "units": "blender_units",
            "anchor_uuid": "body", "source_fingerprint": "a" * 64, "frame": {}}
        profile["landmarks"]["point"] = {"id": "point", "type": landmarks.TYPE,
            "space": landmarks.SPACE_MARKER, "position": [4, 5, 6], "locked": False,
            "name": "Point"}
        _, points = self.ui._read_preview(self.context)
        self.assertEqual(points[0]["world_position"], [5, 7, 9])
        self.assertFalse(points[0]["verified"])
        profile["landmarks"]["point"]["position"][0] = float("inf")
        with self.assertRaises(ValueError): self.ui._read_preview(self.context)

    def test_preview_enter_propagates_stale_working_rejection(self):
        body, tags, result = self.preview_fixture()
        operator = self.ui.RIGSTUDIO_OT_landmark_place()
        operator.role, operator.landmark_id = "shoulder.L", ""
        self.assertEqual(operator.invoke(self.context, Fake()), {"RUNNING_MODAL"})
        session = operator._session
        session.clicked = True
        session.draft = Vector((8, 9, 10))
        before = self.context.scene.rig_studio_profiles
        matrix = tuple(tuple(row) for row in body.matrix_world)
        self.ui.adapter.execute.return_value = {"ok": False, "error": {"code": "stale_working"}}
        with patch.object(self.ui, "_message", return_value="stale_working"):
            self.assertEqual(operator.modal(self.context, Fake(type="RET", value="PRESS")), {"CANCELLED"})
        command = self.ui.adapter.execute.call_args.args[0]
        self.assertIn(command["command"], landmarks.MUTATIONS)
        self.assertEqual(self.context.scene.rig_studio_profiles, before)
        self.assertEqual(result["profile"]["revision"], 7)
        self.assertEqual(tuple(tuple(row) for row in body.matrix_world), matrix)

    def test_initial_depth_uses_all_registered_body_bounds_excludes_other_meshes(self):
        first = self.body(100, "first", (0, 0, 0))
        second = self.body(200, "second", (8, 0, 0))
        other = self.body(300, "other", (1000, 1000, 1000))
        sources = [(first, 0, (), "first"), (second, 0, (), "second"), (other, 0, (), "other")]
        center = self.ui._bounds_center(sources, {"first": "body", "second": "body", "other": "other"})
        self.assertEqual(center, [5, 1, 1])

    def test_cheap_source_transform_check_hides_stale_world_points(self):
        body = self.body(100, "body", (0, 0, 0))
        result = result_fixture()
        result["profile"]["settings"]["model"]["source"]["objects"] = [{"uuid": "body", "role": "body"}]
        self.context.scene.objects = [body]
        display = self.ui._cache_display(self.context, result, [{"id": "point"}])
        self.assertTrue(display.current())
        body.matrix_world = Matrix((3, 0, 0))
        self.assertFalse(display.current())
        self.assertEqual(display.points, [])
        self.ui.adapter.execute.assert_not_called()

    def test_repeat_role_uses_existing_pin_id_and_existing_world_depth(self):
        point = {"id": "existing", "role": "shoulder.L", "name": "Old name",
                 "world_position": [4, 5, 6], "locked": False}
        session = self.ui._Session(self.context, result_fixture(), [point], role="shoulder.L")
        self.assertEqual(session.landmark_id, "existing")
        self.assertEqual(session.initial, [4, 5, 6])
        session.place(self.region, self.view(), 10, 20, click=True)
        self.assertEqual(session.command()["command"], "landmark.move")
        self.assertEqual(session.command()["landmark_id"], "existing")
        session.close()

    def test_main_panel_exposes_guided_roles_and_keeps_cursor_out_of_normal_route(self):
        calls, labels = [], []
        class Layout:
            def box(self):
                return self
            def row(self, **kwargs):
                return self
            def label(self, **kwargs):
                labels.append(kwargs["text"])
            def prop(self, *args, **kwargs):
                pass
            def operator(self, identifier, **kwargs):
                operator = Fake()
                calls.append((identifier, kwargs, operator))
                return operator
        self.ui.draw_panel(Layout(), self.context, result_fixture()["profile"])
        guided = [call for call in calls if call[0] == "rig_studio.landmark_place"]
        self.assertEqual({call[2].role for call in guided}, set(self.ui.landmarks.ROLES))
        self.assertEqual(len(guided), 15)
        self.assertIn("Левое плечо", [call[1]["text"] for call in guided])
        self.assertFalse(any("Свободная точка у 3D-курсора" in text for text in labels))
        geometry = [call for call in calls if call[0] == "rig_studio.landmark_geometry"]
        self.assertEqual({call[2].role for call in geometry}, set(self.ui.landmarks.ROLES))
        self.assertFalse(any(call[0] == "rig_studio.landmark" for call in calls))

    def test_geometry_preview_requires_explicit_accept_and_uses_same_landmark_api(self):
        self.context.mode = "OBJECT"
        self.context.scene.cursor = Fake(location=(1.0, 2.0, 3.0))
        self.context.scene.rig_studio_geometry_method = "section_centroid"
        self.context.scene.rig_studio_geometry_axis = "Z"
        mesh = Fake(polygons=[Fake(index=0, select=True), Fake(index=1, select=False)])
        obj = Fake(type="MESH", data=mesh)
        obj.get = lambda key: "source-id"
        self.context.active_object = obj
        self.context.window_manager.invoke_props_dialog = Mock(return_value={"RUNNING_MODAL"})
        result = result_fixture()
        result["profile"]["settings"]["model"]["source"]["fingerprint"] = "f" * 64
        proposed = {"command": "landmark.accept_geometry", "character_id": "character",
                    "expected_revision": 7, "expected_scene_token": "token",
                    "role": "elbow.L", "expected_world_position": [4.0, 5.0, 6.0]}
        self.ui.adapter.execute.side_effect = [
            {"ok": True, "result": {"status": "suggested",
                                     "world_position": [4.0, 5.0, 6.0],
                                     "accept_command": proposed}},
            {"ok": True, "result": {}}]
        operator = self.ui.RIGSTUDIO_OT_landmark_geometry()
        operator.role = "elbow.L"
        with patch.object(self.ui, "_read", return_value=(result, [])):
            self.assertEqual(operator.invoke(self.context, Fake()), {"RUNNING_MODAL"})
        suggestion = self.ui.adapter.execute.call_args_list[0].args[0]
        self.assertEqual(suggestion["command"], "landmark.suggest_geometry")
        self.assertEqual(suggestion["selection"], {"object_uuid": "source-id", "polygon_indices": [0]})
        self.assertEqual(suggestion["query"], {"origin_world": [1.0, 2.0, 3.0],
                                                "normal_world": [0.0, 0.0, 1.0]})
        self.assertEqual(self.ui.adapter.execute.call_count, 1)
        self.assertIsNotNone(self.ui._GEOMETRY_DRAFT)
        self.assertEqual(operator.execute(self.context), {"FINISHED"})
        accepted = self.ui.adapter.execute.call_args_list[1].args[0]
        self.assertEqual(accepted["command"], "landmark.accept_geometry")
        self.assertEqual(accepted["name"], "Левый локоть")
        self.assertIsNone(self.ui._GEOMETRY_DRAFT)

    def test_geometry_unsupported_does_not_save(self):
        self.context.mode = "OBJECT"
        self.context.scene.cursor = Fake(location=(0.0, 0.0, 0.0))
        self.context.scene.rig_studio_geometry_method = "section_centroid"
        self.context.scene.rig_studio_geometry_axis = "Z"
        obj = Fake(type="MESH", data=Fake(polygons=[Fake(index=0, select=True)]))
        obj.get = lambda key: "source-id"
        self.context.active_object = obj
        result = result_fixture()
        result["profile"]["settings"]["model"]["source"]["fingerprint"] = "f" * 64
        self.ui.adapter.execute.return_value = {
            "ok": True, "result": {"status": "unsupported", "reason": "open section"}}
        operator = self.ui.RIGSTUDIO_OT_landmark_geometry()
        operator.role = "elbow.L"
        with patch.object(self.ui, "_read", return_value=(result, [])):
            self.assertEqual(operator.invoke(self.context, Fake()), {"CANCELLED"})
        self.ui.adapter.execute.assert_called_once()
        self.assertIsNone(self.ui._GEOMETRY_DRAFT)

    def test_ring_guide_forwards_only_selected_faces_and_accepts_guarded_command(self):
        self.context.mode = "OBJECT"
        self.context.scene.rig_studio_active_id = "character"
        obj = Fake(type="MESH", data=Fake(polygons=[Fake(index=2, select=True),
                                                        Fake(index=8, select=False),
                                                        Fake(index=11, select=True)]))
        obj.get = lambda key: "source-id"
        self.context.active_object = obj
        self.context.window_manager.invoke_props_dialog = Mock(return_value={"RUNNING_MODAL"})
        result = result_fixture()
        result["profile"]["settings"]["model"]["source"]["fingerprint"] = "f" * 64
        accepted = {"command": "region.accept_ring", "character_id": "character",
                    "expected_revision": 7, "expected_scene_token": "token",
                    "expected_source_fingerprint": "f" * 64,
                    "selection": {"object_uuid": "source-id", "polygon_indices": [2, 11]},
                    "expected_preview": {"boundary_centers": [[0, 0, 0], [0, 1, 0]]}}
        self.ui.adapter.execute.side_effect = [
            {"ok": True, "result": {"status": "suggested", "summary": "Две границы",
                                     "accept_command": accepted}},
            {"ok": True, "result": {}}]
        operator = self.ui.RIGSTUDIO_OT_region_ring()
        with patch.object(self.ui, "_read", return_value=(result, [])):
            self.assertEqual(operator.invoke(self.context, Fake()), {"RUNNING_MODAL"})
        preview = self.ui.adapter.execute.call_args_list[0].args[0]
        self.assertEqual(preview["command"], "region.preview_ring")
        self.assertEqual(preview["selection"], {"object_uuid": "source-id", "polygon_indices": [2, 11]})
        self.assertEqual(preview["expected_revision"], 7)
        self.assertEqual(operator.execute(self.context), {"FINISHED"})
        self.assertEqual(self.ui.adapter.execute.call_args_list[1].args[0], accepted)
        self.assertEqual(operator.report.call_args.args,
                         ({"INFO"}, "Геометрическая направляющая сохранена: Две границы"))

    def test_ring_guide_rejects_edge_only_selection_with_actionable_instruction(self):
        self.context.mode = "OBJECT"
        obj = Fake(type="MESH", data=Fake(polygons=[Fake(index=0, select=False)]))
        obj.get = lambda key: "source-id"
        self.context.active_object = obj
        operator = self.ui.RIGSTUDIO_OT_region_ring()
        self.assertEqual(operator.invoke(self.context, Fake()), {"CANCELLED"})
        self.assertIn("одного edge loop недостаточно", operator.report.call_args.args[1])
        self.ui.adapter.execute.assert_not_called()

    def test_locked_role_selects_visible_pin_without_starting_placement(self):
        point = {"id": "existing", "role": "shoulder.L", "name": "Old name",
                 "world_position": [4, 5, 6], "locked": True}
        operator = self.ui.RIGSTUDIO_OT_landmark_place()
        operator.role, operator.landmark_id = "shoulder.L", ""
        with patch.object(self.ui, "_read_preview", return_value=(result_fixture(), [point])):
            self.assertEqual(operator.invoke(self.context, Fake()), {"CANCELLED"})
        self.assertEqual(self.ui.selected(self.context, "character"), "existing")
        self.assertIsNotNone(self.ui._OVERLAY_HANDLE)
        self.context.window_manager.event_timer_add.assert_not_called()
        self.ui.adapter.execute.assert_not_called()

    def test_pin_click_miss_and_stale_display_pass_without_selection(self):
        self.ui._ACTIVE = None
        self.ui._OVERLAY_HANDLE = "draw"
        self.context.mode = "OBJECT"
        event = Fake(mouse_x=140, mouse_y=120)
        point = {"id": "existing", "locked": False}
        display = Fake(character_id="character", points=[point], current=Mock(return_value=True))
        operator = self.ui.RIGSTUDIO_OT_landmark_pin_click()
        with patch.object(self.ui.live_view, "_target", return_value=(None, None, self.region, Fake())), \
                patch.object(self.ui, "_display_for", return_value=display), \
                patch.object(self.ui, "_project", return_value={"existing": (10, 10)}):
            self.assertEqual(operator.invoke(self.context, event), {"PASS_THROUGH"})
            display.current.return_value = False
            self.assertEqual(operator.invoke(self.context, event), {"PASS_THROUGH"})
        self.assertEqual(self.ui.selected(self.context, "character"), "")

    def test_pin_click_locked_selects_but_unlocked_invokes_guided_modal(self):
        self.ui._ACTIVE = None
        self.ui._OVERLAY_HANDLE = "draw"
        self.context.mode = "OBJECT"
        point = {"id": "existing", "locked": True}
        display = Fake(character_id="character", points=[point], current=Mock(return_value=True))
        operator = self.ui.RIGSTUDIO_OT_landmark_pin_click()
        place = Mock()
        self.ui.bpy.ops = Fake(rig_studio=Fake(landmark_place=place))
        with patch.object(self.ui.live_view, "_target", return_value=(None, None, self.region, Fake())), \
                patch.object(self.ui, "_display_for", return_value=display), \
                patch.object(self.ui, "_project", return_value={"existing": (100, 100)}):
            self.assertEqual(operator.invoke(self.context, Fake(mouse_x=100, mouse_y=100)), {"FINISHED"})
            self.assertEqual(self.ui.selected(self.context, "character"), "existing")
            place.assert_not_called()
            point["locked"] = False
            self.assertEqual(operator.invoke(self.context, Fake(mouse_x=100, mouse_y=100)), {"FINISHED"})
        place.assert_called_once_with("INVOKE_DEFAULT", landmark_id="existing")
        self.ui.adapter.execute.assert_not_called()

    def test_pin_click_active_modal_passes_through_without_read(self):
        self.context.mode = "OBJECT"
        operator = self.ui.RIGSTUDIO_OT_landmark_pin_click()
        with patch.object(self.ui, "_display_for") as read:
            self.assertEqual(operator.invoke(self.context, Fake(mouse_x=100, mouse_y=100)), {"PASS_THROUGH"})
            read.assert_not_called()

    def test_pin_click_uses_exact_window_region_and_quad_view_target(self):
        self.ui._ACTIVE = None
        self.ui._OVERLAY_HANDLE = "draw"
        self.context.mode = "OBJECT"
        other = Fake(32, x=300, y=0, width=300, height=200, type="WINDOW")
        self.context.area.regions.append(other)
        point = {"id": "existing", "locked": True}
        display = Fake(character_id="character", points=[point], current=Mock(return_value=True))
        operator = self.ui.RIGSTUDIO_OT_landmark_pin_click()
        with patch.object(self.ui.live_view, "_target", return_value=(None, None, other, Fake())) as target, \
                patch.object(self.ui, "_display_for", return_value=display), \
                patch.object(self.ui, "_project", return_value={"existing": (20, 30)}) as project:
            self.assertEqual(operator.invoke(self.context, Fake(mouse_x=320, mouse_y=30)), {"FINISHED"})
        self.assertEqual(target.call_args.args[1]["region_id"], self.ui.runtime_id(other))
        self.assertIs(project.call_args.args[1], other)
        with patch.object(self.ui.live_view, "_target", side_effect=ValueError("stale")):
            self.assertEqual(operator.invoke(self.context, Fake(mouse_x=320, mouse_y=30)), {"PASS_THROUGH"})

    def test_pin_click_after_overlay_failure_passes_without_cached_pick(self):
        self.ui._ACTIVE = None
        self.context.mode = "OBJECT"
        self.ui._OVERLAY_HANDLE = None
        self.ui._OVERLAY_ERROR = "Ошибка показа меток: GPU failed"
        operator = self.ui.RIGSTUDIO_OT_landmark_pin_click()
        with patch.object(self.ui, "_display_for") as read, \
                patch.object(self.ui.live_view, "_target") as target:
            self.assertEqual(operator.invoke(self.context, Fake(mouse_x=100, mouse_y=100)), {"PASS_THROUGH"})
            read.assert_not_called()
            target.assert_not_called()
        self.assertEqual(self.ui.selected(self.context, "character"), "")

    def test_pin_keymap_twenty_lifecycles_only_removes_owned_items(self):
        class Items:
            def __init__(self):
                self.values = ["foreign"]
            def new(self, *args):
                item = Fake(*(), operator=args[0], type=args[1], value=args[2])
                self.values.append(item)
                return item
            def remove(self, item):
                self.values.remove(item)
        items = Items()
        keymap = Fake(keymap_items=items)
        new = Mock(return_value=keymap)
        self.context.window_manager.keyconfigs = Fake(addon=Fake(keymaps=Fake(new=new)))
        for _ in range(20):
            self.ui.register()
            self.ui.register()
            self.assertEqual(len(items.values), 2)
            self.assertEqual(items.values[1].operator, "rig_studio.landmark_pin_click")
            self.assertEqual((items.values[1].type, items.values[1].value), ("LEFTMOUSE", "PRESS"))
            self.ui.unregister()
            self.ui.unregister()
            self.assertEqual(items.values, ["foreign"])
        self.assertEqual(new.call_count, 20)

    def test_scene_toggle_cancels_draft_without_removing_persistent_overlay(self):
        self.ui._OVERLAY_HANDLE = "persistent"
        self.context.scene.rig_studio_show_points = False
        self.ui._show_update(self.context.scene, self.context)
        self.assertTrue(self.session.closed)
        self.assertEqual(self.ui._OVERLAY_HANDLE, "persistent")
        with patch.object(self.ui, "_display_for") as read:
            self.ui._draw()
            read.assert_not_called()

    def test_draw_error_releases_callback_and_timer_reports_visible_error(self):
        self.ui._OVERLAY_HANDLE = "persistent"
        self.ui._cache_display(self.context, result_fixture(), [])
        with patch.object(self.ui, "_project", side_effect=RuntimeError("GPU failed")), self.gpu()[3]:
            self.ui._draw()
        self.assertTrue(self.session.closed)
        self.assertIsNone(self.ui._OVERLAY_HANDLE)
        self.assertIn("GPU failed", self.ui._OVERLAY_ERROR)


if __name__ == "__main__":
    unittest.main()
