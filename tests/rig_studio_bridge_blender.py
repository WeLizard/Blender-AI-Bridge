"""Headless integration of the Bridge tool with RigStudio's public JSON API."""

import json
import sys
from pathlib import Path

import addon_utils
import bpy

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "RigStudio"))
sys.path.insert(0, str(ROOT / "blender-ai-bridge" / "addon"))


def main():
    enabled = addon_utils.enable("rig_studio", default_set=True, persistent=False)
    if enabled is None or "rig_studio" not in bpy.context.preferences.addons:
        raise RuntimeError("RigStudio could not be enabled in the isolated Blender process")
    from blender_ai_bridge import tools

    capabilities = tools.call_tool("rig_studio_command", {"command": {"command": "capabilities"}})
    workflow = tools.call_tool("rig_studio_command", {"command": {"command": "workflow.inspect"}})
    cap = capabilities["structuredContent"]
    state = workflow["structuredContent"]
    assert cap["ok"] and cap["api_version"] == 1 and "rigify" in cap["result"], cap
    assert state["ok"] and state["result"]["exists"] is False
    assert state["result"]["workflow_token"]
    print("RIG_STUDIO_BRIDGE_OK " + json.dumps({
        "api_version": cap["api_version"], "workflow_revision": state["result"]["revision"],
        "is_error": workflow["isError"],
    }))


if __name__ == "__main__":
    main()
