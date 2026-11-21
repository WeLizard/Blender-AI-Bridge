"""Native GUI acceptance for reload_bridge: new code from disk is live without restarting Blender.

Isolated run (all bridge storage redirected, so the owner's MCP clients never see this instance):

  BLENDER_USER_RESOURCES=<tmp>/profile BAB_OUT=<tmp>/out \
  BLENDER_AI_BRIDGE_DISCOVERY_DIR=<tmp>/disc BLENDER_AI_BRIDGE_SLOT_ROOT=<tmp>/slots \
  BLENDER_AI_BRIDGE_CANDIDATE_ROOT=<tmp>/cand BLENDER_AI_BRIDGE_OPERATIONS_LOG=<tmp>/ops.jsonl \
  BLENDER_AI_BRIDGE_CREDENTIAL_FILE=<tmp>/cred.json BLENDER_AI_BRIDGE_SHARED_GPU_ROOT=<tmp>/gpu \
  (create <tmp>/profile first: if BLENDER_USER_RESOURCES does not exist Blender silently uses the
  normal user profile)
  blender --disable-autoexec --no-window-focus --python tests/reload_bridge_native.py

Copies addon/blender_ai_bridge into the isolated profile, enables it, edits one installed file,
calls reload_bridge(confirm=True) and checks that modules, server and tools are fresh.
"""
import json
import os
import shutil
import sys
import traceback
from pathlib import Path

import addon_utils
import bpy

SOURCE = Path(__file__).resolve().parents[1] / "addon" / "blender_ai_bridge"
OUT = Path(os.environ["BAB_OUT"])
OUT.mkdir(parents=True, exist_ok=True)
REPORT = {"checks": {}}
STATE = {}


def finish():
    REPORT["ok"] = bool(REPORT["checks"]) and all(REPORT["checks"].values()) and "error" not in REPORT
    (OUT / "reload_bridge.json").write_text(json.dumps(REPORT, indent=1, default=str), encoding="utf-8")
    bpy.ops.wm.quit_blender()


def step_install():
    try:
        target = Path(bpy.utils.user_resource("SCRIPTS", path="addons", create=True)) / "blender_ai_bridge"
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(SOURCE, target, ignore=shutil.ignore_patterns("__pycache__"))
        STATE["target"] = target
        REPORT["preloaded"] = {n: getattr(m, "__file__", None) for n, m in sys.modules.items() if n.startswith("blender_ai_bridge")}
        REPORT["sys_path"] = [p for p in sys.path if "addons" in p or "Roaming" in p]
        addon_utils.enable("blender_ai_bridge", default_set=True, persistent=True)
        REPORT["enabled_file"] = getattr(sys.modules.get("blender_ai_bridge"), "__file__", None)
        bpy.app.timers.register(step_reload, first_interval=3.0)
    except Exception:
        REPORT["error"] = traceback.format_exc()
        finish()


def step_reload():
    try:
        import importlib
        server = sys.modules["blender_ai_bridge.server"]
        tools = importlib.import_module("blender_ai_bridge.tools")  # the registry loads lazily
        REPORT["paths"] = {"tools": getattr(tools, "__file__", None), "target": str(STATE["target"]),
                           "loaded": sorted(n for n in sys.modules if n.startswith("blender_ai_bridge.tools."))[:80]}
        REPORT["before"] = {"port": server.STATE.get("port"), "instance": server.STATE.get("instance_id")}
        STATE["old_module"] = id(sys.modules["blender_ai_bridge.tools.garment"])
        REPORT["checks"]["server_started"] = bool(server.STATE.get("port"))
        REPORT["checks"]["new_tools_registered"] = {"reload_bridge", "check_weights", "garment_penetration",
                                                    "transfer_weights_robust"} <= set(tools.TOOLS)
        garment_file = STATE["target"] / "tools" / "garment.py"
        garment_file.write_text(garment_file.read_text(encoding="utf-8") + "\nRELOAD_MARKER = 42\n", encoding="utf-8")
        dry = sys.modules["blender_ai_bridge.tools.bridge_admin"].reload_bridge()
        REPORT["checks"]["dry_run_reports_versions"] = dry["scheduled"] is False and dry["version_on_disk"] == dry["running_version"]
        res = sys.modules["blender_ai_bridge.tools.bridge_admin"].reload_bridge(confirm=True)
        REPORT["checks"]["reload_scheduled"] = res["scheduled"] is True
        bpy.app.timers.register(step_verify, first_interval=4.0)
    except Exception:
        REPORT["error"] = traceback.format_exc()
        finish()


def step_verify():
    try:
        import importlib
        garment = importlib.import_module("blender_ai_bridge.tools.garment")
        server = sys.modules["blender_ai_bridge.server"]
        REPORT["after"] = {"port": server.STATE.get("port"), "instance": server.STATE.get("instance_id")}
        c = REPORT["checks"]
        c["module_reimported"] = id(garment) != STATE["old_module"]
        c["edited_file_is_live"] = getattr(garment, "RELOAD_MARKER", None) == 42
        c["server_restarted"] = bool(server.STATE.get("port")) and server.STATE.get("instance_id") != REPORT["before"]["instance"]
        c["addon_still_enabled"] = "blender_ai_bridge" in bpy.context.preferences.addons
        out = garment.check_weights(["Cube"])  # call_tool needs a credential; call the fresh module directly
        c["tools_work_after_reload"] = out["objects"][0]["object"] == "Cube"
        c["fresh_registry_has_tools"] = "reload_bridge" in importlib.import_module("blender_ai_bridge.tools").TOOLS
    except Exception:
        REPORT["error"] = traceback.format_exc()
    finish()


bpy.app.timers.register(step_install, first_interval=1.0)
