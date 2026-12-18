# Tool call shapes

All examples assume a running Blender bridge and a registered session:

```json
{"name": "get_capabilities", "arguments": {"session_id": "agent-1"}}
```

Contract tools validate their input against `tools_contract.json`. Unknown fields,
missing nested fields, wrong enums and `additionalProperties` violations return
`INVALID_INPUT` with a `violations` list.

## Proxy instance and scene selection

```json
{"name": "bridge_list_instances", "arguments": {}}
{"name": "bridge_select_instance", "arguments": {"instance_id": "<id>"}}
{"name": "bridge_release_instance", "arguments": {}}
{"name": "bridge_pin_scene", "arguments": {"scene_name": "Scene"}}
{"name": "bridge_release_scene", "arguments": {}}
{"name": "bridge_call_status", "arguments": {"call_id": "<32 hex characters>"}}
```

These tools live in the stdio proxy, not the add-on. Use instance selection when
several Blender bridges are running; bridge tool calls target the selected instance.
`bridge_pin_scene` makes subsequent bridge calls on this connection run with that
scene in `bpy.context.scene`; it does not switch the Blender window, requires the
scene to exist, and operator-heavy tools may still use the window scene. The pin is
saved per bridge instance and restored after a proxy restart; `bridge_release_scene`
clears and removes it. Pins are per MCP connection/instance and do not touch scene
data. If no
instance is selected and several are healthy, bridge calls fail until you select
one. `--instance <id>` is the static CLI equivalent.

## Orientation

```json
{"name": "scene_overview", "arguments": {}}
{"name": "scene_hierarchy", "arguments": {"max_depth": 3}}
{"name": "scene_graph_query", "arguments": {"relation": "descendants", "object_id": "Root", "max_depth": 3}}
{"name": "list_scene_meshes", "arguments": {"selected_only": false}}
{"name": "get_object_details", "arguments": {"names": ["Head", "Eye_L"]}}
```

`scene_overview` returns `roots[].object_id`, `roots[].session_uid`, armatures,
active/selected objects, camera, units and render settings. Use it before any edit.

## Observation

```json
{
  "name": "observe_scene",
  "arguments": {
    "session_id": "agent-1",
    "view": {
      "kind": "scene_camera",
      "camera_id": "Camera",
      "resolution": {"width": 512, "height": 384}
    },
    "channels": ["rgb"],
    "consistency": "live_revision_guarded",
    "allow_partial": true,
    "delivery": {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"},
    "scope": {"object_ids": ["Head"]}
  }
}
```

For a diagnostic view without a scene camera:

```json
{
  "view": {
    "kind": "diagnostic",
    "projection": "perspective",
    "resolution": {"width": 512, "height": 512},
    "target_object_ids": ["Head"]
  }
}
```

`current_viewport` is not implemented. `direction_world` is not implemented.
`scene_camera` requires `camera_id`; `diagnostic` does not.

## Inspect

```json
{
  "name": "inspect_object",
  "arguments": {
    "observation": {"observation_id": "<id>", "access_mode": "live_if_unchanged"},
    "object_id": "Head",
    "fields": ["geometry", "modifiers", "materials", "shape_keys"],
    "geometry_state": "both"
  }
}
```

```json
{
  "name": "inspect_rig",
  "arguments": {
    "observation": {"observation_id": "<id>", "access_mode": "live_if_unchanged"},
    "rig_id": "Rig",
    "states": ["rest", "evaluated_pose"],
    "fields": ["bones", "axes", "hierarchy", "constraints", "weights", "shape_keys"],
    "mesh_ids": ["Head", "Eye_L", "Eye_R"]
  }
}
```

`inspect_object` currently returns authored and evaluated data together; component
ids are echoed, not resolved. `inspect_rig` returns matrices/constraints and weight
summaries, but not deformation-quality evidence.

```json
{
  "name": "measure_geometry",
  "arguments": {
    "observation": {"observation_id": "<id>", "access_mode": "live_if_unchanged"},
    "operation": "distance",
    "scope": {"object_ids": ["Lash_L"]},
    "other_scope": {"object_ids": ["Face"]},
    "geometry_state": "evaluated",
    "tolerance_spec_id": null
  }
}
```

Only `distance` and `intersection` are implemented. `section`, `nearest_surface`
and `local_surface` return `CAPABILITY_UNAVAILABLE`. `plane`, `point_refs` and
`component_ids` are accepted by the schema but not resolved yet.

```json
{"name": "inspect_mesh_seams", "arguments": {"object_id": "Head", "uv_set": "", "max_edges": 200}}
{"name": "inspect_evaluated_mesh", "arguments": {"object_id": "Head", "uv_set": "", "max_edges": 200}}
{"name": "inspect_uv_map", "arguments": {"object_id": "Head", "uv_set": "", "tolerance": 0.000001}}
```

`inspect_mesh_seams` reports marked seam, boundary and non-manifold edges, plus
UV-discontinuity edges per UV layer. `inspect_evaluated_mesh` runs the edge/UV
analysis on the evaluated post-modifier mesh and returns evaluated counts/stats;
`source_mapping` is `index_preserved` only when evaluated counts match the authored mesh; otherwise it is `unavailable` across topology-changing modifiers. In that case `source_surface_map` gives a bounded nearest-authored-surface sample (`method: nearest_authored_surface`, `exact: false`, source polygon/vertices, distance stats); it is approximate and not a stable source index. `source_map_sample` controls the sample budget (0 disables). `inspect_uv_map`
reports per-layer bounds, UV area and area ratio, island count, degenerate/outside
polygons and UV-seam counts. The authored tools never read the evaluated mesh.
Islands are welded by equal UV coordinates.

```json
{"name": "inspect_uv_overlap", "arguments": {"object_id": "Head", "uv_set": "", "resolution": 256, "max_pairs": 100}}
{"name": "inspect_uv_metrics", "arguments": {"object_id": "Head", "uv_set": "", "texel_resolution": 4096}}
{"name": "inspect_uv_artifacts", "arguments": {"object_id": "Head", "uv_set": "FacePaint", "resolution": 512}}
```

`inspect_uv_overlap` samples UV cell centres and reports occupied/overlap cells, an
overlap-area estimate, overlap fraction and overlapping polygon pairs. It is
bounded by a cell budget and may return `status: "partial"` when truncated.
`inspect_uv_metrics` clips UV triangles from different polygons for exact overlap
area/pairs, and reports UV/world area and texel density
(`sqrt(UV area / world area) * texel_resolution`) within triangle/pair budgets.
Self-overlap within one polygon is excluded.

### Texture against form

```json
{"name": "inspect_texture_alignment", "arguments": {"object_id": "Sweater"}}
{"name": "inspect_texture_alignment", "arguments": {"object_id": "Jacket", "look_for": "details", "detail_size": 0.02}}
{"name": "inspect_texture_alignment", "arguments": {"object_id": "Sweater", "form_lines": [22], "pictures": 1, "overview": false}}
{"name": "inspect_texture_alignment", "arguments": {"object_id": "Sweater", "scope": "selected_faces", "corridor": 0.02, "max_seconds": 60}}
```

One call scans the object and finds everything itself: you name the object and read the
answer. It runs two scans (`look_for`: `both` by default, `lines`, `details`; `lines`
when `form_lines` is given). The line scan takes form lines from creases of the evaluated
mesh and texture lines from the image feeding Base Color, and measures each pair along the
surface. The detail scan finds small raised or sunk parts of the mesh (a button, a buckle)
and compact patches of paint, pairs them and measures how far each paint lies off its
relief. Lengths are world units (`units.world_unit_in_metres` converts them).

- `findings[]`: `relation` is `coincident` (within `offset.tolerance` almost everywhere),
  `parallel_offset` (apart by a steady distance), `meets_and_departs` (together in places,
  apart in others) or `varying_offset`. `offset.min/median/max` are signed: positive means
  the texture line lies toward `offset.plus_side` (a world direction) from the form line.
  `segments[]` are runs along the form line by state (`coincident`, `texture_toward_plus`,
  `texture_toward_minus`, `no_texture_line`); a run without a texture line is never bridged.
  `stations[]` give `form_point`, `texture_point` and the address of the texture point:
  `triangle` and `polygon` of the evaluated mesh, `barycentric`, `uv`. The station list
  always includes the farthest and the nearest one.
- `form_line`: `kind` ridge or valley, `closed`, `length`, `angle_degrees`,
  `soft_fold_width` (0 for a sharp edge), `uv_seam_fraction` (1 when the line is a UV seam:
  a thin texture line exactly on it is usually seam bleed). `texture_line.kind` is
  `boundary` or `thin_line`; `delta_e` is the colour difference between the two sides,
  `pattern_change` the largest log ratio of pattern measures, `evidence` how much the line
  stands out summed along its length.
- `form_lines.listed[].state`: `texture_line_found`, `texture_line_nearer_another_form_line`,
  `no_texture_line_in_corridor`, `seen_beside_a_longer_line_no_texture_line`, `not_examined`,
  `not_chosen`. Line indices stay valid for the same object state, scope and options, so a
  second call with `form_lines: [n]` examines only that line. A texture line still goes to
  the form line it runs nearest to, chosen or not: a bevel has two edges, and asking about
  the far one returns the finding on the near one with yours in `other_form_lines` (its
  own offset is there). With `scope: "selected_faces"` an edge on the border of the
  selection counts, and the corridor around it is searched beyond the selection.
- `details.listed[]` holds the details, what is out of place first (`details.count` and
  `details.by_class` cover all of them, `max_details` limits the list). `class` is
  `relief_with_paint`, `relief_only` or `paint_only`. `relief` gives `kind` (`raised` or
  `sunk`), `height` above the surface around it, `width`, `length`, `area`. `paint` gives
  `delta_e` from the colour around it, `colour`, `colour_around`, `brightness_ratio`,
  `kind` (`shade`: the same hue, between a quarter and four times as bright; otherwise
  `colour`), `edge_width` and its size. Both carry `at`: world `point`, `triangle`,
  `polygon`, `barycentric`, `uv`.
- A `relief_with_paint` detail has `relation`: `in_place`, `shifted`, or `different_shape`
  (the outlines do not match even when laid over each other). `shift.vector` runs from the
  middle of the relief to the middle of its paint along the surface; `shift.distance` is
  its length, `shift.relative` that length in widths of the relief, `shift.tolerance` what
  still counts as in place. `overlap` says how much the two outlines coincide as they lie
  and after the paint is moved back.
- A `paint_only` detail has `reading`: `shade_without_cause_in_form` (a soft patch of the
  same hue with no step in the shape beside it: light or shadow that exists only in the
  picture, a candidate for baked-in lighting), `shade_beside_a_step` (the same with a step
  beside it that can cast it) or `patch_without_relief` (printed: sharp, of another hue, or
  much darker). `form.height_under_paint` and `form.step_beside` are the numbers behind it.
  A reading is a sign to look at, not a verdict.
- `details.searched` says what was covered: `detail_sizes` (the smallest and the largest
  detail the scan could see: lower `detail_size` to find smaller ones), charts read, the
  share of the surface seen square-on, candidates and how many a closer look did not
  confirm.
- `images[]` names each PNG by `role` and by `finding` or `detail`: `overview`, `strip`,
  `surface` for lines, `detail_overview` and `detail` for details. In the strip, left to
  right runs along the form line and its plus side is at the top; the record gives the size
  of one pixel along and across. A detail picture is square-on: Base Color on the left, the
  relief lit from the upper left on the right, the relief outlined in yellow and the paint
  in red on both.
- `status: "partial"` means `max_seconds` ran out. With both scans the details get at most
  half of it and the lines the rest. `form_lines.by_state.not_examined` counts the lines
  that are left; `details.stopped_by_time_limit` and `details.searched.not_measured` say the
  same for details. Narrow with `scope`, `look_for` or `form_lines`, or raise the limit.
- `overlay: true` draws both lines, and a ring round every listed relief (yellow) and paint
  (red) labelled `d<id>`, in the viewport (layers `texture_alignment_form`,
  `texture_alignment_texture`; clear with `overlay_clear`) and needs a write lease.

It reads one Base Color image per material, refuses Edit Mode, and reports a material it
cannot read in `materials[].state`. It never says which side is wrong. Limits of the
detail scan: paint weaker than about 4 units of CIELAB against its surroundings is not
found, so a button with faint paint is `relief_only`; a shadow painted right beside a
relief can pair with it and read as shifted paint, so look at the picture; folds of cloth
and other bumps appear as `relief_only`; a corner between large flat faces is not a detail.

`inspect_uv_artifacts` reads exactly the existing authored `uv_set`. It returns the
polygon layout and relative UV area stretch as inline PNGs. The map's value of 1
is the island baseline. Blue/neutral/orange correspond to 0.5/1/1.5, with color
interpolation and clamping. Magenta marks overlap at sampled pixel centers, gray
marks an undefined ratio. `data.images` maps PNG roles to MCP content indexes.
`data.faces` reports numeric ratios for the authored tessellation, including small
faces with no pixel representation. The world areas use the object transform.
The limit is 20,000 triangles and 24 million raster samples at resolutions
64–1,024. Edit Mode and a missing UV layer return explicit errors.

## Pixel and crop

```json
{
  "name": "pick_surface",
  "arguments": {
    "observation": {"observation_id": "<id>", "access_mode": "live_if_unchanged"},
    "image_artifact_id": "artifact-<id>-source",
    "pixel": {"x": 256, "y": 192, "coordinate_space": "source_pixels"},
    "layer_policy": "first_visible",
    "include_uv_overlap_impact": true
  }
}
```

Use `selected_objects_only` plus one or more `object_ids` to constrain the target, or
`all_intersections` for the full hit stack. The response includes the
`instance_id`/`persistent_id`, evaluated triangle with its corner loops (`triangle_loops`)
and barycentrics (the UV is interpolated from those corners), `occluders` in front of a
selected target, source-face
mapping status (`exact` or `unavailable`), material slot, all mesh UV sets, UV/UDIM
and geometric/best-effort shading normals. A miss returns `NO_SURFACE_HIT`; a
missing requested UV set returns `UV_UNAVAILABLE`.

```json
{
  "name": "crop_observation",
  "arguments": {
    "observation_id": "<id>",
    "source_image_artifact_id": "artifact-<id>-source",
    "rectangle": {"x": 128, "y": 96, "width": 256, "height": 256},
    "coordinate_space": "source_pixels",
    "resampling": "none",
    "delivery": {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"}
  }
}
```

`display_pixels` works with any recorded affine, including `transform_observation`
resize/padding/quarter-turn; pass the matching `display_transform_id` or
`pixel_transform_id`. Crops of rotated transforms are supported only when the
mapped rectangle stays axis-aligned; fractional source edges return
`AMBIGUOUS_TARGET`. Resampling other than `none` is still rejected. Source-pixel
edges must stay inside the source raster, or the result is `OUT_OF_BOUNDS` (never
clamped).

## Compare and validate

```json
{
  "name": "compare_observations",
  "arguments": {
    "before_observation_id": "<before>",
    "after_observation_id": "<after>",
    "target_scope": {"object_ids": ["Head"]},
    "channels": ["rgb"],
    "alignment": "same_view_required",
    "allowed_changes": ["transform"],
    "protected_properties": [],
    "task_criteria": [
      {
        "criterion_id": "c1",
        "statement": "The lash sits on the lid.",
        "required_evidence": ["observation"],
        "requirement_source": "user-request",
        "tolerance_spec_id": null
      }
    ]
  }
}
```

Only `same_view_required` is implemented; native reprojection and explicit alignment
return `CAPABILITY_UNAVAILABLE`. `allowed_changes` must contain at least one entry.

```json
{
  "name": "validate_task_result",
  "arguments": {
    "task_id": "lash-fit-1",
    "criteria": [
      {
        "criterion_id": "c1",
        "statement": "The lash follows the lid without floating.",
        "required_evidence": ["observation", "native measurement"],
        "requirement_source": "user-request",
        "tolerance_spec_id": null
      }
    ],
    "observation_ids": ["<id>"],
    "evidence_artifact_ids": ["artifact-<id>-source"],
    "allow_additional_readonly_checks": false
  }
}
```

Verdicts are `pass` only when evidence is present; this is not an artistic judgment.
Missing evidence returns `unverified` / partial.

## Editing

```json
{
  "name": "execute_bpy_script",
  "arguments": {
    "code": "import bpy\nobj = bpy.data.objects['Head']\nobj.location.z += 0.01\nresult = {'name': obj.name}",
    "label": "lift head 1 cm",
    "diff_scope": ["Head"]
  }
}
```

- Prefer dedicated inspection tools. `read_only: true` declares inspection intent
  and skips undo; it does not prevent mutation. `no_undo: true` only skips undo.
- Results include `read_only_enforced: false`, `undo_policy`, `no_undo` and
  `changes_detected`. The bounded diff may miss changes even when the latter is false.
- Use `label` and `diff_scope` for focused diffs.
- `steps` can run multiple snippets; each step is reported separately.
- The sandbox blocks `os`, `sys`, `open`, `subprocess`, `socket`, `eval`, `exec`
  and destructive `wm` operators. It is an accident guard, not a sandbox.
- Prefer the data API. If an operator is required, check its poll/context first.

## Agent desk

Codex line 0.4.104, merged into main in 0.4.108. Check the live schema first.
For a handoff, call `edit_journal(live_faces=true)` without a lease. This returns
`last_seq` and `live_faces` only. Check object, bounds, counts by slot and the owner's
intent. IDs are current face positions for inspection. The token covers the whole
selection even if max_ids truncates the list. Empty selections have no token.
For an authorized assignment acquire the usual write lease and pass
`object_name`, `selection_token`, `slot` and `material_name` to `assign_edit_material`.
Release the lease promptly. On refusal stop and recheck with the artist. Do not retry
against a new selection automatically. The tool accepts one local, unshared Edit mesh,
up to 100,000 vertices + edges + faces, 4,096 selected faces, 24,576 selected corners
and 256 slots. Modal operators block assignment. No new slot or selection is created.

Only when the owner set **Agent workspace folder** in the add-on preferences,
scripts get `ws`. Keep your helper library as `.py` files in that folder and send
short calls instead of pasting the library into every script:

```json
{"name": "execute_bpy_script", "arguments": {"code": "s = ws.load('seams')\nresult = s.islands('Suit')", "no_undo": true}}
```

- `ws.load(name)` imports `<folder>/<name>.py` with full Python (not sandboxed),
  cached until the file changes; the module sees `ws` as a global.
- `ws.read_json/write_json/read_text/write_text(rel)` work only inside the folder
  (absolute paths and `..` are refused, 8 MB limit). `ws.state` is a dict kept
  between calls until the add-on reloads.
- Without the folder `ws` is absent; do not ask the owner to enable it silently —
  it is a trust decision.
- Built-in modules from the add-on's `ws_lib` load when the folder has no file of that
  name; `ws.modules()` lists both. `seams` (all functions take `obj`, default active):
  `islands(obj, cut=None)` → rows with `faces`, `borders`, `disk` (not a disk = cut more);
  `asymmetric(obj, axis=1)` → one-sided seams; `mark_mirror(obj)` writes their mirror
  seams (only on the owner's word); `show(ids, obj)`; `trial(obj)` → `{"job"}` at once,
  then `trial_result(job)` (`running` until done; island `area` stretch, `conf`, `bad2`,
  `flipped`, `worst`) and `heatmap(job, obj)` (red stretched, blue squashed).
- Co-editing: the owner's selection, view, mode switches, frame changes and annotations
  never cancel your lease. If the owner enabled **Co-editing with agents** (`live_coedit`),
  their other edits do not either; read live data inside the script. Without it a
  `STALE_OBSERVATION` after the owner edited something means: observe and acquire again.
  `LEASE_CONFLICT` (always) means the owner changed an object or material you wrote under
  this lease. Reads with `read_only=true` need no lease. You cannot change the bridge's own
  preferences; ask the owner.

Show proposals without overwriting the owner's selection:

```json
{"name": "overlay_draw", "arguments": {"layer": "proposed_seams", "object": "Suit", "edges": [12, 13, 14], "color": [1, 0.4, 0.1], "labels": [{"at": [0, 0.1, 0.5], "text": "island 7: stretch 3.2"}]}}
{"name": "overlay_draw", "arguments": {"layer": "stretch", "object": "Suit", "faces": [40, 41], "face_colors": [[1, 0.3, 0.3, 0.5], [0.3, 0.3, 1, 0.5]]}}
{"name": "overlay_clear", "arguments": {"layer": "proposed_seams"}}
{"name": "edit_journal", "arguments": {"since": 0}}
```

- `overlay_draw` resolves edge indices from live Edit Mode data, lifts lines along
  normals (`lift`, metres) and depth-tests unless `xray`. UI only: no scene, selection
  or undo change; layers disappear when the add-on reloads. Needs a write lease.
- `faces` fills mesh faces (fan-triangulated, lifted like edges, no depth write) with one
  RGBA per face from `face_colors`, or `face_color` for all; use it for heatmaps
  (UV stretch, weights, deltas) computed by the agent. Limit 200000 faces per call.
- Layers are also drawn into `render_viewport` images (camera, current and preset views) with
  scene depth, so the agent sees its own colouring without asking the owner for a screenshot;
  result `overlay.applied/depth/layers`. `overlays=false` gives the clean image.
- `edit_journal` lists what changed in Edit Mode since `since`: edge selection and seam
  `added`/`removed` indices with world bounding boxes. It polls once per second, so
  quick changes merge; keep `last_seq` and pass it next time.

## GUI viewport

```json
{"name": "viewport_state", "arguments": {}}
{"name": "viewport_frame", "arguments": {"max_width": 640}}
{"name": "viewport_navigate", "arguments": {"action": "orbit_left", "amount": 0.1}}
```

`viewport_state` returns windows, the 3D Viewport area/region, shading, overlays,
`RegionView3D` rotation/location/distance, scene revision, mode and selection.
Which 3D Viewport: `window_index=-1` (default) searches every window and takes the area
whose view changed most recently (owner orbit/pan/zoom/camera toggle, or the agent's
`viewport_navigate`), else the largest one; `window_index`/`area_index` >= 0 pick it
explicitly. The response names it in `target` (`window_index`, `window_count`, `screen`,
`workspace`, `area_index`, `shading`, `selected_by`, `instance_id`, `blend_file`). Another
Blender instance is a different bridge: choose it with `bridge_select_instance`.
`viewport_frame` captures a PNG through `Window.screenshot`; `max_width` downscales it.
`viewport_navigate` supports `orbit_*`, `pan_*`, `zoom_in/out`, `frame_selected` and
`center_cursor`. All three are GUI-only; background returns
`HEADLESS_VIEWPORT_UNAVAILABLE`. They do not click arbitrary UI buttons or emulate the
OS mouse. `frame_selected` may return `CAPABILITY_UNAVAILABLE` when the selected
objects are hidden or have no viewport bounds.

## Semantic UI

```json
{"name": "ui_context", "arguments": {}}
{"name": "ui_context", "arguments": {"window_index": 0, "area_index": 2}}
{"name": "ui_observe", "arguments": {"capture": true, "max_width": 640}}
{"name": "ui_act", "arguments": {"action": "shading.set", "name": "SOLID"}}
{"name": "ui_act", "arguments": {"action": "region.set", "name": "sidebar", "value": false}}
{"name": "ui_act", "arguments": {"action": "mode.set", "mode": "POSE"}}
{"name": "ui_act", "arguments": {"action": "workspace.set", "name": "Layout"}}
{"name": "ui_act", "arguments": {"action": "view.axis", "name": "FRONT"}}
{"name": "ui_call_status", "arguments": {"receipt_id": "<receipt-id-from-ui_act>"}}
```

Every `ui_act` result includes a `receipt_id` and `receipt`. `ui_call_status` recovers
that receipt without executing the action again; if a deferred `workspace.set` has
since been applied it returns `confirmed: true`, otherwise `pending: true`. Receipts
are kept in memory for this bridge session only and do not survive a reload.

`ui_context` returns windows with screens/workspaces/areas/regions, each area's
`area_id`, active space settings, supported modes, actions and `ui_token`. Use
`window_index`/`area_index` to target an editor; `-1` uses the active/largest
viewport. `ui_observe` returns the same context and, with `capture: true`, a PNG
image plus `capture_ms`/`encode_ms`.

`ui_act` actions and required arguments:

| Action | Arguments |
|---|---|
| `workspace.set` | `name` |
| `mode.set` | `mode` (available modes are in `ui_context.modes`) |
| `shading.set` | `name`: `WIREFRAME`, `SOLID`, `MATERIAL`, `RENDERED` |
| `overlay.set` / `gizmo.set` | `value` boolean |
| `region.set` | `name`: `sidebar`, `toolbar`, `header`; `value` boolean |
| `view.axis` | `name`: `FRONT`, `BACK`, `LEFT`, `RIGHT`, `TOP`, `BOTTOM` |
| `view.perspective` | `name`: `PERSP`, `ORTHO` |
| `view.frame_all` | none |
| `area.type.set` | `name`: a live Area type identifier |

Pass `expected_ui_token` to refuse changed UI state with `STALE_OBSERVATION`.
Receipts contain `before`, `after`, `changed`, `operator_result`, `ui_token_before`
and `ui_token_after`. `workspace.set` returns `status: "partial"` with
`deferred: true`; call `ui_context` again to confirm. All UI tools are GUI-only and
return `HEADLESS_UI_UNAVAILABLE` in background mode. They do not click native
widgets, open menus or type into fields.

## Projects

```json
{"name": "list_recent_projects", "arguments": {"limit": 20}}
{"name": "open_recent_project", "arguments": {"project": "<path-or-name>", "unsaved": "refuse", "confirm": true}}
```

Reads Blender's `recent-files.txt` and returns path/name/directory, existence,
size, mtime and current/dirty state. `open_recent_project` resolves only recent
files, requires confirmation, refuses dirty files unless `unsaved` is `save` or
`discard`, and creates a safety checkpoint for discard. Opening is deferred; the
response is partial with `scene_state_changed`, and the bridge keeps serving on the
same instance (verified end-to-end). Re-read `list_scenes`/`inspect_scene`; rediscover
only if the connection actually dropped.

## Animation

```json
{"name": "inspect_animation", "arguments": {"object_id": "<object>", "include_fcurves": true, "max_fcurves": 100, "max_keyframes": 200}}
```

`inspect_animation` reports the active action and Blender 5.x slots, action frame
range, data paths, fcurve/keyframe counts, optional per-fcurve frames/interpolation,
NLA tracks/strips, driver expressions/variables, shape-key animation and the current
scene frame/range. It adapts to legacy `action.fcurves` and 5.x layered actions. It is
read-only evidence, not a motion-quality verdict; use `inspect_deformation` for
evaluated rest-vs-pose displacement.

## Node trees

```json
{"name": "inspect_node_tree", "arguments": {"owner_type": "MATERIAL", "owner_id": "SkinMat", "include_sockets": true}}
{"name": "inspect_node_tree", "arguments": {"owner_type": "NODE_GROUP", "owner_id": "TerrainScatter"}}
```

`inspect_node_tree` covers material/world shader trees, standalone node groups and
the scene compositor (legacy `scene.node_tree` or Blender 5.x
`compositing_node_group`). It returns node types/links/referenced groups/frames,
with optional socket type/link/default details and node/link bounds. It is read-only
and does not evaluate node output or prove a shading result.

## Operation history

```json
{"name": "list_operations", "arguments": {"limit": 20, "tool": "move_groups", "lease_id": "rig-pass-1"}}
{"name": "get_operation", "arguments": {"operation_id": "<id>"}}
{"name": "operations_for_object", "arguments": {"object_id": "Head", "limit": 20}}
{"name": "operation_history_summary", "arguments": {"limit": 200}}
{"name": "set_operation_lease", "arguments": {"lease_id": "rig-pass-1", "label": "Rig pass"}}
{"name": "prune_operations", "arguments": {"keep_last": 500, "older_than_days": 7, "confirm": true}}
{"name": "clear_operations", "arguments": {"confirm": true}}
```

Mutating bridge calls append a bounded local JSONL record with tool, status,
request id, duration, scene revision, lease id/label, affected object names, redacted
arguments and error code. Script text is replaced by its length and steps by their
count. All script executions are recorded, including `read_only` and `no_undo`;
dedicated read-only tools are not recorded. `list_operations` filters by `tool`,
`object_id`, `status` and `lease_id`, newest first; `operation_history_summary` counts
by tool/status/lease. `set_operation_lease` tags subsequent calls; an empty lease
clears it. `prune_operations` and `clear_operations` rewrite/delete the log and
require `confirm=true`. This is metadata history, not an undo stack or a Blender
lock.

## Moodboard

```json
{"name": "add_moodboard_image", "arguments": {"source": "<observation-id-or-image-path>", "name": "Ref", "tags": ["face"]}}
{"name": "list_moodboard_images", "arguments": {"limit": 20}}
{"name": "inspect_moodboard_image", "arguments": {"image_id": "<id>"}}
{"name": "crop_moodboard_image", "arguments": {"image_id": "<id>", "x": 10, "y": 10, "width": 128, "height": 128}}
{"name": "arrange_moodboard_grid", "arguments": {"columns": 3, "cell_width": 256, "gap": 4}}
{"name": "view_moodboard_video", "arguments": {"video_path": "<local.mp4>", "frames": [0, 24, 48], "max_size": 768, "contact_sheet": true, "columns": 3}}
```

`add_moodboard_image` copies into the bridge-managed moodboard folder; list/inspect/
crop/grid are local and read/write that folder. `view_moodboard_video` validates the
path and returns hash/size/mime; `include_frame: true` decodes one poster frame, and
`frames: [0, 24, 48]` decodes up to 8 in one child Blender run to bounded PNGs (frame,
fps, frame count, duration, SHA-256) with out-of-range frames clamped;
`contact_sheet: true` composes them into a PNG grid (`columns`, `gap`). There is no
streaming or generation.

## Rules

```json
{"name": "add_rule", "arguments": {"text": "Keep face topology quad-only.", "tags": ["topology"], "priority": 5}}
{"name": "list_rules", "arguments": {"limit": 50}}
{"name": "update_rule", "arguments": {"rule_id": "<id>", "enabled": false}}
{"name": "remove_rule", "arguments": {"rule_id": "<id>"}}
```

Rules are persistent plain-text instructions in `~/.blender-ai-bridge/rules.json`
with tags, priority and enabled state. Enabled rules are returned by
`get_capabilities`; the bridge does not enforce them, so apply matching rules yourself.

## Scenes

```json
{"name": "list_scenes", "arguments": {}}
{"name": "create_scene", "arguments": {"name": "Lookdev", "switch": true}}
{"name": "switch_scene", "arguments": {"name": "Layout", "expected_scene": "Lookdev", "expected_scene_revision": "<revision>"}}
```

`list_scenes` returns local scenes, window bindings, object counts, frame, camera,
engine, `file_is_dirty` and the unsaved-state rule. `create_scene` mirrors the
app's New Scene with camera, light and copied render/unit/color/frame settings;
`initialize=false` creates an empty scene. `switch_scene` binds an existing scene
to a window. Neither saves the blend
file. Stale `expected_scene`/`expected_scene_revision` returns `STALE_OBSERVATION`.
Creation and listing work headless; switching is GUI-only and returns
`HEADLESS_SCENE_UNAVAILABLE` otherwise. Confirm a switch with a fresh listing.

## Local assets

```json
{"name": "list_asset_libraries", "arguments": {}}
{"name": "list_asset_catalogs", "arguments": {"library": ""}}
{"name": "search_asset_library", "arguments": {"query": "hair", "asset_type": "OBJECT", "limit": 20}}
{"name": "inspect_asset", "arguments": {"blend_path": "<library.blend>", "name": "HairCard", "asset_type": "OBJECT"}}
{"name": "append_library_asset", "arguments": {"blend_path": "<library.blend>", "name": "HairCard", "asset_type": "OBJECT", "link": false, "expected_scene_revision": "<revision>"}}
```

`list_asset_libraries`, `list_asset_catalogs`, `search_asset_library` and
`inspect_asset` are local-only and read-only. Catalogs come from
`blender_assets.cats.txt`; `inspect_asset` opens the library in a child Blender and
returns description, author, tags, catalog id, preview availability and bounded
object/material stats without touching the current scene. With `include_preview:
true` it also writes the stored ID preview to a PNG under the bridge temp folder
(at most 512 px; `width`, `height`, `sha256`, `bytes`, `mean_rgba`); a datablock
without a stored preview reports `extracted: false`. Asset-to-catalog writes are
available only through `assign_asset_catalog` (one datablock, `confirm=true`,
configured-library restriction, stale-SHA refusal, safety copy); cloud/BlenderKit
search and writes are not available. `append_library_asset` requires an existing `.blend`, a datablock name and type;
it appends or links into the active scene, refuses a stale revision, and does not
save the current file. `OBJECT_NOT_FOUND` means the named datablock is absent.

## Terrain heightmaps

```json
{"name": "list_terrain_assets", "arguments": {"directory": "F:/Heightmaps", "limit": 50}}
{"name": "import_terrain_asset", "arguments": {"heightmap_path": "F:/Heightmaps/ridge.png", "name": "Ridge", "size": 20, "subdivisions": 128, "height_scale": 3}}
```

`list_terrain_assets` scans a local directory (default
`~/.blender-ai-bridge/terrain`) for png/jpg/tif/exr/bmp heightmaps and returns
dimensions/size. `import_terrain_asset` builds a `(subdivisions+1)^2` vertex grid
from image luminance, centers it on X/Y, applies `height_scale`, assigns a simple
material and never saves the file. The heightmap is marked as non-color data, so
its values are sampled linearly rather than sRGB-to-linear converted. This is local
heightmap import, not a cloud terrain catalog.

```json
{"name": "assign_asset_catalog", "arguments": {"blend_path": "F:/Assets/props.blend", "name": "Crate", "asset_type": "OBJECT", "catalog_id": "1111...", "confirm": true}}
```

`assign_asset_catalog` rewrites the library `.blend` in a child Blender after a
safety copy. It requires `confirm=true`, a file inside a configured asset library,
a catalog UUID defined in that library's `blender_assets.cats.txt`, and optionally
an `expected_sha256`. It refuses the currently open file, returns the backup path,
previous/new catalog ids and SHA-256 before/after, and treats an identical assignment
as an idempotent no-op. `catalog_id: ""` clears the catalog. Cloud/BlenderKit writes
are not available.

## Checkpoints

```json
{"name": "create_checkpoint", "arguments": {"name": "before-retopo", "note": "pre-risky edit"}}
{"name": "list_checkpoints", "arguments": {"limit": 20}}
{"name": "restore_checkpoint", "arguments": {"checkpoint": "<id-or-path>", "confirm": true, "expected_sha256": "<sha>"}}
```

`create_checkpoint` writes a recovery copy of the current scene state, including
unsaved edits, into the bridge temp folder. It reports the checkpoint path,
scene/frame/object count, size and SHA-256, and confirms the open filepath was
unchanged. `list_checkpoints` lists those copies. `restore_checkpoint` requires
`confirm=true` and creates a safety checkpoint by default, then schedules
`open_mainfile` after a short delay. It returns `partial` with
`scene_state_changed`; the target opens clean and the bridge is expected to keep
serving (verified headless). Re-read `list_scenes`/`inspect_scene` before claiming
the restored state; rediscover only if the connection actually dropped.

## ProPBR jobs

- `get_capabilities.data.propbr` lists the configuration state and operations.
  `describe_propbr_operation({operation:"scan"})` returns the schema and fixed
  artifact paths for one operation.
- `submit_propbr_job` requires `operation`, `inputs` and `params`. An input
  record contains `path` (absolute local regular file) and `sha256` (64 lowercase
  hexadecimal digits). Every operation requires `glb`; Bake also requires
  `scan_bundle` and `recipe`, and Audit requires `scan_bundle` and `bake_bundle`.
  Pass the full bundle ZIP rather than an extracted manifest. The recipe is an
  inline JSON file or a ZIP with its referenced PNGs. Worker input limits are
  512 MiB per GLB or ZIP, 64 KiB for a JSON recipe, and 4096 px per PNG side.
- Scan and Seams require the `zone` returned by Inspect. Bake and Audit take
  empty `params`. Use Describe to read the accepted parameters for Inspect,
  Scan and Seams. The default timeout is 600 seconds. Pass `queue:true` to append
  behind an active child.
- Poll the returned job ID with `get_render_job` or cancel an owned job with
  `cancel_render_job`. MCP tasks use `propbr-<job_id>`. A completed Audit can
  return `audit_failed` and `passed:false` with its report. Artifact paths are
  relative to the job's `output_path` and come with worker SHA-256 values.

## Durable render jobs

```json
{"name": "submit_render_job", "arguments": {"frame": 1, "width": 640, "height": 480, "samples": 16, "timeout_seconds": 3600}}
{"name": "submit_render_job", "arguments": {"frame": 1, "frame_end": 24, "step": 1, "width": 640, "height": 480, "format": "MP4", "timeout_seconds": 3600}}
{"name": "submit_render_job", "arguments": {"frame": 1, "width": 640, "height": 480, "queue": true}}
{"name": "submit_export_job", "arguments": {"format": "glb", "target_scope": "scene", "timeout_seconds": 3600}}
{"name": "get_render_job", "arguments": {"job_id": "<job>"}}
{"name": "list_render_jobs", "arguments": {"limit": 20}}
{"name": "cancel_render_job", "arguments": {"job_id": "<job>"}}
```

The submit call snapshots the current scene to the bridge temp folder and starts a
child Blender render; the open file is not saved. `frame_end > frame` renders a
sequence (`format: "PNG"`) or MP4. Poll with `get_render_job`/`list_render_jobs`;
results include PNG/frame paths or an MP4 path, log path, progress and a persisted
record. `submit_export_job` uses the same records and FIFO queue for
GLB/GLTF/FBX/USD/STL/OBJ. Only one child runs at a time: a second submit returns
`BUSY` unless `queue=true`, which appends it with `queued` status and a
`queue_position`. Queued jobs start FIFO when the child is free;
`cancel_render_job` cancels a running child or removes a queued job. After a bridge
reload the record may be `running_unattached`, which this bridge cannot cancel.
Progress percentage, PNG/MP4 animation and export exist. MCP clients that
negotiate protocol `2026-07-28` and advertise the
`io.modelcontextprotocol/tasks` extension receive a task handle
(`resultType: "task"`, `render-<job_id>`/`export-<job_id>`/`comfy-<prompt_id>`)
instead of a blocking submit result; poll it with `tasks/get` (`resultType:
"complete"` on poll responses), cancel with `tasks/cancel`, answer input
requests with `tasks/update`. Cancel and update acknowledge with an empty
complete result; there are no input-required states. Legacy clients get the
plain tool result. A modern client can subscribe to task updates with
`subscriptions/listen` (`notifications.taskIds`); the proxy acknowledges with
`notifications/subscriptions/acknowledged` and emits `notifications/tasks` on status
changes and with the terminal result, tagged with
`_meta.io.modelcontextprotocol/subscriptionId`. Per-percent progress notifications
are not sent.

## Assembly

```json
{"name": "inspect_assembly", "arguments": {"object_id": "Root", "max_depth": 4, "max_children": 100}}
```

Walks the parent/child tree from the root (active object if omitted), returning
parts, transforms, world/overall bounds, bottom Z, constraints, modifiers,
mesh/armature stats and duplicate mesh parts. Results are bounded by
`max_depth`/`max_children` and marked `truncated`; this is not a physical-fit or
constraint-solver verdict.

## Deformation evidence

```json
{"name": "inspect_deformation", "arguments": {"rig_id": "Rig", "frame": 12}}
```

Compares evaluated mesh vertices with the armature in REST vs POSE position and
reports per-mesh max/mean/RMS displacement, moved vertices and rest/posed bounds.
Frame and `pose_position` are restored. This is evidence, not a weight-quality or
artistic verdict.

## Spatial constraints

```json
{"name": "inspect_spatial_constraints", "arguments": {"object_ids": ["Root", "Lid"], "tolerance": 0.01, "ground_z": 0.0}}
```

Returns world AABB relationships (`overlap`, `touch`, `separate`, `contains`), axis
overlaps, minimum AABB gap, parent-child flags, declared constraint targets and
optional below-ground objects. It is AABB analysis, not mesh-exact collision or a
physical-fit verdict.

```json
{"name": "measure_groups", "arguments": {"groups": [{"name": "left", "object_ids": ["A", "B"]}, {"name": "right", "object_ids": ["C"]}]}}
```

`measure_groups` returns each group's union AABB, members/missing members and
group-to-group AABB relationships. Missing members make the response `partial`.

```json
{"name": "move_groups", "arguments": {"groups": [{"name": "left", "object_ids": ["A", "B"]}], "offset": [0, 0, 0.1], "expected_scene_revision": "<revision>"}}
{"name": "move_groups", "arguments": {"groups": [{"name": "left", "object_ids": ["A", "B"]}], "rotation": [0, 0, 90], "pivot": "median"}}
{"name": "move_groups", "arguments": {"groups": [{"name": "left", "object_ids": ["A", "B"]}], "scale": 1.5, "pivot": "cursor"}}
```

`move_groups` applies an authored world-space delta: XYZ Euler rotation (degrees),
uniform scale and/or offset around `median`, `cursor`, `origin` or `[x,y,z]`. It
refuses a stale revision and non-uniform-parent shear (rolling back completely),
pushes undo when possible and preserves selection/active. Constraints/drivers may
override the evaluated result; check `constrained_objects`.

## Materials and paint channels

```json
{"name": "inspect_material", "arguments": {"material_id": "Skin"}}
{"name": "inspect_material", "arguments": {"object_id": "Head", "max_nodes": 120}}
{"name": "inspect_paint_channels", "arguments": {"object_id": "Head"}}
{"name": "inspect_paint_layer_stack", "arguments": {"object_id": "Head", "max_layers": 20}}
```

`inspect_material` returns node/link counts, Principled inputs, reachable image
textures, UV maps, image settings and links. Image settings include `colorspace`,
`interop_id` and `is_data`; use these to verify sRGB color textures versus non-color
data maps. `inspect_paint_channels` adds texture channels and mesh color attributes. `inspect_paint_layer_stack` is a heuristic from
image-texture/mix-node paths to Base Color, not a Mixar Paint stack; report it as
approximate.

```json
{"name": "create_layered_material", "arguments": {"object_id": "Head", "layers": [{"name": "Dirt", "color": [0.1, 0.05, 0.01, 1], "factor": 0.6, "blend_type": "MULTIPLY"}]}}
{"name": "create_layered_material", "arguments": {"object_id": "Head", "layers": [{"name": "Grime", "color": [0.08, 0.05, 0.02, 1], "factor": 0.7, "mask": {"type": "noise", "scale": 8, "contrast": 0.8}, "channels": {"roughness": 0.85, "metallic": 0.0}}]}}
{"name": "create_procedural_material", "arguments": {"preset": "wood", "object_id": "Floor", "color_a": [0.12, 0.05, 0.02, 1], "color_b": [0.62, 0.4, 0.2, 1], "scale": 8, "roughness": 0.6}}
{"name": "set_paint_layer", "arguments": {"material_id": "Head_Layered", "layer_name": "Dirt", "factor": 0.3, "enabled": false}}
{"name": "remove_paint_layer", "arguments": {"material_id": "Head_Layered", "layer_name": "Dirt"}}
```

These edit local RGB/Mix node layers into Base Color. A layer `mask` can be
`noise`/`checker`/`image` with `scale`, `contrast`, `detail`, `image_path` and
`uv_map`; the mask output multiplies the layer `factor`. Image masks are loaded as
separate non-color data images (`is_data=True`), leaving any existing color image
unchanged and avoiding an sRGB transfer function on mask values. A layer `channels` object
can override any available float, color or vector Principled input by alias
(`roughness`, `metallic`, `coat_weight`, `sheen_weight`, `transmission_weight`, `ior`,
`emission_strength`, `emission_color`, `coat_tint`, `subsurface_radius`, `tangent`,
etc.) or exact socket name; float values are clamped per socket, color channels take
RGB/RGBA arrays and vector channels take XYZ arrays. A
`normal` object adds Bump strength/distance driven by the same factor/mask.
`set_paint_layer` updates the mask factor or any channel override (named fields or a
`channels` object); `remove_paint_layer` rebuilds the remaining channel chains.
Sockets unavailable in the running Blender version are rejected.

```json
{"name": "save_paint_project", "arguments": {"material_id": "SkinMat", "project_name": "Skin Preset"}}
{"name": "list_paint_projects", "arguments": {"limit": 20}}
{"name": "load_paint_project", "arguments": {"project_name": "Skin Preset", "object_id": "<object>", "material_name": "Skin Copy"}}
{"name": "remove_paint_project", "arguments": {"project_name": "Skin Preset"}}
```

`save_paint_project` stores base values and the node-layer stack (colors, factors,
blend types, masks, channels, normals) as JSON under
`~/.blender-ai-bridge/paint_projects`; image masks reference paths and pixels are
not copied. `load_paint_project` replays the preset into a new material on an
object without saving the file. These are local layer presets, not Mixar Paint
project objects.
`create_procedural_material` builds a Blender texture-node preset
(noise/wood/marble/checker/gradient/brick) with two colors, scale, detail,
roughness and metallic, and can create a material only or assign/replace an object
slot. It is procedural, not Mixar Paint or AI generation: no image masks, channel
overrides or Paint projects.

### Mid-Poly PBR validation and Tripo salvage

```json
{"name": "pbr_validate", "arguments": {"object_id": "Prop", "profile": "midpoly_tripo", "include_mesh_checks": true}}
{"name": "rebuild_pbr_from_source", "arguments": {"object_id": "Prop", "dry_run": true}}
{"name": "rebuild_pbr_from_source", "arguments": {"object_id": "Prop", "metal_threshold": 0.72, "rough_min": 0.22, "rough_max": 0.82}}
```

- `pbr_validate` (read-only, `reader` role, no lease, no undo): evaluates `Principled BSDF`
  inputs (constants, OCIO-aware image textures, and procedural/group graphs) and checks:
  - **Albedo**: `[30, 230]` sRGB bounds (`midpoly_tripo`), mean saturation, and normal-correlated
    baked lighting gradients on UV meshes with ≥24 unique normals.
  - **Roughness**: `[0.20, 0.85]` corridor, `std` (`< 0.02` flat fail in `midpoly_tripo`) and entropy.
  - **Metallic**: binary mask (`0/1`) excluding 3×3 neighborhood anti-aliased transition borders.
  - **Normal & FWN**: flags direct `TEX_IMAGE → Normal` (`fail`), warns when `Normal Map` strength
    exceeds `0.50`, and passes FWN/procedural materials without a Normal Map.
  - **M-01 contract & mesh**: checks color-vs-data `is_data` flags, missing `uv_map` names, non-finite
    pixels, and read-only bmesh face-orientation / inverted closed-component volumes.
  - Profiles: `midpoly_tripo` (default), `relaxed` (warns instead of failing on flat roughness or
    intermediate metallic), `stylized` (skips baked-lighting check).
- `rebuild_pbr_from_source` (`writer`/`admin`, requires write lease, undoable): keeps `Base Color`
  and UVs untouched, strips previous `Roughness`/`Metallic` links, builds procedural Roughness
  (`ColorRamp` + `Noise` `RGBA OVERLAY`), binary `CONSTANT` Metallic mask, `Bevel` and micro-`Bump`
  inside an idempotent `BAB_REBUILT_PBR` node group, and optionally preserves/clamps an upstream
  `Normal Map` (`<= normal_strength_max`, default `0.45`). Note (`M-07`): `BAB_REBUILT_PBR` uses
  procedural nodes for Cycles/lookdev; bake Roughness, Metallic and Normal before glTF/Unity export.
- `bake_mesh_maps` (`writer`/`admin`, requires write lease, durable FIFO `render_jobs` worker):
  bakes `curvature` (`approximation: true`), `ao`, `ws_normal`, `position`, `thickness`
  (`approximation: true`), `ts_normal`, `pbr_base_color`, `pbr_roughness`, `pbr_metallic` on a temp
  snapshot in a child Blender without touching live scene objects, materials, slots or filepath.
  Saves linear 16-bit/8-bit PNG or 32-bit EXR (`PNG16`/`PNG8`/`EXR`), reports `sha256` and
  `pixel_stats`; poll via `get_render_job(job_id)` / cancel via `cancel_render_job(job_id)`.

## Render and export

```json
{"name": "render_scene_image", "arguments": {"engine": "eevee", "samples": 16, "width": 1024, "height": 1024}}
{"name": "render_viewport", "arguments": {"view": "three_quarter", "width": 640, "height": 480, "focus_objects": ["Head"]}}
{"name": "export_scene", "arguments": {"format": "glb", "use_selection": true, "destination": "<path>.glb"}}
```

Rendered images are returned as image content. `render_viewport` uses a temporary
camera for framed views; it is a render fallback, not a true viewport capture.
`view="camera"`/`"current"` work on the same 3D Viewport as `viewport_state` (same
`window_index`/`area_index`) and name it in `meta.viewport`. In Rendered shading the image is
taken from the screen (`render_mode: viewport_screenshot`, region size downscaled to `width`,
with Blender's own overlays; a Cycles view may still be refining), because `render.opengl`
draws Cycles as a grey silhouette. A Rendered area that is not in camera view gives a final
camera render for `view="camera"`.

## ComfyUI

```json
{"name": "comfy_queue", "arguments": {"limit": 20}}
```

`comfy_queue` reads loopback ComfyUI `/queue` and `/history` and reports running/
pending prompt ids and recent completion states. It is read-only.
`submit_comfy_workflow` posts a generic prompt-API graph and returns its prompt id;
`get_comfy_job` reports completed/failed/running/queued/unknown plus output
filenames; `cancel_comfy_job` deletes pending prompts. Running prompts are refused
because `/interrupt` affects the whole ComfyUI instance.

```json
{"name": "list_comfy_templates", "arguments": {}}
{"name": "submit_comfy_template", "arguments": {"template": "checkpoint_txt2img", "params": {"checkpoint": "model.safetensors", "positive": "a character head", "width": 640, "height": 640, "steps": 20}}}
{"name": "submit_comfy_template", "arguments": {"template": "checkpoint_img2img", "params": {"checkpoint": "model.safetensors", "positive": "painted", "image_path": "F:/refs/head.png", "denoise": 0.5}}}
```

`list_comfy_templates` returns the built-in checkpoint templates and their required/
optional parameters. `submit_comfy_template` builds the prompt-API graph and submits
it to local ComfyUI; img2img uploads the local image first. Model files/custom nodes
are user-provided; the graph is for standard CheckpointLoaderSimple pipelines.


```json
{
  "name": "analyze_reference",
  "arguments": {
    "image_artifact_id": "artifact-<id>-source",
    "analyses": ["depth", "normals"],
    "model_ids": ["moge"],
    "requested_use": "visual_hypothesis",
    "delivery": {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"}
  }
}
```

```json
{
  "name": "segment_reference",
  "arguments": {
    "image_artifact_id": "artifact-<id>-source",
    "prompt": "eye",
    "model_ids": ["sam3"],
    "delivery": {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"}
  }
}
```

`analyze_reference` is strict: it supports `depth` and `normals` (and rejects
unimplemented analyses with `MODEL_UNAVAILABLE`). Promptable masks belong to
`segment_reference`. Depth is a relative preview, not metric. Normals and masks are
model-estimated and must not be called native geometry.

## Garments and weights

```json
{"name": "transfer_weights_robust", "arguments": {"source": "Body", "targets": ["Skirt"], "dry_run": true}}
{"name": "check_weights", "arguments": {"objects": ["Skirt"], "max_influences": 4, "overlay": true}}
{"name": "garment_penetration", "arguments": {"garment": "Skirt", "body": "Body", "frames": [10, 20], "overlay": true}}
```

- `transfer_weights_robust` copies the body's deform weights only where a garment vertex is
  within `max_distance` (0 = 5% of the garment's bounding-box diagonal) and its normal within
  `max_angle`; the rest is filled harmonically over the garment mesh, smoothed, cut to
  `max_influences` and normalised. Loose pieces with no match take the nearest weights. Run with
  `dry_run` first: `matched` / `inpainted` / `loose_pieces_nearest` show how much was guessed.
  Works in REST pose, adds an Armature modifier when missing, pushes an undo step.
- `check_weights`: unweighted, unnormalised, over-limit vertices, empty deform groups, groups of
  non-deform bones, `weighted_non_deform_groups` (non-deform or non-bone groups that still carry
  weight: vertex count, max), unapplied scale, L/R totals. Deform bones only.
- `garment_penetration`: signed depth of every garment vertex under the body surface at REST,
  given frames and the current pose; `deeper_than_rest` separates new problems from what the
  source mesh already had. Negative `max_depth_mm` is the clearance.

## MeshQuery UV-seam tools

Typed, revision-guarded UV-seam planning (`tools/mesh_query.py`, works in Object Mode and live Edit Mode without mode switching):

```json
{"name": "mesh_snapshot", "arguments": {"object_id": "Body", "part_annotations": {"material_names": {"MatBoot": "boot"}}}}
{"name": "mesh_query", "arguments": {"snapshot_id": "mq_...", "target": "edges", "filters": {"part_label": "boot", "rel_z": {"min": 0.2, "max": 0.6}}}}
{"name": "mesh_path_candidates", "arguments": {"snapshot_id": "mq_...", "start_point": [0, 0, 0.2], "end_point": [0, 0, 0.8], "k": 3, "visibility_direction": [0, -1, 0]}}
{"name": "mesh_loop_candidates", "arguments": {"snapshot_id": "mq_...", "seed_edge_ids": [42]}}
{"name": "mesh_uv_trial", "arguments": {"snapshot_id": "mq_...", "seam_edge_ids": [1, 2, 3], "unwrap": true, "compare_baseline": true}}
{"name": "mesh_uv_commit", "arguments": {"trial_id": "mqt_...", "expected_topology_hash": "...", "expected_geometry_hash": "..."}}
```

- **Roles & leases**: `mesh_snapshot`, `mesh_query`, `mesh_path_candidates`, `mesh_loop_candidates`, and `mesh_uv_trial(unwrap=false)` run as `reader` without a write lease; `mesh_uv_trial(unwrap=true)` runs a disposable background Blender as `writer`/`admin` without mutating the open scene; `overlay=true` and `mesh_uv_commit` require `writer`/`admin` + an S3 write lease.
- **Hashes**: separate `topology_hash`, `geometry_hash`, `uv_hash`, `transform_hash`, `seam_hash`. Topology changes return `STALE_SNAPSHOT`; `mesh_uv_commit` requires matching `expected_topology_hash` + `expected_geometry_hash` and refuses Edit Mode (`CAPABILITY_UNAVAILABLE`) or failed gates (`TRIAL_GATES_FAILED`).
- **Topology & metrics**: computes exact cut-chart split-vertex Euler characteristic (`χ = V - E + F`), `borders`, `orientable`, `genus`, `is_disk`, `topology_class` (`disk` vs `annulus` vs `closed_sphere`), scale-invariant `bab_meshquery.seam_ratio_v1`, honest loop stops (`closed`/`boundary_hit`/`pole_hit`/`non_quad_hit`/`ambiguous_junction`/`constraint_hit`), and non-destructive commit into `UV_MeshQuery_Candidate` (preserving geometry, weights, shape keys, material slots and source UVs).

## Skin-weight queries (read-only, no lease)

Use these instead of one-off `execute_bpy_script` weight scripts. Weights are read RAW from
the authored mesh, or from the edit mesh in Edit Mode (so the owner's Edit Mode selection
works); coordinates are authored rest positions. Answers are bounded: counts, bounds, top-N.

```json
{"name": "inspect_weight_asymmetry", "arguments": {"object": "Body", "threshold": 0.2, "top_n": 12}}
{"name": "inspect_vertex_weights", "arguments": {"object": "Body", "vertices": [5543, 1552], "selected": true}}
{"name": "inspect_bone_weight_zone", "arguments": {"object": "Body", "bone": "thigh.l", "sphere": {"center": [0.1, 0, 0.9], "radius": 0.25}}}
{"name": "inspect_deformation", "arguments": {"rig_id": "rig", "object_ids": ["Body"], "frame": 40, "vertex_group": "thigh.l", "min_weight": 0.1}}
{"name": "check_weights", "arguments": {"objects": ["Body"], "steps": true, "islands": true}}
{"name": "inspect_deformation", "arguments": {"rig_id": "rig", "object_ids": ["Body"], "stretch": true, "top_n": 10}}
{"name": "inspect_deformation", "arguments": {"rig_id": "rig", "object_ids": ["Body"], "frame": 40, "shape_keys": true}}
{"name": "render_diagnostic_pass", "arguments": {"passes": ["stretch", "weight", "shape_key"], "frame_objects": ["Body"], "view": "camera", "vertex_group": "thigh.l", "shape_key": "Corr_Knee_90_L"}}
```

- Mirror pairs: nearest vertex at the reflected position (KD-tree), `axis` X by default,
  `space` `local` (object mirror plane) or `world`, `mirror_tolerance` 0.002 in that space.
  Group names are swapped before comparing: `.l`/`.r`, `.L`/`.R`, `_l`, `L_`, `Left`/`Right`.
  `diff` is the sum of |w − w_mirror|; `delta` is signed per group (this vertex minus mirror).
- `inspect_weight_asymmetry`: +side vertices against their mirrors, center-band vertices against
  themselves. `asymmetric` counts pairs with `diff > threshold`; `top` holds both weight sets;
  `by_group` and `by_height` (world, `height_step`) show where; `unpaired` /
  `unmatched_other_side` are topology asymmetry. `groups` limits the check to some bones.
- `inspect_bone_weight_zone`: vertices above `threshold`, weight sum, max, weighted centroid,
  bounds, distance to the rest bone segment (p50/p90/p99, `farthest`: a bone pulling weight far
  from its joint), optional world `sphere` or `box` with the weighted vertices outside it, and
  the mirror bone's zone with `centroid_mirror_offset`. It also returns `steps` and `islands`
  for that bone (switch off with `steps: false` / `islands: false`).
- Hard steps: mesh edges across which one group's weight jumps by at least `step_threshold`
  (0.5); `hard_edges` count jumps of 0.9 or more (a 0 -> 1 cut that creases or tears in pose).
  `top` gives both vertices, both weights, the edge length and the world midpoint.
- Detached islands: vertices with weight above the zone `threshold` (`island_min_weight` in
  `check_weights`) linked along mesh edges. On every connected mesh part the island with the
  largest weight sum is the main zone; the others are detached (stray paint), with size, weight
  sum, max vertex, centroid and distance to the main zone. Loose parts (eyes, teeth, buttons)
  are their own main zone, not islands.
- `check_weights` with `steps: true` / `islands: true` adds `weight_steps` and
  `weight_islands`: the same signatures for every deform group, groups sorted by hard steps and
  by detached weight. They do not change `ok`: a rigid part may be cut on purpose.
- `inspect_deformation` with `vertex_group` adds a `region` block: max/mean/top displacement of
  that group's vertices (weight > `min_weight`) between REST and POSE at `frame`. It switches
  frame and pose_position and restores them, so it needs a write lease.
- `inspect_deformation` with `stretch: true` adds a `stretch` block per mesh: posed/rest ratio of
  every edge length and polygon area, counts beyond `stretch_tolerance` (0.2: edges outside
  0.8..1.2, areas outside 0.64..1.44), strain p50/p99, the worst stretched and compressed edges
  and faces with world positions and dominant deform bones, and `by_bone`. With `vertex_group`
  it is limited to that group's vertices. Mask modifiers are switched off while measuring
  (`ignore_masks`, default true; listed in `masks_ignored`) so vertex ids and regions stay in
  authored order; they are switched back on afterwards.
- `inspect_deformation` with `shape_keys: true` adds a `shape_keys` block per mesh, read in the
  measured pose (frame set, pose_position POSE, drivers evaluated): for every key its relative
  key, value, slider, mute, vertex-group mask, `driver` state (`active`, `muted` = the driver
  F-curve is muted and the value is frozen, `invalid`, `python` = a scripted expression that
  Blender evaluates only where auto-run of scripts is allowed, or null), moved vertices and
  max/mean world delta against the relative key (mask applied) and `applied_max` (value x
  delta). `active_in_pose` lists the keys that move the mesh in this pose; bounds and top
  vertices are given for those and for keys named in `shape_key_names`. `drivers` counts the
  states and `muted_drivers` names the frozen ones. With `vertex_group` the deltas are limited to
  that region.
- Heatmaps: `render_diagnostic_pass` passes `weight` (`vertex_group` on the weight-paint ramp:
  0 blue, 0.5 green, 1 red), `stretch` (each vertex takes its most changed edge between the
  armature rest position and the current pose: blue compressed, white unchanged, red stretched,
  saturating at `stretch_limit`, default x2) and `shape_key` (that key pinned alone with Blender's
  shape-key lock, its vertex-group mask respected, in the current pose; its delta on the ramp).
  Only the framed objects render (driven `hide_render` is held off meanwhile), through a
  temporary colour attribute that is removed. Pose the rig or set the frame first. The default
  framing shows the whole object; for a joint close-up place a camera and use `view: camera`.
  `detail` repeats the numbers (`max_ratio`/`min_ratio` equal `inspect_deformation` stretch).
  Before/after: the same call on two copies of the file in the same pose.
- `revision.last_observed` is the last lease revision without re-fingerprinting the scene, a hint
  only; `changed_since: true` means something changed after it.

## Maintenance

`reload_bridge {"confirm": true}` re-imports every bridge module from the installed folder after
its files were replaced. The server comes back on a new port and token: re-acquire the write
lease; overlay layers are lost. Refuses while slots or jobs run unless `force`.

## API and add-ons

```json
{"name": "search_documentation", "arguments": {"query": "MCP tasks", "limit": 5}}
{"name": "inspect_api", "arguments": {"kind": "operator", "name": "object.vertex_group_smooth"}}
{"name": "list_addons", "arguments": {"query": "rig", "include_disabled": true}}
{"name": "inspect_addon", "arguments": {"module": "bl_ext.blender_org.rigify"}}
{"name": "set_addon_preferences", "arguments": {"module": "bl_ext.blender_org.rigify", "values": {"show_expanded": true}}}
{"name": "call_addon_operator", "arguments": {"operator": "rigify.generate", "arguments": {}, "label": "generate rig"}}
```

- `list_addons(include_disabled=true)` also lists installed but disabled add-ons
  (`enabled: false`). Enabling one is the owner's decision; ask, do not toggle it.
- `inspect_addon` returns `preference_values` (keys that look like key/token/secret/password
  are `{"redacted": true}`) and `docs`: module docstring, bl_info/manifest texts and a
  bounded README. Read them before guessing how an add-on is used.
- `set_addon_preferences` without `confirm: true` writes nothing and shows current vs
  requested values — show that to the owner, then repeat with `confirm: true`. Secret and
  read-only keys are refused. Values persist only when Blender saves user preferences.
- `call_addon_operator` pushes an undo checkpoint (`label`, or `no_undo: true` to skip) and
  returns `diff`/`changes_detected` like `execute_bpy_script`; it is recorded in operation history.

`search_documentation` searches the bundled release docs by keyword and returns
ranked file/line snippets with an all-terms-first, any-term fallback mode. It is
local and read-only; it does not search the web or arbitrary files. `inspect_api`
reads the live RNA and is the best way to avoid inventing Blender 5.2 arguments.
Do not call an add-on operator until you have inspected its properties and required
context.

### Save the open document in place

With the owner's permission to save the **entire** open document, including all
scenes and the owner's unsaved work, use `save_current_blend`. It executes the
native Save command without UI input. For an untitled file, missing file or
Save As request, stop. The command accepts no new destination.

1. Read `observe_write_context` and verify the absolute `filepath` against the
   authorized file. Both `filepath` and `file_token` must be present and nonempty.
2. Hold the normal writer or admin host lease for the observed scene. After
   editing, read the context again. If the file changed on disk, reconcile
   before proceeding. Never refresh a stale token just to get past a refusal.
3. Pass the observed `filepath` as `expected_filepath`, `revision` as
   `expected_revision`, the unchanged `file_token` and `confirm: true`.
4. Check for a complete receipt, `byte_size` and `file_token_after`. Reobserve
   `file_is_dirty` after Blender processes its notifications and release the lease.
   On timeout recover the original call by ID. Any failure after invoking Save may leave
   a changed file or backup. Check disk and context before any retry.

The revision covers the lease scene within the existing tracker limits. The
metadata token can detect replacement or modification since observation.
It cannot detect edits between loading and first observation. If multiple
writers are possible, verify the baseline independently before saving. Another
process can still write between the check and the native operation.
Blender's save handlers, backup settings and packing behavior still apply.
Separately edited external images may require their own save.
