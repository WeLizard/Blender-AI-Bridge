"""Extension registry and guarded adapter dispatch, without a Blender process."""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import rig_studio
from rig_studio import core, extensions, model


class RegistryTests(unittest.TestCase):
    def tearDown(self):
        extensions.clear()

    def test_registration_rejects_collisions_and_invalid_fields(self):
        handler = lambda *_args: {}
        schema = {"required": ("source",), "optional": ("limit",)}
        extensions.register_command("suggest.skintokens.inspect", handler, schema, "read")
        self.assertEqual(extensions.command_names(), ("suggest.skintokens.inspect",))
        with self.assertRaises(ValueError):
            extensions.register_command("suggest.skintokens.inspect", handler, schema, "read")
        with self.assertRaises(ValueError):
            extensions.register_command("profile.read", handler, schema, "read")
        with self.assertRaises(ValueError):
            extensions.register_command("bad..name", handler, schema, "read")
        with self.assertRaises(ValueError):
            extensions.register_command("suggest.inspect", handler,
                                        {"required": ("character_id",), "optional": ()}, "read")
        with self.assertRaises(ValueError):
            extensions.register_command("suggest.inspect", handler, schema, "write")
        extensions.register_panel_section("rig_module", handler, order=20)
        extensions.register_panel_section("suggest", handler, order=10)
        self.assertEqual(tuple(section.section_id for section in extensions.panel_sections()),
                         ("suggest", "rig_module"))

    def test_builtin_uses_installed_extension_namespace(self):
        loaded = []
        module = SimpleNamespace(register_extension=lambda: loaded.append(True))
        with patch.object(extensions, "__package__", "bl_ext.example.rig_studio.rig_studio"), \
             patch("rig_studio.extensions.importlib.util.find_spec", return_value=object()) as found, \
             patch("rig_studio.extensions.importlib.import_module", return_value=module) as imported:
            extensions.load_builtins()
        name = "bl_ext.example.rig_studio.rig_studio.suggest.skintokens"
        found.assert_called_once_with(name)
        imported.assert_called_once_with(name)
        self.assertEqual(loaded, [True])

    def test_failed_ui_registration_unwinds_extension_state(self):
        undo = Mock()
        ui = SimpleNamespace(register=Mock(side_effect=RuntimeError("register failed")),
                             unregister=undo)
        with patch.dict(sys.modules, {"rig_studio.ui": ui}), \
             patch.object(extensions, "load_builtins") as load:
            load.side_effect = lambda: extensions.register_command(
                "suggest.test", lambda *_args: {}, {"required": (), "optional": ()}, "read")
            with self.assertRaisesRegex(RuntimeError, "register failed"):
                rig_studio.register()
        undo.assert_called_once()
        self.assertEqual(extensions.command_names(), ())


class AdapterExtensionTests(unittest.TestCase):
    def setUp(self):
        extensions.clear()
        handlers = ModuleType("bpy.app.handlers")
        handlers.persistent = lambda fn: fn
        bpy = ModuleType("bpy")
        bpy.app = SimpleNamespace(handlers=handlers)
        self.modules = patch.dict(sys.modules, {"bpy": bpy, "bpy.app.handlers": handlers})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.addCleanup(extensions.clear)
        spec = importlib.util.spec_from_file_location("rig_studio._extension_adapter_test",
            Path(__file__).resolve().parents[1] / "rig_studio" / "adapter.py")
        self.adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.adapter)
        store, response = core.apply(core.empty_store(), {"command": "profile.create", "name": "Pilot"})
        self.character_id = response["result"]["character_id"]
        self.context = SimpleNamespace(scene=SimpleNamespace(
            rig_studio_profiles=core.dumps(store), as_pointer=lambda: 1001))

    def command(self, name, **fields):
        read = self.adapter.execute({"command": "profile.read", "character_id": self.character_id},
                                    self.context)
        return dict(command=name, character_id=self.character_id,
                    expected_revision=read["result"]["profile"]["revision"],
                    expected_scene_token=read["result"]["scene_token"], **fields)

    def test_candidate_is_read_only_and_checks_all_guards(self):
        called = []
        def handler(context, profile, command, current_model):
            called.append(profile["revision"])
            profile["name"] = "mutated copy"
            return {"candidate": command["role"], "source": current_model["source"]}
        extensions.register_command("skintokens.candidate", handler,
            {"required": ("role",), "optional": ()}, "candidate")
        original = self.context.scene.rig_studio_profiles
        with patch.object(model, "current_model", return_value={"source": "checked"}) as check:
            good = self.adapter.execute(self.command("skintokens.candidate", role="shoulder.L"), self.context)
            self.assertEqual(good["result"], {"candidate": "shoulder.L", "source": "checked"})
            self.assertEqual(self.context.scene.rig_studio_profiles, original)
            missing = self.command("skintokens.candidate", role="shoulder.L")
            del missing["expected_scene_token"]
            self.assertEqual(self.adapter.execute(missing, self.context)["error"]["code"], "stale_session")
            stale = self.command("skintokens.candidate", role="shoulder.L")
            stale["expected_revision"] += 1
            self.assertEqual(self.adapter.execute(stale, self.context)["error"]["code"], "stale_revision")
            extra = self.command("skintokens.candidate", role="shoulder.L", unexpected=True)
            self.assertEqual(self.adapter.execute(extra, self.context)["error"]["code"], "schema")
        self.assertEqual(len(called), 1)
        check.assert_called_once()

    def test_profile_write_uses_core_update_and_snapshot(self):
        extensions.register_command("rig_module.record", lambda *_args: {"name": "Edited"},
                                    {"required": (), "optional": ()}, "profile_write")
        with patch.object(model, "current_model", return_value={"source": "checked"}):
            command = self.command("rig_module.record")
            result = self.adapter.execute(command, self.context)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["result"]["extension_command"], "rig_module.record")
            self.assertEqual(result["result"]["profile"]["name"], "Edited")
            stored = core.read_store(self.context.scene.rig_studio_profiles)
            self.assertEqual(stored["previous"][self.character_id]["name"], "Pilot")
            self.assertEqual(stored["journal"][-1]["command"], "profile.update")
            self.assertEqual(self.adapter.execute(command, self.context)["error"]["code"],
                             "stale_session")


if __name__ == "__main__":
    unittest.main()
