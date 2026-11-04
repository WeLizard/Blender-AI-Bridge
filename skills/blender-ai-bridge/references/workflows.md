# Workflows

## 1. Orient before touching anything

1. `get_capabilities` with a session id.
2. `scene_overview`.
3. If the task names an object, `scene_hierarchy` or `list_scene_meshes` and match by
   name and `session_uid`; names can drift (`.001`).
4. Check units, active scene, camera, frame and mode.
5. Use `inspect_api` when a Blender 5.2 signature is uncertain.

Do not run a "small test edit" just to see what happens. Query first.

## 2. Observe -> pick -> edit -> verify

```
observe_scene(view=scene_camera, channels=[rgb], consistency=live_revision_guarded)
pick_surface(observation, artifact, pixel, layer_policy=first_visible)
execute_bpy_script(code, label, diff_scope=[...])
observe_scene(...)
compare_observations(before, after, target_scope, channels, alignment=same_view_required,
                     allowed_changes=[...], protected_properties=[], task_criteria=[...])
```

Rules:

- Save `observation_id` and `artifact-<id>-source`.
- Pick before editing when the task is "move this vertex/lash/eye to that pixel".
- After editing, read `objects_modified` and `objects_modified_fields`.
- Re-observe; if the revision changed, the old observation is stale.
- For a visual claim, return the image and the observation id, not just the path.
- If `compare_observations` says `INCOMPARABLE_OBSERVATIONS`, re-observe with the
  same camera/resolution/frame; do not compare different views.

## 3. Rig and weights

```
inspect_rig(observation, rig_id, states=[rest, evaluated_pose],
            fields=[bones, axes, hierarchy, constraints, weights, shape_keys],
            mesh_ids=[...])
```

Check:

- deform vs non-deform bones (`bone.use_deform`);
- rest vs evaluated pose matrices;
- constraints and their targets/influence;
- weight sums near 1.0 and influence counts (glTF commonly clamps to 4);
- shape keys and their values;
- evaluated mesh via `execute_bpy_script(read_only=True)` if you need actual
  deformation evidence.

The current `inspect_rig` returns weight summaries, not a deformation-quality
verdict. Say "weights are summarized" rather than "the skin is correct".

## 4. FaceIt lash clean/smooth

If FaceIt raises `enum "BONE_SELECT" not found`:

- It is not a removed enum. `BONE_SELECT` is a dynamic item exposed only when the
  active object is an armature in **Pose Mode**.
- Make the armature active and enter Pose Mode, then run the FaceIt step.
- Alternative: call `bpy.ops.object.vertex_group_smooth` without
  `group_select_mode`, or with `ALL` / `BONE_DEFORM` (the latter needs an armature
  modifier).
- Do not patch Blender or blindly change `Bone.select` to `PoseBone.select`.

## 5. ComfyUI reference analysis

```
observe_scene(...) -> artifact-<id>-source
analyze_reference(artifact, analyses=[depth, normals], model_ids=[moge],
                  requested_use=visual_hypothesis, delivery=inline_image)
segment_reference(artifact, prompt="eye", model_ids=[sam3], delivery=inline_image)
```

- Depth is a relative preview, not metric. For metric use you need raw
  `MOGE_GEOMETRY` plus camera FOV, which is not exported yet.
- Normals are model-estimated, camera/view-space previews, not mesh normals.
- SAM3 masks are promptable and model-estimated.
- Check `jobs[].prompt_id`, per-image `sha256`, and provenance `model_estimated`.
- If ComfyUI is down or a model is missing, return `MODEL_UNAVAILABLE`.

## 6. Export validation

Before export:

1. Confirm units/scale and selection.
2. Check for non-manifold geometry, zero-area faces, unapplied scale and missing
   textures if the target requires it.
3. Export with `export_scene` to a new path; never overwrite the user's file.
4. Re-import into a temporary scene or inspect the file size/contents and report
   object/mesh/material counts. A successful operator call is not validation.

## 7. RigStudio handoff

Use `rig_studio_command` with RigStudio's public JSON API. Inspect the matching
profile, existing-rig or workflow state first, then pass its `expected_revision`
and corresponding scene/session/workflow token unchanged. Bridge `scene_revision`
is separate. Re-inspect after mutation; direct API calls do not push GUI undo.

For a face mesh intended for ARKit52, call `inspect_character_source` with the
specific rig and mesh before export. Require 52 channel checks and a successful
state restoration. `source_verdict=pass` is limited to the Blender source;
expression quality, exported GLB and target runtime remain separate checks.
After GLB/glTF export, call `inspect_glb_character` on the local artifact. Pass
`mesh_index` when the file has multiple meshes. Check actual POSITION deltas and
skin links, then reimport separately and inspect the character visually. The
artifact verdict alone does not certify the target engine.

## 8. Read-only inspection gaps

For gaps without dedicated inspection tools, use `execute_bpy_script(read_only=True)`
and return small JSON. This flag skips undo but cannot enforce read-only access;
check the scene revision and inspect critical properties after the call. The
bounded revision hash can miss sampled or unsupported changes. For example:

```python
import bpy
obj = bpy.data.objects.get("Head")
result = {
    "modifiers": [(m.name, m.type) for m in obj.modifiers],
    "groups": len(obj.vertex_groups),
}
```

For node trees, return node `bl_idname`, name, mute state and links by socket
identifier; do not dump every default value. For animation, use slotted Actions:
`action.layers`, `action.slots`, channelbags and NLA strips; `Action.fcurves` does
not exist in Blender 5.x. Report "inspected via script", not "native tool".

## 9. Context budget

- Orientation: one `scene_overview`, not a full `bpy.data` dump.
- Observation: 256–512 px; crop for detail.
- Edits: `diff_scope` and a clear `label`.
- Results: summarize counts/ids; attach only the images needed for the claim.
- If a response is huge, stop and request a narrower field set instead of pasting it
  into the conversation.
