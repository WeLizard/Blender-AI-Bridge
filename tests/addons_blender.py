"""Headless acceptance for add-on discovery, docs, preference values/writes and operator undo+diff.

Run: BLENDER_USER_SCRIPTS=<tmp> BLENDER_USER_CONFIG=<tmp> blender -b --disable-autoexec \
     --python-exit-code 1 --python tests/addons_blender.py
The test installs a throwaway add-on into BLENDER_USER_SCRIPTS, so that variable must point
to a temporary folder (never the owner's scripts folder).
"""
import json
import os
import sys
from pathlib import Path

import addon_utils
import bpy

ADDON = Path(__file__).resolve().parents[1] / "addon"
sys.path.insert(0, str(ADDON))

FAKE = "bab_fake_addon"
INIT = '''"""Fake add-on for bridge tests: adds an empty."""
bl_info = {"name": "BAB Fake", "version": (1, 2, 3), "blender": (4, 2, 0), "description": "test add-on",
           "doc_url": "https://example.invalid/docs", "category": "Object"}
import bpy

class BABFakePrefs(bpy.types.AddonPreferences):
    bl_idname = __name__
    level: bpy.props.IntProperty(default=3)
    label_text: bpy.props.StringProperty(default="hello")
    api_key: bpy.props.StringProperty(default="sk-should-not-leak")

class BABFakeAddEmpty(bpy.types.Operator):
    bl_idname = "bab_fake.add_empty"
    bl_label = "Add fake empty"
    bl_options = {"REGISTER", "UNDO"}
    name: bpy.props.StringProperty(default="FakeEmpty")
    def execute(self, context):
        obj = bpy.data.objects.new(self.name, None)
        context.scene.collection.objects.link(obj)
        return {"FINISHED"}

def register():
    bpy.utils.register_class(BABFakePrefs)
    bpy.utils.register_class(BABFakeAddEmpty)

def unregister():
    bpy.utils.unregister_class(BABFakeAddEmpty)
    bpy.utils.unregister_class(BABFakePrefs)
'''


def main():
    scripts = os.environ.get("BLENDER_USER_SCRIPTS")
    if not scripts or "temp" not in scripts.lower() and "tmp" not in scripts.lower():
        print("ADDONS_FAIL BLENDER_USER_SCRIPTS must point to a temporary folder")
        sys.exit(1)
    package = Path(scripts) / "addons" / FAKE
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text(INIT, encoding="utf-8")
    (package / "README.md").write_text("# BAB Fake\nUse bab_fake.add_empty to add an empty.\n", encoding="utf-8")
    bpy.utils.refresh_script_paths()
    addon_utils.modules(refresh=True)

    from blender_ai_bridge import revision_context
    from blender_ai_bridge.tools import addons
    revision_context.initialize("addons-test-epoch")
    checks = {}

    listed = addons.list_addons(query="bab_fake", include_disabled=True)
    row = next((a for a in listed["addons"] if a["module"] == FAKE), None)
    checks["disabled_addon_visible"] = row is not None and row["enabled"] is False and row["name"] == "BAB Fake"
    hidden = addons.list_addons(query="bab_fake")
    checks["default_lists_enabled_only"] = all(a["module"] != FAKE for a in hidden["addons"])

    if addon_utils.enable(FAKE, default_set=True, handle_error=lambda exc: print("ADDONS_ENABLE_ERROR", exc)) is None:
        print("ADDONS_FAIL fake add-on did not enable; sys.path:", [p for p in sys.path if "bab_scripts" in p])
        sys.exit(1)
    listed = addons.list_addons(query="bab_fake", include_disabled=True)
    row = next((a for a in listed["addons"] if a["module"] == FAKE), None)
    checks["enabled_flag_after_enable"] = row is not None and row["enabled"] is True and list(row["version"]) == [1, 2, 3]

    info = addons.inspect_addon(module=FAKE)
    values = info["preference_values"]
    checks["pref_values_read"] = values.get("level") == 3 and values.get("label_text") == "hello"
    checks["secret_redacted"] = values.get("api_key", {}).get("redacted") is True and "sk-should" not in json.dumps(info)
    checks["docs_readme"] = "bab_fake.add_empty" in info["docs"].get("readme", "")
    checks["docs_docstring_and_url"] = "Fake add-on" in info["docs"].get("docstring", "") and bool(info["docs"].get("doc_url"))

    prefs = bpy.context.preferences.addons[FAKE].preferences
    dry = addons.set_addon_preferences(module=FAKE, values={"level": 7})
    checks["write_requires_confirm"] = dry["applied"] is False and prefs.level == 3
    done = addons.set_addon_preferences(module=FAKE, values={"level": 7, "label_text": "bye"}, confirm=True)
    checks["write_with_confirm"] = done["applied"] is True and prefs.level == 7 and prefs.label_text == "bye"
    for name, bad in (("secret_write_refused", {"api_key": "x"}), ("unknown_key_refused", {"nope": 1})):
        try:
            addons.set_addon_preferences(module=FAKE, values=bad, confirm=True)
            checks[name] = False
        except Exception:
            checks[name] = True
    # the bridge's own trust settings (workspace folder, co-editing) are the owner's
    from blender_ai_bridge import prefs as bridge_prefs
    try:
        addons.set_addon_preferences(module=bridge_prefs.PACKAGE, values={"live_coedit": True}, confirm=True)
        checks["bridge_own_prefs_refused"] = False
    except Exception as exc:
        checks["bridge_own_prefs_refused"] = "owner" in str(exc)

    out = addons.call_addon_operator("bab_fake.add_empty", {"name": "FakeEmptyA"}, label="fake add")
    checks["operator_finished"] = out["result"] == ["FINISHED"]
    checks["operator_diff_created"] = "FakeEmptyA" in out["diff"]["created"] and out["changes_detected"] is True
    checks["operator_undo_policy"] = out["undo_policy"] == "checkpoint" and isinstance(out["undo_pushed"], bool)
    out = addons.call_addon_operator("bab_fake.add_empty", {"name": "FakeEmptyB"}, no_undo=True)
    checks["operator_no_undo"] = out["undo_policy"] == "skip" and out["undo_pushed"] is False

    from blender_ai_bridge.tools import TOOLS
    from blender_ai_bridge import effect_manifest
    checks["registered_and_declared"] = "set_addon_preferences" in TOOLS and "set_addon_preferences" in effect_manifest.MANIFEST

    addon_utils.disable(FAKE, default_set=True)
    print("ADDONS_CHECKS " + json.dumps(checks, sort_keys=True))
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        print("ADDONS_FAIL " + json.dumps(failed))
        sys.exit(1)
    print("ADDONS_OK")


main()
