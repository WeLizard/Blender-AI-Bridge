"""Factory-only native audit regressions for data replacement and view-layer hide."""
from pathlib import Path
import json
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
import bpy
from blender_ai_bridge.tools import call_tool, script

checks = {}
def execute(code):
    result = call_tool("execute_bpy_script", {"code": "import bpy\n" + code, "read_only": True})
    body = result.get("structuredContent") or {}
    assert not result.get("isError") and body.get("success"), result
    return body
body = execute("obj=bpy.data.objects['Cube']\nobj.data=obj.data.copy()")
checks["same_geometry_data_replacement_detected"] = "data_identity" in body["objects_modified_fields"].get("Cube", [])
body = execute("bpy.data.objects['Cube'].hide_set(True)")
checks["view_layer_hide_detected"] = "view_layer_visibility" in body["objects_modified_fields"].get("Cube", [])
bpy.data.objects['Cube'].hide_set(False)
scene = bpy.data.scenes.new("OtherFixture")
mesh = bpy.data.meshes.new("OtherFixture")
obj = bpy.data.objects.new("OtherFixture", mesh)
scene.collection.objects.link(obj)
entry = script._object_fingerprint(obj)
checks["not_in_layer_explicit"] = entry.get("view_layer_visibility") == {"available": False, "reason": "not_in_current_view_layer"}
checks["current_layer_available"] = script._object_fingerprint(bpy.data.objects['Cube']).get("view_layer_visibility") == {"available": True, "hidden": False}
# A metadata identity change is evidence of replacement, not complete normals coverage.
print("SCRIPT_AUDIT_CHECKS " + json.dumps(checks, sort_keys=True))
assert all(checks.values()), checks
print("SCRIPT_AUDIT_OK")
