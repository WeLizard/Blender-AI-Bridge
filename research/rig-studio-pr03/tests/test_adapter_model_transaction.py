"""Model write failures traverse execute and preserve the host transaction."""
import copy
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from rig_studio import core, model
from test_fit_plan import profile_with_roles


class HostObject(dict):
    __hash__ = object.__hash__
    __eq__ = object.__eq__

    def __init__(self, name, *, selected=False, hidden=False):
        super().__init__()
        self._name, self.alive = name, True
        self.selected, self.hidden = selected, hidden
        self.hide_viewport = self.hide_render = self.hide_select = False
        self.data = NS(users=0, name=name)

    @property
    def name(self):
        if not self.alive:
            raise ReferenceError("StructRNA of type Object has been removed")
        return self._name

    def hide_get(self):
        return self.hidden

    def hide_set(self, value):
        self.hidden = value

    def select_get(self):
        return self.selected

    def select_set(self, value):
        self.selected = value


class HostObjects(list):
    active = None

    def get(self, name):
        return next((obj for obj in self if obj.name == name), None)

    def remove(self, obj, **_kwargs):
        super().remove(obj)
        obj.alive = False


class AdapterModelTransactionTests(unittest.TestCase):
    def setUp(self):
        handlers = ModuleType("bpy.app.handlers")
        handlers.persistent = lambda fn: fn
        self.bpy = ModuleType("bpy")
        self.bpy.app = NS(handlers=handlers)
        modules = patch.dict(sys.modules, {"bpy": self.bpy, "bpy.app.handlers": handlers})
        modules.start()
        self.addCleanup(modules.stop)
        spec = importlib.util.spec_from_file_location("rig_studio._model_adapter_test",
            Path(__file__).resolve().parents[1] / "rig_studio" / "adapter.py")
        self.adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.adapter)

    def test_partial_cleanup_keeps_committed_model_and_reports_warning(self):
        profile = profile_with_roles(0)
        cid = profile["id"]
        source = HostObject("Source")
        old = HostObject("Old working", selected=True)
        survivor = HostObject("Other old working")
        replacement = HostObject("Replacement")
        for obj in (old, survivor, replacement):
            obj[model.WORKING_OWNER_TAG] = cid
        objects = HostObjects([source, old, survivor, replacement])
        objects.active = old
        meshes = [obj.data for obj in objects]
        self.bpy.data = NS(objects=objects, meshes=meshes)
        store = core.empty_store()
        store["characters"][cid] = profile
        store["revision_high_water"][cid] = profile["revision"]
        original = core.dumps(store)
        context = NS(scene=NS(rig_studio_profiles=original, as_pointer=lambda: 9002),
                     selected_objects=[old],
                     view_layer=NS(objects=objects, update=lambda: None))
        token = self.adapter.execute({"command": "profile.read"}, context)["result"]["scene_token"]
        updated = copy.deepcopy(profile["settings"]["model"])
        updated["height"].update(measured_m=4, maximum_m=4)
        updated["target_height_m"] = 4
        transaction = {"sources": [source], "old_working": [old, survivor],
                       "working": [replacement], "tags": {},
                       "visibility": model._visibility_snapshot(objects, context),
                       "selection": model._selection_snapshot(context)}
        remove = objects.remove

        def fail_after_first_removal(obj, **kwargs):
            if obj is survivor:
                raise RuntimeError("injected cleanup failure")
            remove(obj, **kwargs)

        with patch.object(model, "set_height", return_value=(updated, transaction)), \
             patch.object(model, "current_model", return_value=updated), \
             patch.object(model, "rollback_registration", wraps=model.rollback_registration) as rollback, \
             patch.object(objects, "remove", side_effect=fail_after_first_removal):
            response = self.adapter.execute({"command": "model.set_height", "character_id": cid,
                "expected_revision": profile["revision"], "expected_scene_token": token,
                "target_height_m": 4}, context)

        self.assertTrue(response["ok"], response)
        self.assertTrue(response["result"]["cleanup_pending"])
        self.assertIn("injected cleanup failure", response["result"]["cleanup_warning"])
        self.assertEqual(response["result"]["working_objects"], [replacement.name])
        rollback.assert_not_called()
        self.assertFalse(old.alive)
        self.assertTrue(survivor.alive)
        self.assertNotIn(model.WORKING_OWNER_TAG, survivor)
        for obj in (source, survivor):
            self.assertTrue(obj.hidden)
            self.assertTrue(obj.hide_viewport)
            self.assertTrue(obj.hide_render)
        self.assertTrue(replacement.alive)
        self.assertEqual(replacement[model.WORKING_OWNER_TAG], cid)
        self.assertIs(objects.active, replacement)
        self.assertTrue(replacement.selected)
        read = self.adapter.execute({"command": "profile.read", "character_id": cid}, context)
        self.assertNotEqual(context.scene.rig_studio_profiles, original)
        self.assertNotEqual(read["result"]["scene_token"], token)
        self.assertEqual(read["result"]["profile"]["settings"]["model"], updated)
        core.validate_store(core.read_store(context.scene.rig_studio_profiles))

    def test_gui_reports_cleanup_warning_for_command_and_setup(self):
        from test_landmark_ui import load_ui, load_main_ui
        ui = load_main_ui(load_ui())
        payload = {"character_id": "new-character", "actual_height_m": 4,
                   "cleanup_pending": True, "cleanup_warning": "injected cleanup failure"}
        response = core.success(payload)
        context = NS(scene=NS(), selected_objects=[NS(type="MESH", name="Body")])
        ui.adapter.execute.return_value = response
        operator = NS(report=Mock())
        self.assertEqual(ui._run(operator, {"command": "model.refresh"}, context), {"FINISHED"})
        self.assertEqual(operator.report.call_args.args[0], {"WARNING"})
        self.assertIn(payload["cleanup_warning"], operator.report.call_args.args[1])

        create = ui.RIGSTUDIO_OT_create()
        create.report = Mock()
        create.name, create.export_target = "Character", "unity"
        create.body_name, create.selection_snapshot = "Body", "snapshot"
        create.target_height_cm = 400
        ui.adapter.execute.side_effect = [core.success({"scene_token": "token"}), response]
        with patch.object(ui, "_selection_snapshot", return_value=("snapshot", None)):
            self.assertEqual(create.execute(context), {"FINISHED"})
        self.assertEqual(context.scene.rig_studio_active_character, payload["character_id"])
        self.assertEqual(create.report.call_args.args[0], {"WARNING"})
        self.assertIn(payload["cleanup_warning"], create.report.call_args.args[1])

    def test_final_readback_failure_rolls_back_once_and_returns_original_error(self):
        profile = profile_with_roles(0)
        cid = profile["id"]
        source = HostObject("Source", hidden=True)
        source.hide_viewport = True
        source.hide_render = True
        old = HostObject("Old working", selected=True)
        old[model.WORKING_OWNER_TAG] = cid
        replacement = HostObject("Replacement")
        unrelated = HostObject("Artist selection", selected=True)
        objects = HostObjects([source, old, unrelated])
        objects.active = unrelated
        meshes = [source.data, old.data, unrelated.data]
        self.bpy.data = NS(objects=objects, meshes=meshes)
        store = core.empty_store()
        store["characters"][cid] = profile
        store["revision_high_water"][cid] = profile["revision"]
        original = core.dumps(store)
        context = NS(scene=NS(rig_studio_profiles=original, as_pointer=lambda: 9001),
                     selected_objects=[old, unrelated],
                     view_layer=NS(objects=objects, update=lambda: None))
        read = self.adapter.execute({"command": "profile.read", "character_id": cid}, context)
        token = read["result"]["scene_token"]
        visibility = model._visibility_snapshot(objects, context)
        selection = model._selection_snapshot(context)
        updated = copy.deepcopy(profile["settings"]["model"])
        updated["height"].update(measured_m=4, maximum_m=4)
        updated["target_height_m"] = 4
        transaction = {"sources": [source], "old_working": [old],
                       "working": [replacement], "tags": {},
                       "visibility": visibility, "selection": selection}

        def prepare(_command, ctx, current):
            model.current_model(current, ctx)
            objects.append(replacement)
            meshes.append(replacement.data)
            return updated, transaction

        def readback(current, _context):
            if current["revision"] > profile["revision"]:
                self.assertNotEqual(context.scene.rig_studio_profiles, original)
                self.assertTrue(old.hidden)
                self.assertNotIn(model.WORKING_OWNER_TAG, old)
                self.assertIs(objects.active, replacement)
                core.fail("injected_commit", "forced readback failure")
            return current["settings"]["model"]

        with patch.object(model, "set_height", side_effect=prepare), \
             patch.object(model, "current_model", side_effect=readback) as checked, \
             patch.object(model, "rollback_registration", wraps=model.rollback_registration) as rollback:
            response = self.adapter.execute({"command": "model.set_height", "character_id": cid,
                "expected_revision": profile["revision"], "expected_scene_token": token,
                "target_height_m": 4}, context)

        self.assertFalse(response["ok"])
        self.assertEqual(response["error"]["code"], "injected_commit")
        self.assertEqual(checked.call_count, 2)
        rollback.assert_called_once_with(transaction)
        self.assertEqual(context.scene.rig_studio_profiles, original)
        self.assertEqual(model._visibility_snapshot(objects, context), visibility)
        self.assertEqual(model._selection_snapshot(context), selection)
        self.assertEqual(old[model.WORKING_OWNER_TAG], cid)
        self.assertFalse(replacement.alive)
        self.assertEqual(len(objects), 3)
        self.assertEqual(len(meshes), 3)
        for obj in (source, old, unrelated):
            self.assertTrue(any(item is obj for item in objects))
            self.assertTrue(any(mesh is obj.data for mesh in meshes))
        restored = self.adapter.execute({"command": "profile.read", "character_id": cid}, context)
        self.assertEqual(restored["result"]["scene_token"], token)


if __name__ == "__main__":
    unittest.main()
