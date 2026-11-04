# Parity with Mixar and Loopcut

Audit date: **2026-10-23**. Our release: **0.4.79**, 107 bridge tools + 5 proxy tools.

Upstream snapshots inspected locally and refreshed from origin:

- **Mixar** — local source/install snapshot `605ebe3` (2026-10-10, 74 advertised
  MCP tools); remote `origin/main` **`e0575bb`** (2026-10-18) re-audited after
  fetch. The newer tree adds scene-tab pinning, UI instance/session/release, job
  queue and paint/material backend changes. Source is GPL-2.0-or-later; agent
  orchestration, generation and the tool catalog remain server-side.
- **Loopcut** — local `f99b61a` **v0.2.6**; remote `origin/main` re-fetched and
  audited on 2026-10-22 at **`9173a44` v0.2.9** (v0.2.7 was `23e94d4`). The
  v0.2.7–v0.2.9 delta is cloud/onboarding, multi-agent worker steer/cancel and
  worker-IPC tests, sample motion/3D assets and a USD include fix. `loopcut/tools.py`
  only preloads `math`/`bmesh`/`mathutils` into `run_python` and fixes framing to
  skip geometry-free parents; there is no new local MCP tool surface. It remains a
  Blender 5.2 fork plus a core add-on, not a stock-Blender add-on.

The objective is parity on **agent-visible local capabilities**. Mixar cloud
credits/BYOK, account services and Loopcut's fork UI/onboarding/cloud catalog are
explicitly **out of scope** for a free GPL add-on on stock Blender. They are not
omitted by accident.

## Status legend

- **Parity** — equivalent local capability exists and is tested.
- **Partial** — some behavior exists; the missing part is named.
- **Missing** — not implemented.
- **Out of scope** — requires a closed service, a Blender fork or an in-app chat
  product that contradicts the stock-add-on boundary.

## Mixar domain matrix

Installed Mixar tools grouped by the catalog domains. Our tool names are in
backticks.

| Domain | Mixar tools | Status | Our coverage / next gap |
|---|---|---|---|
| account | `mixar_status`, `mixar_credit_balance`, `mixar_guide` | Out of scope | No account/credits; `get_capabilities` and `inspect_api` cover local discovery. |
| scene graph | `scene_overview`, `scene_hierarchy`, `roots`, `children`, `descendants`, `ancestors`, `describe_object`, `list_scene_meshes`, `inspect_geometry`, `inspect_assembly`, `inspect_spatial_constraints`, `inspect_mesh_seams`, `inspect_uv_map`, `measure_groups`, `move_groups` | Partial | `scene_overview`, `scene_hierarchy`, `list_scene_meshes`, `inspect_object`, `inspect_geometry`, `inspect_assembly`, `inspect_spatial_constraints`, `measure_groups`, `move_groups`, `scene_graph_query`, `inspect_mesh_seams`, `inspect_uv_map`, `measure_geometry`. Typed roots/children/descendants/ancestors/describe are covered by `scene_graph_query`; group transforms now include rotation and uniform scale around a pivot with a shear guard. |
| scenes/projects | `mixar_scenes`, `mixar_scene_new`, `mixar_scene_switch`, `mixar_projects`, `mixar_project_open` | Partial | `list_scenes`, `create_scene`, `switch_scene` with app-style camera/light/settings, window bindings, dirty state, stale refusal and no implicit save; `list_recent_projects` reads `recent-files.txt`; `open_recent_project` schedules a deferred open with explicit confirm and save/discard (safety checkpoint). Checkpoint restore and recent-project open are verified end-to-end headless on the same bridge instance. The stdio proxy can pin subsequent calls on one connection to a scene context (`bridge_pin_scene`/`bridge_release_scene`) without switching the Blender window; the pin is saved per bridge instance and restored after a proxy restart, and release removes it. |
| UI | `mixar_ui_context`, `mixar_ui_observe`, `mixar_ui_act`, `mixar_ui_wait`, `mixar_ui_call_status` | Partial | `ui_context`, `ui_observe`, `ui_act`, `ui_call_status` plus `viewport_state/frame/navigate`: windows/screens/workspaces/areas/regions, `ui_token`, semantic actions, before/after state and in-process action receipts; `ui_call_status` confirms a deferred workspace change without re-executing. Proxy adds `bridge_list_instances`/`bridge_select_instance`/`bridge_release_instance`/`bridge_pin_scene`/`bridge_release_scene`. Native clicks/keys/gestures, a true blocking wait, receipts surviving a bridge reload and Blender UI instance/session binding remain missing. |
| history | `operation_history_summary`, `list_operations`, `operations_for_object`, `get_operation` | Partial | `list_operations`, `get_operation`, `operations_for_object` and `operation_history_summary` read a bounded local JSONL history of mutating bridge calls with redacted arguments, affected objects, scene revision, duration, error code, lease id/label and per-record receipts. `set_operation_lease` tags subsequent calls; `prune_operations`/`clear_operations` require confirm. The lease is a metadata tag, not a Blender lock; no automatic retention policy. |
| generation | `enqueue_generation`, `poll_generation`, `get_generation_concurrency`, `get_generation_params`, `get_all_queue_status`, `mixar_tool_quote`, `mixar_call_status`, `find_animation_presets` | Partial | Local ComfyUI MoGe/SAM3 plus `comfy_queue`, generic `submit_comfy_workflow`/`get_comfy_job`/`cancel_comfy_job` (pending only; running `/interrupt` is refused as global), and built-in checkpoint `checkpoint_txt2img`/`checkpoint_img2img` templates (`list_comfy_templates`, `submit_comfy_template`). MCP task handles cover submissions and subscribed clients receive task status notifications; Trellis2/PBR, motion presets, other model families and per-percent progress notifications remain missing. The tasks extension forbids `notifications/progress`; job progress is polled from job records. |
| materials/paint | `create_layered_material`, `get_paint_channels`, `get_paint_layer_stack`, `set_layer_channel_override`, `set_paint_layer_parameters`, `toggle_layer_visibility`, `remove_paint_layer` | Partial | Inspection plus local `create_layered_material`/`set_paint_layer`/`remove_paint_layer` node layers with masks, arbitrary float/color/vector Principled channel overrides and normal bumps, `create_procedural_material` presets, and local JSON paint-project presets (`save_paint_project`, `list_paint_projects`, `load_paint_project`, `remove_paint_project`). Not Mixar Paint: no Mixar Paint layer objects or AI generation. |
| moodboard | `arrange_moodboard_grid`, `crop_moodboard_image`, `inspect_moodboard_image`, `list_moodboard_images`, `view_moodboard_video` | Partial | Local bridge-managed moodboard: add image/observation, list/tag, inspect mean/palette, crop, padded contact-sheet grid, video file validation and opt-in poster decode of one or up to 8 frames (`include_frame=true` or `frames=[...]`) with fps/duration/frame metadata, clamping and an optional frame contact sheet (`contact_sheet=true`, columns/gap). No generation, video streaming or cloud moodboard. |
| assets | `append_library_asset`, `list_library_assets`, `search_asset_library`, `search_assets`, `import_asset`, `import_terrain_asset`, `list_terrain_assets` | Partial | `list_asset_libraries`, `list_asset_catalogs`, `search_asset_library`, `inspect_asset`, `assign_asset_catalog`, `append_library_asset` cover local user libraries, catalog files, `.blend` datablocks, asset metadata with opt-in stored-preview PNG export (`inspect_asset(include_preview=true)`) and confirmed asset-to-catalog assignment. `list_terrain_assets`/`import_terrain_asset` add local heightmap discovery and displaced-grid import; there is no cloud terrain catalog. Missing cloud/BlenderKit search and cloud terrain assets. |
| rules | `add_rule`, `list_rules`, `remove_rule`, `update_rule` | Partial | Persistent local JSON rule store with tags/priority/enabled, CRUD and active rules in `get_capabilities`. The bridge does not automatically inject or enforce rules; the client agent must apply them. |
| delivery | `export_asset`, `export_scene`, `render_scene_image`, `render_scene_video`, `render_viewport`, `place_camera`, `view_image` | Partial | `export_scene`, `render_scene_image`, `render_viewport`, `place_camera`, `view_image`, plus GUI `viewport_*`. Missing video render and asset-only export. |
| docs | `search_documentation` | Partial | `search_documentation` searches bundled release docs (`docs/*.md` plus the project README) by keyword and returns ranked file/line snippets; `inspect_api` and `inspect_addon` cover live discovery. No web or Blender API documentation search. |
| verify/build | implementation-specific | Partial | Strict schemas, conformance, diff/undo, validation evidence. No general task verifier with measured verdicts. |

## Loopcut matrix

Loopcut is a fork with a built-in agent; many features are product-level rather than
MCP tool-level.

| Loopcut capability | Status | Our coverage / boundary |
|---|---|---|
| Stock-Blender-compatible core add-on | Parity (different shape) | We are a stock-Blender add-on with a local MCP server/proxy; no fork. |
| Built-in agent loop/chat UI, model providers, BYOK | Out of scope | The client supplies the agent; no closed provider stack or in-app chat. |
| Viewport screenshots/look | Partial | `viewport_frame`, `viewport_state`, `viewport_navigate`; no continuous stream. |
| Checkpoints / recovery files | Partial | `create_checkpoint`/`list_checkpoints` write and list recovery copies; `restore_checkpoint` creates a safety copy and schedules `open_mainfile` after the response. A headless E2E test verifies the restored marker, clean target and same bridge instance; a live GUI session is still unverified. |
| Durable render jobs / supervisor / cancel | Partial | Single-frame, PNG-sequence and MP4 render jobs plus GLB/GLTF/FBX/USD/STL/OBJ export jobs run in a child Blender from a temp snapshot, with persisted records, progress, `BUSY` or FIFO `queue=true`, cancel of running/queued jobs and polling. Generic Comfy workflow jobs and MCP task handles/status notifications exist; other model-specific Comfy graphs and per-percent progress notifications remain missing. |
| Approval cards / checkpoints before code | Partial | `execute_bpy_script` pushes undo and returns diffs; approval remains client-side. No preview/apply token. |
| Asset libraries / BlenderKit / asset search | Partial | Local `.blend` libraries, catalogs, search, metadata, stored-preview PNG export, confirmed catalog assignment and append exist (`list_asset_libraries`, `list_asset_catalogs`, `search_asset_library`, `inspect_asset`, `assign_asset_catalog`, `append_library_asset`); cloud/BlenderKit remain missing. |
| Bundled extensions | Partial | `list_addons`, `inspect_addon`, `call_addon_operator` inspect/use installed add-ons; no bundling. |
| API docs/notes and `inspect_api` | Partial | `inspect_api` reads live RNA; no offline docs search. |
| Skills/context management | Partial | `skills/blender-ai-bridge` is client-side; no in-app context manager. |
| Evals/harness | Partial | Contract/skill/docs tests; no agent-turn eval suite. |
| Motion/cloud tools | Out of scope | Local Trellis/motion can be added later via ComfyUI; cloud catalog is not. |
| Fork UI (`SpaceLoopcut`, onboarding, brand) | Out of scope | Requires a Blender fork; the add-on must run on stock Blender. |

## Our 112-tool snapshot (107 bridge + 5 proxy)

Proxy tools: `bridge_list_instances`, `bridge_select_instance`, `bridge_release_instance`, `bridge_pin_scene`, `bridge_release_scene`.


```
add_moodboard_image, add_rule, analyze_reference, append_library_asset, arrange_moodboard_grid, assign_asset_catalog, call_addon_operator, cancel_comfy_job, cancel_render_job, clear_operations, comfy_queue,
capture_views, compare_observations, create_checkpoint, create_layered_material, create_procedural_material, create_scene,
crop_moodboard_image, crop_observation, execute_bpy_script, export_scene, get_capabilities, get_comfy_job,
get_object_details, get_operation, get_render_job, inspect_addon, inspect_api, inspect_assembly,
inspect_asset, inspect_animation, inspect_deformation, inspect_evaluated_mesh, inspect_geometry, inspect_material, inspect_mesh_seams, inspect_moodboard_image, inspect_node_tree, inspect_object, inspect_paint_channels,
inspect_spatial_constraints,
inspect_paint_layer_stack, inspect_rig, inspect_scene, inspect_uv_map,
inspect_uv_metrics, inspect_uv_overlap, import_terrain_asset, list_addons, list_asset_catalogs, list_asset_libraries, list_checkpoints, list_moodboard_images,
list_observations, list_operations, list_paint_projects, list_recent_projects, list_render_jobs, list_rules, list_scene_meshes, list_scenes, list_terrain_assets, list_comfy_templates, load_paint_project,
measure_geometry, measure_groups, move_groups, observe_scene, open_recent_project,
operation_history_summary, operations_for_object, pick_surface, place_camera, plan_next_view, prune_operations,
render_scene_image, render_viewport, scene_graph_query, scene_hierarchy, scene_overview,
remove_paint_layer, remove_paint_project, remove_rule, restore_checkpoint, save_paint_project, search_asset_library, search_documentation, segment_reference, set_operation_lease, set_paint_layer,
submit_comfy_workflow, submit_comfy_template, submit_export_job, submit_render_job, switch_scene, transform_observation, ui_act, ui_call_status, ui_context, ui_observe, update_rule,
validate_task_result, view_image, view_moodboard_video, viewport_frame, viewport_navigate, viewport_state
```


P1 is verified live: `tests/ui_live.py` exercises the registry through the bridge
RPC, changes and restores shading/overlays/gizmos/sidebar/workspace, proves
`STALE_OBSERVATION` refusal and captures a UI image. Blender defers workspace
switching until the UI handler returns, so `ui_act` reports it as `partial` with
`deferred: true` instead of claiming an immediate after-state. Each action returns a
`receipt_id`; `ui_call_status` recovers it and confirms the deferred workspace once
Blender has applied it, without re-running the action. Receipts are in-process only. Mesh seam and UV-map
inspection are verified headless by `tests/mesh_inspect_blender.py`.

P2 scene tabs are verified headless and live: `tests/scenes_blender.py` covers
list/create/app-style initialization/duplicate/headless switching; a live probe
switched `NEIRI_CLEAN_WIP → BX_HairReview`, refused a stale target and switched
back without saving. `create_scene` adds camera/light and copies render, unit,
color and frame settings; `initialize=false` creates an empty scene.
`switch_scene` never saves or discards unsaved edits.

P3 local assets are verified headless by `tests/assets_blender.py`: library listing,
object/material name search, append, stale refusal, missing asset/path errors and
source-file integrity. Asset catalogs, metadata and stored-preview PNG export exist;
cloud/BlenderKit remain missing.

P4 checkpoints are verified headless by `tests/checkpoints_blender.py`: recovery
copy, metadata/SHA-256, readable checkpoint contents, unique names and listing. The
open filepath is unchanged. Restore is deliberately not implemented in-process.

P5 render/export jobs are verified headless by `tests/render_jobs_blender.py`: temp
snapshot, child EEVEE single frame, PNG sequence, MP4, GLB export, progress,
persisted records, listing, `BUSY` guard, FIFO queue append/positions, queued-job
cancel, automatic start after running-job cancel and unknown-job error.
The open filepath is unchanged.

P6 material/paint inspection is verified headless by `tests/materials_blender.py`:
material graph, reachable textures/images, Principled links, paint channels, color
attributes, node-graph layer heuristic and missing-material/object errors. This is
inspection only; it does not reproduce Mixar's custom Paint layers or generation.

P7 proxy instance selection is verified by `tests/proxy_instances.py` with two fake
bridges: tools/list remains usable, list/select/release work, forwarding targets the
selected bridge and unknown selection errors. `tests/scene_pin_e2e.py` adds
connection-level scene pinning: a proxy pins `PinScene`, `scene_overview` and
`execute_bpy_script` see it through `bpy.context.scene`, the base scene is restored
after release, and a missing scene returns `SCENE_NOT_FOUND`. This is process/scene
selection, not Blender UI instance/session binding.

P8 assembly inspection is verified headless by `tests/assembly_blender.py`:
parent/child tree, parts, constraints, bounds/bottom Z, duplicate mesh parts, depth
limits and missing-root error. It is hierarchy inspection, not physical validation.

P9 spatial constraints are verified headless by `tests/spatial_blender.py`: AABB
overlap/separate, parent-child flag, constraint target, below-ground list, missing
object and no mutation. P10 group measurement is covered by the same test: union
bounds, group pair relationship and partial missing-member result. P11 group
transform is verified there too: authored offset, 90° rotation and uniform scale
around a pivot, exact restore, revision change, selection/active preservation,
stale refusal, missing-object refusal and a non-uniform-parent shear rollback. P12 typed
scene-graph queries are verified by `tests/scene_graph_blender.py`: roots, children,
descendants, ancestors, describe, limits and missing object. P13 recent-project
listing is verified by `tests/projects_blender.py`: dedupe, current/dirty, missing
file, limit and absent recent-files. P14 node-layer material editing is verified by
`tests/material_layers_blender.py`: create/assign, set color/factor/enabled/blend,
remove and reconnect, missing material/layer. P15 deformation evidence is verified
by `tests/deformation_blender.py`: posed-vs-rest displacement, zero-at-rest,
frame/pose restore and missing rig. P16 asset catalogs are verified by
`tests/asset_catalogs_blender.py`: UUID/path/name, ALL entry, parse error, missing
library. P17 deferred restore is verified for confirmation, safety checkpoint, SHA
check, scheduled callback, request record and an end-to-end open: the checkpoint
marker returns, the target is open and clean, and the bridge keeps serving on the
same instance (`tests/restore_e2e.py`). P18 recent-project open is verified for
confirmation, recent-file resolution, clean schedule and dirty refusal, plus an
end-to-end open (`tests/project_open_e2e.py`): the target marker replaces the
current scene, the filepath is the recent project, it is clean and the same bridge
instance keeps serving. These are
AABB/hierarchy/node-graph, measured-vertex, catalog-file and scheduling analyses;
live restore/project open, BlenderKit and Mixar Paint remain missing.

P19 local operation history is verified headless by `tests/operations_blender.py`:
mutating calls are logged with status/request id/objects/arguments/scene revision,
read-only calls and `read_only` scripts are skipped, script text is absent from the
log, stale refusals are recorded as errors, and list/get/filter/summary/limit and
missing-id behavior are covered. Lease tagging/filtering/summary, confirm-gated
prune by keep_last/age and clear are covered at the end of the same test. The log is
local metadata; the lease is a grouping tag, not an undo stack or Blender lock.

P32 MCP task handles are verified by `tests/mcp_tasks_e2e.py`: a modern client
opts into `io.modelcontextprotocol/tasks`, submits a render job, receives a
`resultType: "task"` handle, polls `tasks/get` to completion with the output file,
acknowledges `tasks/update`, gets an error for a missing task id, and sees
`tasks/cancel` return an empty acknowledgment while a finished task stays completed.
Task status notifications are verified by `tests/mcp_task_notifications_e2e.py`:
`subscriptions/listen` acknowledges the task ID, the proxy emits
`notifications/tasks` for initial/terminal states with
`_meta.io.modelcontextprotocol.subscriptionId`, the completed notification embeds
the job result and output file, and a client without the tasks capability gets
`-32021`. Per-percent progress notifications remain absent.

P34 asset catalog assignment is verified by `tests/asset_catalogs_blender.py`:
`assign_asset_catalog` requires `confirm=true`, rejects files outside configured
asset libraries and the currently open file, refuses a stale `expected_sha256`, and
requires the catalog UUID to exist in `blender_assets.cats.txt`. A successful write
creates a safety copy in the bridge temp folder and rewrites the library in a child
Blender; the test covers assignment persistence, idempotent no-op, clear-to-All,
unknown catalog, missing asset, unchanged parent scene and `.blend1` suppression.
The narrow assignment covers one datablock at a time; BlenderKit/cloud writes remain
absent.

P31 generic ComfyUI workflow jobs are verified by `tests/comfy_jobs_blender.py`:
submit posts the workflow and returns a prompt id, invalid/node-error workflows are
refused, get reports completed/failed/running/queued/unknown and output filenames,
cancel deletes pending prompts, refuses running prompts (global /interrupt) and
treats finished prompts as no-op. Fake-server tested; live ComfyUI was offline.

P30 local moodboard is verified by `tests/moodboard_blender.py`: add copies of
observation/local images, newest-first/tag listing, mean RGBA/palette inspection,
bounded crop, padded 2x2 contact sheet dimensions, video file validation,
`include_frame=true` poster decode of a generated 2-frame MP4 (fps/frame count,
bounded PNG, frame clamping and refusal of an undecodable file) and a multi-frame
`frames=[0,1,99]` request returning three bounded PNGs with the last frame clamped
plus a 66x66 contact sheet. It is a local image album; generation, video streaming
and cloud moodboard are absent.

P29 local rules are verified by `tests/rules_blender.py`: add/list/sort/filter,
update priority/text/enabled, active rules in `get_capabilities`, remove, missing-id
errors and disk persistence. Rules are instructions for the client agent, not an
enforcement layer.

P28 ComfyUI queue status is verified by `tests/comfy_queue_blender.py` against a
local fake HTTP server: running/pending ids, history completion flags, limit and
unavailable-server errors. `comfy_queue` is read-only and does not submit or cancel
workflows; live ComfyUI was offline during this audit.

P27 paint channel overrides are verified by `tests/paint_masks_blender.py`: per-layer
channel Mix chains and normal Bump chains follow the layer factor/mask,
`set_paint_layer` updates the override value and factor, and removing a layer
rebuilds the remaining channel chain back into Principled. `tests/paint_channels_blender.py`
covers arbitrary available float, color and vector Principled channels by alias or
socket name (coat/sheen/transmission/IOR/emission, tints, subsurface radius/tangent),
RGBA normalization, XYZ vectors, per-socket range clamping, missing-override refusal
and chain rebuild after removal. Not a full Mixar Paint layer stack.

P38 local paint-project presets are verified by `tests/paint_projects_blender.py`:
a bridge-created material with base channels, noise mask, float/color/vector overrides and
normal bumps is saved as JSON, listed, replayed onto another object with matching
base values/layers/masks/channels, overwritten on a second save and removed. Names
with path separators are rejected, image-mask pixels are not copied, and the current
file is never saved. These are local layer presets, not Mixar Paint project objects.

P40 bundled documentation search is verified by `tests/docs_search_blender.py`:
`search_documentation` searches the release docs copied into the package/install,
ranks all-term line matches (with an any-term fallback), returns file/line snippets,
and covers empty, no-match, limit and overlong queries. The development tree searches
the repository `docs/`; packaged installs search their bundled `docs/` folder.

P45 local terrain heightmaps are verified by `tests/terrain_blender.py`:
`list_terrain_assets` reports local heightmap dimensions, and `import_terrain_asset`
builds an 81-vertex/64-face grid from a 16x16 gradient with matching X/Y bounds,
height range, simple material and active object without saving the file. Missing
paths and invalid subdivisions are refused. This is local heightmap import, not a
cloud terrain catalog.

P46 typed animation inspection is verified by `tests/animation_blender.py`:
`inspect_animation` reports the active action and Blender 5.x slot, 7 fcurves/14
keyframes across location/rotation/shape-key paths, frame range, NLA strips, one
driver expression and shape-key animation; `include_fcurves` returns keyframe
frames/interpolation, action filters and missing object/action errors are covered.
It is read-only evidence, not a motion-quality verdict.

P47 typed node-tree inspection is verified by `tests/node_tree_blender.py`:
`inspect_node_tree` reports material/world shader trees, geometry node groups and
compositor trees with node types, links, referenced groups, frames and optional
socket defaults; bounds/truncation and missing/unknown owner errors are covered.
It does not evaluate node output or prove a shading result.

P48 video contact sheets are verified in `tests/moodboard_blender.py`: three decoded
frames (`frames=[0,1,99]`, last clamped) plus `contact_sheet=true`, `columns=2`,
`gap=2` produce a 66x66 PNG with correct grid metadata and SHA-256. The sheet is
composed in the child from decoded frames and stored beside them; video is not
streamed.

P49 connection scene pinning is verified by `tests/scene_pin_e2e.py` as described in
P7: `bridge_pin_scene`/`bridge_release_scene` target a scene context without
switching the Blender window. The pin is saved per bridge instance in `pins.json`
and restored after a proxy restart; release removes it. Operator-heavy tools may
still use the window scene.

P50 checkpoint Comfy templates are verified by `tests/comfy_templates_blender.py`
with a fake local server: `checkpoint_txt2img` posts the expected CheckpointLoaderSimple,
CLIPTextEncode, EmptyLatentImage, KSampler, VAEDecode and SaveImage graph with
dimensions/seed/sampler/prefix; `checkpoint_img2img` uploads a local source and posts
LoadImage/VAEEncode with the requested denoise. Template/parameter errors are
covered. Model weights and custom nodes are user-provided.

P26 evaluated mesh inspection is verified by `tests/mesh_inspect_blender.py`: a
Subdivision Surface modifier increases evaluated edge/polygon counts, UV stats are
reported for the evaluated UV layer, and `source_mapping` follows evaluated count equality:
`index_preserved` for topology-preserving modifiers and `unavailable` for Subsurf.
For topology-changing modifiers `source_surface_map` adds a bounded
nearest-authored-surface sample (nearest polygon/vertices, min/mean/p95/max distance),
explicitly `exact: false`; `source_map_sample=0` disables it. The authored seam/UV
checks and no-mutation assertions still pass.

P25 exact UV metrics are verified by `tests/uv_metrics_blender.py`: two identical
UV quads and one separate quad report exactly 1.0 overlap area, one overlapping
polygon pair, total/union fractions 1/3 and 1/2, and texel density 512 at 1024
resolution; a separate UV layer reports zero overlap. Missing UV/object errors are
covered. This is authored-mesh triangle clipping, not evaluated-topology overlap.

P24 paint-layer masks are verified by `tests/paint_masks_blender.py`: noise and
checker masks build texture/ramp/multiply nodes, the mask multiplies the layer
factor, `set_paint_layer` updates the masked factor socket and `remove_paint_layer`
removes the mask nodes while reconnecting the chain. Invalid mask types and missing
image paths are refused before material creation.

P23 asset metadata is verified by `tests/asset_inspect_blender.py`: a child Blender
reads object/material description, author, tags, catalog id, preview availability,
dimensions/mesh stats and material node counts; with `include_preview=true` it
exports a stored ID preview as a bounded PNG (dimensions, SHA-256, byte size and mean
RGBA, max 512 px), and an asset without a preview reports `extracted: false`. The
parent scene and filepath stay unchanged, and missing asset/type/path errors are
covered. Asset-to-catalog writes are covered separately by P34.

P22 display transforms are verified by `tests/display_transform_blender.py`:
`transform_observation` produces a resized, padded, 90°-rotated image with an
explicit root-source affine; a display-pixel pick inverts the whole chain and hits
the same cube/source pixel as the original source pick. Wrong transform ids and
invalid rotations are refused. Crops of rotated transforms remain axis-aligned
only; fractional source rectangles return `AMBIGUOUS_TARGET`.

P21 procedural materials are verified by `tests/procedural_materials_blender.py`:
six presets build the expected texture/ramp nodes into Principled Base Color with
roughness/metallic, material-only creation works, append/replace-slot assignment is
checked, and missing object/bad preset/bad slot errors leave the scene unchanged.
These are local Blender nodes, not Mixar AI generation or Paint masks.

P20 frozen geometry is verified by `tests/r1_blender.py`: an immutable observation
stores evaluated mesh triangles, materials and UVs; after moving the cube by 2 m,
`pick_surface` still hits the frozen surface with UVs and exact source mapping while
reporting the live revision and `stale: true`. Snapshot-unaware tools still refuse
immutable mode, and oversized captures report `snapshot_geometry=false` rather than
a partial snapshot.

## Remaining parity boundaries

1. **Cloud/account/AI generation** — BlenderKit, cloud terrain, Trellis2/PBR, Mixar AI
   generation and a local VLM are not implemented; the add-on stays local/self-hosted.
2. **Native OS/UI input** — arbitrary clicks, menus, text entry and Blender UI
   instance/session binding remain outside the semantic-UI scope. `ui_act` +
   `ui_call_status` cover semantic state and in-process receipts.
3. **Exact topology correspondence** — source indices are exact only when counts are
   preserved; topology-changing modifiers get a nearest-authored-surface sample.
4. **Node output evaluation** — `inspect_node_tree` reports graphs; it does not
   evaluate shader/compositor output or issue a shading verdict.
5. **Video streaming** — the bridge decodes frames and contact sheets, not a live
   stream.
6. **Operator-heavy scene-pin proof** — pins persist per bridge instance, but tools
   that use the window scene rather than `bpy.context.scene` may ignore the pin.
7. **Per-percent progress** — the MCP tasks extension forbids `notifications/progress`
   on the task stream; job progress remains available by polling job records.
6. **Docs search and eval harness** — offline API/manual search, agent-turn evals.
7. **Native UI layer** — instance/session/release binding, widget/menu/text-entry
   automation, waits and durable receipts behind an explicit OS-level boundary, not
   inside the stock add-on today.

## Source references

- [Mixar](https://github.com/Mixar-AI/mixar-app) — local `605ebe3`, remote
  `e0575bb` (2026-10-18).
- [Loopcut](https://github.com/Samffprice/loopcut) — local `f99b61a` v0.2.6,
  remote `9173a44` v0.2.9 (re-fetched 2026-10-22; prior audit `23e94d4` v0.2.7).
- Mixar UI schemas: `src/scripts/mixar/modules/common/ui_control/core/schema.py`.
- Loopcut developer manual: `DEVELOPING.md`, `CLOUD_TOOLS.md`, `RENDER_JOBS.md`,
  `VISUAL_INSPECTION.md`.

When an upstream feature is closed/cloud-only, record it as out of scope rather
than pretending parity. When a local feature is implemented, update this table,
`docs/KNOWN_GAPS.md`, the agent skill and the tests in the same change.
