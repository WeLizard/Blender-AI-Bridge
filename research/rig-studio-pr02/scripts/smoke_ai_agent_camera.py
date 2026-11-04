"""Run from a disposable Blender instance; optionally import an FBX as source.

blender --factory-startup --background --python scripts/smoke_ai_agent_camera.py -- /path/to/model.fbx
Does not write or save the .blend. GPU capture needs an interactive Blender window.
"""
import bpy
import sys

from rig_studio import adapter


source = sys.argv[sys.argv.index("--") + 1] if "--" in sys.argv and sys.argv.index("--") + 1 < len(sys.argv) else None
if source:
    try:
        bpy.ops.import_scene.fbx(filepath=source)
    except (AttributeError, RuntimeError):
        bpy.ops.wm.fbx_import(filepath=source)
else:
    bpy.ops.mesh.primitive_cube_add(size=2)

scene = bpy.context.scene
before_objects = {obj.as_pointer() for obj in scene.objects}
before_camera = scene.camera
before_render = (scene.render.filepath, scene.render.resolution_x,
                 scene.render.resolution_y, scene.render.resolution_percentage)
for axis in ("FRONT", "SIDE", "BACK"):
    result = adapter.execute({"command": "camera.frame", "axis": axis,
                              "projection": "ORTHO", "width": 768, "height": 768})
    assert result["ok"], result
    assert result["result"]["projection"] == "ORTHO", result
assert {obj.as_pointer() for obj in scene.objects} == before_objects, "Artist scene objects changed"
assert scene.camera == before_camera, "User camera changed"
assert before_render == (scene.render.filepath, scene.render.resolution_x,
                         scene.render.resolution_y, scene.render.resolution_percentage), "Render settings changed"
result = adapter.execute({"command": "camera.measure", "a": [0, 0, 0], "b": [0, 0, 1]})
assert result["ok"], result
assert result["result"]["distance_m"] > 0
print("AI_AGENT camera smoke PASS; source:", source or "cube")
