"""Disposable facial evidence smoke; run sequentially in factory-startup host."""
import argparse
import importlib
import json
from pathlib import Path
import sys
import uuid

import bpy


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--addon-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    sys.path.insert(0, str(args.addon_root.resolve().parent))
    inventory = importlib.import_module(args.addon_root.name + ".face_inventory")
    model = importlib.import_module(args.addon_root.name + ".model")
    bpy.ops.mesh.primitive_cube_add()
    obj = bpy.context.object
    source_uuid = str(uuid.uuid4())
    obj[model.UUID_TAG] = source_uuid
    source = {"objects": [{"uuid": source_uuid, "role": "body"}]}
    obj.shape_key_add(name="Basis")
    smile = obj.shape_key_add(name="Smile")
    smile.data[0].co.x += .15
    smile.slider_min, smile.slider_max, smile.vertex_group = -.5, 1.5, "Mask"
    smile.value = 0.
    smile.keyframe_insert("value", frame=1)
    smile.value = .7
    smile.keyframe_insert("value", frame=10)
    obj["animated_property"] = .2
    obj.keyframe_insert('["animated_property"]', frame=1)
    obj.data["animated_property"] = .2
    obj.data.keyframe_insert('["animated_property"]', frame=1)
    driver = obj.data.shape_keys.driver_add('key_blocks["Smile"].slider_max')
    driver.driver.expression = "1.5"
    action = obj.data.shape_keys.animation_data.action
    track = obj.data.shape_keys.animation_data.nla_tracks.new()
    track.strips.new("Saved expression", 20, action)
    bpy.context.scene.frame_set(1)

    def state():
        return {"frame": bpy.context.scene.frame_current,
                "selection": [item.name for item in bpy.context.selected_objects],
                "active": bpy.context.view_layer.objects.active.name,
                "objects": len(bpy.data.objects), "meshes": len(bpy.data.meshes),
                "actions": len(bpy.data.actions), "keys": len(bpy.data.shape_keys),
                "value": smile.value, "coordinates": [list(point.co) for point in smile.data]}

    before = state()
    first = inventory.collect(source)
    assert state() == before, "Inventory changed author state"
    assert first == inventory.collect(source), "Evidence is not deterministic"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(first, indent=2, ensure_ascii=False), encoding="utf8")
    assert [row["path"] for row in first["unsupported"]] == [
        "sources." + source_uuid + ".keys.metadata"], first["unsupported"]
    assert "mapping apply" in first["unsupported"][0]["reason"]
    assert first["inventory"][source_uuid]["shape_keys"] == ["Basis", "Smile"]
    old = first["source_evidence"]["fingerprint"]
    bpy.context.scene.frame_set(5)
    changed_frame = inventory.collect(source)
    assert old == changed_frame["source_evidence"]["fingerprint"], "Frame changed structural evidence"
    assert first["evaluation"] != changed_frame["evaluation"]
    smile.data[0].co.x += .1
    assert old != inventory.collect(source)["source_evidence"]["fingerprint"]
    old = inventory.collect(source)["source_evidence"]["fingerprint"]
    driver.driver.expression = "1.7"
    assert old != inventory.collect(source)["source_evidence"]["fingerprint"]
    old = inventory.collect(source)["source_evidence"]["fingerprint"]
    track.mute = True
    assert old != inventory.collect(source)["source_evidence"]["fingerprint"]
    old = inventory.collect(source)["source_evidence"]["fingerprint"]
    if hasattr(action, "layers") and len(action.layers):
        curves = action.layers[0].strips[0].channelbags[0].fcurves
    else:
        curves = action.fcurves
    curves[0].keyframe_points[0].co.y += .1
    assert old != inventory.collect(source)["source_evidence"]["fingerprint"]
    print("RS5_FACE_INVENTORY_SMOKE_OK", bpy.app.version_string)


if __name__ == "__main__":
    main()
