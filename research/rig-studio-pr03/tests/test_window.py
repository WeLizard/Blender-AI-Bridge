"""Pure host-boundary tests; live screenshots require an interactive Blender."""

import ctypes
from contextlib import nullcontext
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from ctypes import wintypes

from rig_studio import view, window
from rig_studio.core import StudioError


class Fake:
    def __init__(self, pointer, **attributes):
        self.pointer = pointer
        self.__dict__.update(attributes)

    def as_pointer(self):
        return self.pointer


class NativeCall:
    def __init__(self, callback):
        self.callback = callback

    def __call__(self, *args):
        return self.callback(*args)


class CaptureOp:
    def __init__(self, callback):
        self.callback = callback

    def get_rna_type(self):
        return object()

    def poll(self):
        return True

    def __call__(self, **kwargs):
        return self.callback(**kwargs)


def context_with_view():
    region = Fake(30, type="WINDOW", x=0, y=0, width=640, height=480)
    state = Fake(40, view_perspective="ORTHO", view_rotation=(1, 0, 0, 0),
                 view_location=(0, 0, 0), view_distance=5)
    area = Fake(20, type="VIEW_3D", x=0, y=0, width=640, height=480,
                regions=[region], spaces=Fake(21, active=Fake(22,
                    region_quadviews=[state] * 4, region_3d=state)))
    screen = Fake(10, name="Layout", areas=[area])
    blender_window = Fake(1, screen=screen, workspace=Fake(2, name="Rig Studio"),
                          scene=Fake(3, name="Scene"))
    context = Fake(0, window_manager=Fake(4, windows=[blender_window]))
    return context, blender_window, area


class WindowTests(unittest.TestCase):
    def test_runtime_ids_and_quad_inventory(self):
        context, blender_window, area = context_with_view()
        self.assertIs(window.resolve_window(context, "0x1"), blender_window)
        inventory = view.inspect(context)["windows"][0]["areas"][0]
        self.assertEqual(inventory["area_id"], "0x14")
        self.assertTrue(inventory["quad_view"])
        self.assertEqual(len(inventory["views"]), 4)
        self.assertEqual(inventory["views"][0]["rotation_wxyz"], [1.0, 0.0, 0.0, 0.0])
        self.assertIs(view._resolve_area(blender_window, "0x14")[0], area)

    def test_stale_window_and_area_rejected(self):
        context, blender_window, _ = context_with_view()
        with self.assertRaises(StudioError) as error:
            window.resolve_window(context, "0x9")
        self.assertEqual(error.exception.code, "stale_window")
        with self.assertRaises(StudioError) as error:
            view._resolve_area(blender_window, "0x9")
        self.assertEqual(error.exception.code, "stale_area")

    def test_restore_rejects_unknown_handle_before_win32_call(self):
        with patch.object(window.sys, "platform", "win32"), patch.object(window, "_os_windows", return_value=[]):
            with self.assertRaises(StudioError) as error:
                window.restore("0x1234")
        self.assertEqual(error.exception.code, "stale_window")

    def test_restore_distinguishes_focus_attempt_from_windows_acceptance(self):
        hwnd = "0x1234"
        original = {"hwnd": hwnd, "minimized": True, "visible": True}
        current = {"hwnd": hwnd, "minimized": False, "visible": True,
                   "foreground": False}
        def set_pid(_handle, pointer):
            ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD)).contents.value = os.getpid()
            return 1
        def set_class(_handle, buffer, _length):
            buffer.value = "GHOST_WindowClass"
            return len(buffer.value)
        user32 = types.SimpleNamespace(
            IsWindow=NativeCall(lambda _handle: True),
            GetWindowThreadProcessId=NativeCall(set_pid),
            GetClassNameW=NativeCall(set_class),
            ShowWindow=NativeCall(lambda _handle, _mode: True),
            SetForegroundWindow=NativeCall(lambda _handle: False),
        )
        with patch.object(window.sys, "platform", "win32"), patch.object(
                window, "_os_windows", side_effect=[[original], [current]]), patch(
                "ctypes.WinDLL", return_value=user32, create=True):
            result = window.restore()
        self.assertTrue(result["restore_succeeded"])
        self.assertTrue(result["focus_requested"])
        self.assertFalse(result["focus_request_accepted"])
        self.assertFalse(result["foreground"])
        self.assertTrue(result["visible"])

    def test_hidden_window_must_be_shown_and_visible_to_succeed(self):
        hwnd = "0x1234"
        original = {"hwnd": hwnd, "minimized": False, "visible": False}
        current = {"hwnd": hwnd, "minimized": False, "visible": False,
                   "foreground": False}
        show_modes = []
        def set_pid(_handle, pointer):
            ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD)).contents.value = os.getpid()
            return 1
        def set_class(_handle, buffer, _length):
            buffer.value = "GHOST_WindowClass"
            return len(buffer.value)
        user32 = types.SimpleNamespace(
            IsWindow=NativeCall(lambda _handle: True),
            GetWindowThreadProcessId=NativeCall(set_pid),
            GetClassNameW=NativeCall(set_class),
            ShowWindow=NativeCall(lambda _handle, mode: show_modes.append(mode)),
            SetForegroundWindow=NativeCall(lambda _handle: False),
        )
        with patch.object(window.sys, "platform", "win32"), patch.object(
                window, "_os_windows", side_effect=[[original], [current]]), patch(
                "ctypes.WinDLL", return_value=user32, create=True):
            result = window.restore()
        self.assertEqual(show_modes, [5])
        self.assertFalse(result["restore_succeeded"])
        self.assertFalse(result["visible"])

    def test_capture_requires_interactive_window(self):
        context, _, _ = context_with_view()
        fake_bpy = types.SimpleNamespace(app=types.SimpleNamespace(background=True))
        with patch.dict(sys.modules, {"bpy": fake_bpy}):
            with self.assertRaises(StudioError) as error:
                view.capture(context, {"window_id": "0x1", "area_id": "0x14",
                                       "path": "C:\\temp\\capture.png"})
        self.assertEqual(error.exception.code, "context")

    def test_capture_rejects_ambiguous_or_hidden_os_window(self):
        context, _, _ = context_with_view()
        fake_bpy = types.SimpleNamespace(app=types.SimpleNamespace(background=False))
        command = {"kind": "ui_window", "window_id": "0x1"}
        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, {"bpy": fake_bpy}):
            command["path"] = os.path.join(directory, "capture.png")
            cases = [
                ([{"minimized": True, "visible": True},
                  {"minimized": False, "visible": True}], "ambiguous_window"),
                ([{"minimized": False, "visible": False}], "window_hidden"),
                ([{"minimized": True, "visible": False}], "window_minimized"),
                ([{"minimized": False, "visible": False},
                  {"minimized": False, "visible": True}], "ambiguous_window"),
            ]
            for windows, expected in cases:
                with self.subTest(expected=expected, windows=windows), patch.object(
                        window, "_os_windows", return_value=windows):
                    with self.assertRaises(StudioError) as error:
                        view.capture(context, command)
                    self.assertEqual(error.exception.code, expected)
            self.assertFalse(os.path.exists(command["path"]))

    def test_quad_viewport_render_requires_ui_capture(self):
        context, _, _ = context_with_view()
        fake_bpy = types.SimpleNamespace(app=types.SimpleNamespace(background=False))
        with patch.dict(sys.modules, {"bpy": fake_bpy}):
            with self.assertRaises(StudioError) as error:
                view.capture(context, {"kind": "viewport_area", "window_id": "0x1",
                                       "area_id": "0x14", "path": "unused.png"})
        self.assertEqual(error.exception.code, "ambiguous_view")

    def test_dark_single_viewport_returns_low_information_metadata(self):
        context, _, area = context_with_view()
        area.spaces.active.region_quadviews = []
        context.temp_override = lambda **_kwargs: nullcontext()
        fake_bpy = types.SimpleNamespace(app=types.SimpleNamespace(background=False))
        def write_capture(_context, _window, _area, _region, path):
            with open(path, "wb") as file:
                file.write(b"capture")
        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, {"bpy": fake_bpy}), patch.object(
                window, "_os_windows", return_value=[{"minimized": False, "visible": True}]), patch.object(
                view, "_image_evidence", return_value={"nonblack_samples": 0, "width": 2, "height": 2}), patch.object(
                view, "_capture_viewport", side_effect=write_capture):
            path = os.path.join(directory, "dark.png")
            result = view.capture(context, {"kind": "viewport_area", "window_id": "0x1",
                                            "area_id": "0x14", "path": path})
            self.assertTrue(result["image"]["low_information"])
            self.assertTrue(os.path.isfile(path))

    def test_atomic_collision_never_clobbers_new_destination(self):
        context, _, _ = context_with_view()
        context.temp_override = lambda **_kwargs: nullcontext()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "capture.png")
            def screenshot(**kwargs):
                with open(kwargs["filepath"], "wb") as file:
                    file.write(b"capture")
                with open(path, "wb") as file:
                    file.write(b"other writer")
                return {"FINISHED"}
            fake_bpy = types.SimpleNamespace(app=types.SimpleNamespace(background=False),
                ops=types.SimpleNamespace(screen=types.SimpleNamespace(screenshot=CaptureOp(screenshot))))
            with patch.dict(sys.modules, {"bpy": fake_bpy}), patch.object(
                    window, "_os_windows", return_value=[{"minimized": False, "visible": True}]), patch.object(
                    view, "_image_evidence", return_value={"nonblack_samples": 1, "width": 2, "height": 2}):
                with self.assertRaises(StudioError) as error:
                    view.capture(context, {"kind": "ui_window", "window_id": "0x1", "path": path})
            self.assertEqual(error.exception.code, "file_exists")
            with open(path, "rb") as file:
                self.assertEqual(file.read(), b"other writer")
            self.assertFalse(any(name.startswith(".rig_studio_capture_") for name in os.listdir(directory)))

    def test_near_black_ui_capture_fails_without_publishing_file(self):
        context, _, _ = context_with_view()
        context.temp_override = lambda **_kwargs: nullcontext()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "capture.png")
            def screenshot(**kwargs):
                with open(kwargs["filepath"], "wb") as file:
                    file.write(b"dark capture")
                return {"FINISHED"}
            fake_bpy = types.SimpleNamespace(app=types.SimpleNamespace(background=False),
                ops=types.SimpleNamespace(screen=types.SimpleNamespace(screenshot=CaptureOp(screenshot))))
            with patch.dict(sys.modules, {"bpy": fake_bpy}), patch.object(
                    window, "_os_windows", return_value=[{"minimized": False, "visible": True}]), patch.object(
                    view, "_image_evidence", return_value={"nonblack_samples": 0}):
                with self.assertRaises(StudioError) as error:
                    view.capture(context, {"kind": "ui_window", "window_id": "0x1", "path": path})
            self.assertEqual(error.exception.code, "low_information")
            self.assertFalse(os.path.exists(path))
            self.assertFalse(any(name.startswith(".rig_studio_capture_") for name in os.listdir(directory)))

    def test_viewport_render_settings_restored_after_operator_error(self):
        context, blender_window, area = context_with_view()
        context.temp_override = lambda **_kwargs: nullcontext()
        settings = types.SimpleNamespace(media_type="VIDEO", file_format="FFMPEG", color_mode="RGBA")
        render = types.SimpleNamespace(filepath="original", resolution_x=800, resolution_y=600,
                                       resolution_percentage=42, image_settings=settings)
        blender_window.scene.render = render
        def fail(**_kwargs):
            raise RuntimeError("OpenGL failed")
        fake_bpy = types.SimpleNamespace(ops=types.SimpleNamespace(
            render=types.SimpleNamespace(opengl=CaptureOp(fail))))
        with patch.dict(sys.modules, {"bpy": fake_bpy}):
            with self.assertRaisesRegex(RuntimeError, "OpenGL failed"):
                view._capture_viewport(context, blender_window, area, area.regions[0], "new.png")
        self.assertEqual((render.filepath, render.resolution_x, render.resolution_y,
                          render.resolution_percentage), ("original", 800, 600, 42))
        self.assertEqual((settings.media_type, settings.file_format, settings.color_mode),
                         ("VIDEO", "FFMPEG", "RGBA"))


if __name__ == "__main__":
    unittest.main()
