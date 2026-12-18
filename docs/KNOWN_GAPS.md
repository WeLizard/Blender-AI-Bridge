# Known gaps and roadmap

This file is the truthful status board. If a feature is not listed as implemented,
do not describe it as working in the guide, skill or chat. Work on the open
items is queued in [TASKS](TASKS.md).

**Development candidate:** 0.4.108. **Status:** S2 managed slots, S3 principal/write-lease admission and retained recovery implemented. Qualification is recorded per exact source/archive/run; normal-profile activation remains separate. See [retained recovery](RECOVERY.md) for supported evidence and compatibility limits. R0 complete; R1 partially complete; R2 partially complete; R3 partially complete; R4–R7 pending. Historical Phase C (0.4.87): 271 tests run, 269 passed, two skipped; 15 separate harness tests run and passed. Native evidence is recorded per archive and run. Upstream parity audit: [PARITY](PARITY.md). Proposed release gates: [RELEASE_CRITERIA](RELEASE_CRITERIA.md).

In-place save (Codex line 0.4.105, merged in 0.4.108) is implemented for a named, existing document. The guard checks the scene revision and the observed file metadata before the native operation. The token represents the disk state at observation, so it cannot detect external edits between loading and first observation. It cannot cover simultaneous changes to other scenes or concurrent external writers during the save. See the [save workflow](../skills/blender-ai-bridge/references/tools.md#save-the-open-document-in-place).

Edit Mode handoff (Codex line 0.4.104, merged in 0.4.108) supports one local single-user mesh in one scene.
The journal reads current selected faces on demand. The material writer checks the
selection token and requires the normal lease. It avoids arbitrary-script diffs.
Scene revision checks, undo and individual commands can still block the UI.
The queue budget is cooperative. Native responsiveness in a production window remains unverified.

## Implemented and verified

- Localhost MCP bridge with bearer auth, discovery, stdio proxy, legacy and
  MCP 2026-07-28 discovery, stale-port recovery.
- The 0.4.108 development registry declares 176 tools: 170 add-on tools plus six proxy tools. This count is not a claim of native coverage; supported recovery and its evidence limits are documented in [RECOVERY](RECOVERY.md).
- 0.4.89 candidate P1 corrections: known no-effect observation/render rejections may preserve a
  lease; any failure once execution has begun or may have begun closes/drains the lease. Typed slot pose/shape writes check
  requested RNA channels and fail closed on ambiguity; active pose constraints remain blocked.
  Rollback is limited to requested channels: pose tracks attempted writes, while shape-key writes
  restore saved requested values. See [S3 authority](S3_AUTHORITY.md) and [managed
  slots](AGENT_SLOTS.md). Qualification is recorded per exact source/archive/run; implementation
  alone is not qualification.
- Strict input schemas, nested validation, `INVALID_INPUT` envelopes.
- Sessions and `SESSION_NOT_FOUND`; `get_capabilities` with channels/modes/
  delivery/coordinates/limits/session.
- Canonical observation cores, registry, channel artifacts, transform pointers.
- Source-pixel observations, pick, crop, compare, multi-view capture.
- Scene revision covering transforms, vertices/UVs/weights (bounded), shape keys,
  modifiers, armature rest/pose, lights, world/node values, frame/subframe,
  selection, engine and shading.
- State guard with real restore reports and `STATE_RESTORE_FAILED`.
- Source-pixel and translation-only display-pixel crop/pick with transform ids,
  strict bounds, source/delivered artifact roles and crop source raster.
- Perspective and orthographic known-point tests through `world_to_camera_view`.
- R2 pick core: depsgraph instance/persistent id, evaluated triangle and
  barycentrics, exact/unavailable source-face mapping, material slot, all UV sets,
  geometric/best-effort shading normals, `all_intersections`, multi-id
  `selected_objects_only`, `NO_SURFACE_HIT` and `UV_UNAVAILABLE`. Since 0.4.105 the hit UV is
  the corner (loop) UVs of the reported loop triangle (`triangle_loops`) at its barycentrics,
  so n-gons with non-affine UVs match the renderer, and `selected_objects_only` keeps listing
  the surfaces in front of the target as `occluders` (live and immutable). Proof package
  `tests/surface_address_proof.py` (BAB-67) checks image pixel, location, barycentric rebuild,
  UV on both sides of a seam and on a non-affine hexagon, `unavailable` mapping under a
  modifier, occlusion and refusals against analytic answers.
- Local ComfyUI MoGe depth/normals, promptable SAM3, read-only queue/history
  (`comfy_queue`), generic workflow submit/poll (`submit_comfy_workflow`,
  `get_comfy_job`) and pending-only cancel (`cancel_comfy_job`; running prompts are
  refused because `/interrupt` is global). `list_comfy_templates` and
  `submit_comfy_template` add standard checkpoint txt2img/img2img graphs with local
  img2img upload. Fake-server tested; a live owner Comfy/model workflow was not exercised by this release qualification. This is not a statement about whether the owner's ComfyUI server is online. Configured shared mode rejects unintegrated submissions.
- Agent skill, AGENTS.md, documentation system, conformance/skill/docs checks,
  and `search_documentation` local keyword search over the bundled release docs.
- GUI viewport state, PNG capture via `Window.screenshot`, and semantic orbit/pan/
  zoom/frame-selected/center-cursor navigation with exact state restore in live tests.
- Semantic UI context/observe/act: window/screen/workspace/area/region tree,
  `ui_token` stale refusal, workspace/mode/shading/overlay/gizmo/region/view/editor
  actions, and optional UI observation images. Live test restores every touched
  setting; workspace switching is reported as deferred because Blender applies it
  after the current UI handler.
- Authored mesh seam inspection (marked/boundary/non-manifold/UV-discontinuity
  edges per UV layer) and UV-map inspection (bounds, area/ratio, islands,
  degenerate/outside polygons, UV-seam counts), plus `inspect_evaluated_mesh` for
  the after-modifier topology/UV seams. Exact source indices across
  topology-changing modifiers remain unmapped, but a bounded nearest-authored-surface
  sample (`source_surface_map`, `exact:false`) reports polygon/vertex correspondence
  and distances; both are verified headless.
- Local scene tabs: list scenes with window bindings and dirty state, create an
  empty scene, switch a window binding without saving. Stale `expected_scene` /
  `expected_scene_revision` refused. Live switch/stale/restore verified.
- Local asset libraries: list configured libraries, parse `blender_assets.cats.txt`
  catalogs, search datablock names in local `.blend` files, read asset metadata
  (description/author/tags/catalog id/preview availability plus object/material
  stats) in a read-only child Blender, optionally export the stored ID preview to a
  bounded PNG (max 512 px, dimensions/SHA-256/byte size/mean RGBA), assign or clear
  one asset's catalog UUID with `confirm=true` after a safety copy (configured-library
  and stale-SHA checks), and append/link one asset with stale-revision refusal.
  `list_terrain_assets`/`import_terrain_asset` discover local heightmap images and
  build a displaced grid with a simple material. Headless search/append/metadata/
  material/stale/assignment/terrain tests pass. Cloud catalogs, BlenderKit and cloud
  terrain assets are not available.
- Recovery checkpoints: create a copy of the current unsaved state in the bridge
  temp folder with metadata/size/SHA-256; list checkpoints. Open filepath stays
  unchanged. S3 rejects `restore_checkpoint` with
  `LEASE_UNSUPPORTED_DEFERRED_EFFECT` before scheduling a document replacement.
  The owner can open a chosen checkpoint in Blender, followed by fresh context
  and a new lease. Earlier `tests/restore_e2e.py` callback evidence is historical;
  it does not qualify deferred restore through the current authority guard.
- UV metrics: `inspect_uv_overlap` gives a sampled grid estimate, while
  `inspect_uv_metrics` computes exact triangle overlap by clipping, UV/world area
  and texel density within triangle/pair budgets. It does not count self-overlap
  within one polygon; evaluated-topology overlap remains outside this metric.
- BAB-34 authored UV PNGs: `inspect_uv_artifacts` returns the layout and relative area
  stretch map for one named layer. The Windows headless MCP test checks both PNGs,
  the authored UV values and preservation of selection, UV layers and mode.
- BAB-68 texture against form: `inspect_texture_alignment` scans one object or its selected
  faces in one call and reports, per pair of lines, the signed distance along the surface
  between a form line (a crease of the evaluated mesh, or the middle of a soft fold) and a
  texture line (a boundary of colour or pattern, or a thin line) with mesh addresses and
  PNGs. Sampling is on the surface, not through cameras, so occlusion and UV seams do not
  enter. Checked on surfaces with a painted, known answer: 17 portable controls
  (`tests/test_texture_alignment.py`) and the same through `bab` on an isolated background
  Blender (`tests/texture_alignment_proof.py`); results and stages are in the
  [BAB-68 report](audits/2026-12-17-agent-tools-survey/BAB-68-texture-alignment.md).
  Limits: it reads one image feeding Base
  Color per material (a layered mix is read through its first image only; UDIM tiles, images
  above 8192 px a side and procedural colour are reported as not comparable); Object Mode
  only; up to 300 000 evaluated triangles; a form line shorter than 1.25 corridors is
  ignored by the line scan (small raised details are read by the detail scan, BAB-72); normal and
  height maps are not read; a texture line with no form line beside it is not reported; a
  texture line
  within about 20 sampling steps of a stronger one is not reported separately; positions
  are good to about two sampling steps (four texels by default), and a boundary of pattern
  alone can read up to two steps toward the busier side. The call blocks Blender until it
  returns (`max_seconds`, 20 by default); on a large garment it then stops with `partial`
  and names the form lines it did not examine. It does not judge which line is wrong.
- BAB-72 details against their paint: the same call (`look_for`) finds small raised or sunk
  parts of the mesh and compact patches of Base Color, pairs them and reports how far each
  paint lies off its relief (vector along the surface, overlap, mesh addresses, close-ups
  with both outlines). Paint with no relief under it is listed with a reading: a soft patch
  of the same hue with no step beside it is a candidate for baked-in light or shadow.
  Checked on 5 portable controls with 14 drawn details and through `bab` on an isolated
  background Blender; results are in the
  [BAB-72 report](audits/2026-12-17-agent-tools-survey/BAB-72-details.md). Limits: paint
  weaker than about 4 units of CIELAB against its surroundings is not found, so a relief with
  faint paint is `relief_only`; a shadow painted right beside a relief can pair with it as
  shifted paint; folds of cloth and other bumps are listed as `relief_only`; details narrower
  than an eighth of `detail_size` (3 % of the diagonal by default) or wider than it are not
  seen; a reading of shade is a sign, not a verdict; normal and height maps are not read. On
  a whole character the two scans share `max_seconds`, and the line scan usually ends
  `partial` at the default limit.
- Optional ProPBR worker in the local child queue. Inspect, Scan, Bake, Audit
  and Seams produce reports or maps for pinned inputs. Assigning maps in
  Blender and packing or exporting an updated model are separate actions.
- Durable render jobs: single frame, PNG sequence and MP4, temp snapshot, child
  Blender process, persisted JSON records, per-frame progress, `BUSY` guard,
  FIFO queue via `queue=true`, cancel of running or queued jobs, attached-process
  cancel and post-reload state. `submit_export_job` adds GLB/GLTF/FBX/USD/STL/OBJ
  child exports on the same queue. The open file is never saved. No Comfy job
  kind, unattached-child cancellation or progress notifications.
- Material graph, texture/paint-channel and color-attribute inspection. The
  paint-layer view is a node-graph heuristic; it is not Mixar Paint layer parity.
- Local node-layer materials: `create_layered_material`, `set_paint_layer` and
  `remove_paint_layer` build/edit RGB+Mix chains into Base Color, with optional
  noise/checker/image masks (scale/contrast/detail/UV map) multiplied by the layer
  factor plus per-layer overrides for any available float, color or vector Principled
  channel (roughness/metallic/alpha, coats, sheen, transmission, IOR, emission
  strength and tints, subsurface radius, tangent and similar) and normal Bump
  strength/distance. `create_procedural_material`
  adds noise/wood/marble/checker/gradient/brick texture-node presets and optional slot
  assignment. `save_paint_project`/`list_paint_projects`/`load_paint_project`/
  `remove_paint_project` store and replay the node-layer stack as local JSON presets
  (image masks reference paths; pixels are not copied). No Mixar Paint project layer
  objects or AI material generation.
- Image color spaces: the shared bridge helper supports `srgb` and `data` roles.
  Its sRGB role resolves through `interop_id='srgb'` or
  `srgb_rec709_scene`/`srgb_rec709_display` when the active OCIO config lacks the
  generic identifier, and fails closed if neither resolves. Blender versions without
  `interop_id` use the validated legacy `name`/`is_data` path. Bridge-created material
  masks and terrain heightmaps use the data role (`is_data=True`) so masks are not
  color-transformed and height values are read linearly. Image masks use separate
  datablocks and do not repurpose an existing color image. `inspect_material` reports
  `colorspace`, `interop_id` and `is_data` for reachable images.
- Mid-Poly PBR validation and Tripo salvage (`TZ_MIDPOLY_PAINTING.md` Phase 1):
  `pbr_validate` (read-only, `reader` role, no lease or undo) evaluates Principled
  inputs across `midpoly_tripo`/`relaxed`/`stylized` profiles: Base Color `[30, 230]`
  sRGB bounds and normal-correlated baked-lighting gradients (for meshes with ≥24 unique
  normals), Roughness std/entropy/`[0.20, 0.85]` corridor, border-aware binary Metallic,
  Normal Map strength and FWN compatibility (materials without a Normal Map pass), M-01
  colorspace/UV checks, and bmesh face orientation. `rebuild_pbr_from_source` (`writer`
  with S3 lease, `dry_run`, undo) preserves Base Color and UVs bit-for-bit, clamps/keeps
  an optional Normal Map, and builds procedural Roughness/Metallic/Bump/Bevel inside an
  idempotent `BAB_REBUILT_PBR` node group. Procedural outputs are for Cycles/lookdev and
  must be baked before glTF/GLB or Unity export (`M-07`). Verified in Blender 5.3
  headless `tests/pbr_midpoly_blender.py` (26/26 checks, including Cycles CPU `EMIT` bake
  of Roughness and binary Metallic). Limits: the profile numbers (`metal_threshold=0.72`,
  `roughness_min_std=0.02`, `albedo_out_warn=0.02`, `noise_scale=45.0`, `bump_distance=0.002`,
  `bevel_radius=0.004`, `normal_strength_max=0.45`) were tuned on one known Neiri costume, so a
  uniform leather strap with metal hardware reads as metal, and a clean uniform material is
  reported as needing noise. Validation is technical plus plausibility only; it is not an artistic
  verdict (BAB-56, [audit](audits/2026-12-06-meshquery/README.md)).
- MeshQuery UV-seam vertical slice (`GEO-08`, `tools/mesh_query.py` +
  `tools/mesh_query_unwrap_worker.py`): `mesh_snapshot` (read-only Object/Edit Mode
  in-memory SQLite edge/face index, separate `topology_hash`/`geometry_hash`/`uv_hash`/
  `transform_hash`/`seam_hash`, part provenance), `mesh_query` (parameterized `SELECT` filters,
  aggregates, lease-gated overlay), `mesh_path_candidates` (K-diverse scale-invariant paths,
  visibility exposure, forbidden region avoidance, mirror coverage), `mesh_loop_candidates`
  (honest quad/boundary trace stopping cleanly on `pole_hit`/`non_quad_hit`/`constraint_hit`),
  `mesh_uv_trial` (exact split-vertex Euler topology `χ = V - E + F`, borders, genus,
  `disk`/`annulus`/`closed_sphere`, scale-invariant `bab_meshquery.seam_ratio_v1`, background
  Blender unwrap + Jacobian/overlap QA, `failed_candidate` gates, baseline delta), and
  `mesh_uv_commit` (S3-leased guarded commit to `UV_MeshQuery_Candidate` preserving geometry,
  weights, shape keys, material slots and source UVs). Verified in Blender 5.3 headless
  `tests/mesh_query_blender.py` (38/38 checks). Limits measured by the
  [MeshQuery audit](audits/2026-12-06-meshquery/README.md) (2026-12-06, Blender 4.3.2): part labels
  derive from material names, sculpt face sets or component numbers with hardcoded confidence, the
  snapshot hashes carry no `material_hash`, so a material rename, a faces→slot reassignment or a
  face-set edit leaves an old snapshot valid (BAB-54); `material_name` filters apply to
  `target="faces"` only (BAB-53); `overlap_truncated` gates nothing, `parts_summary` stops at 40
  without a flag and path cost omits the turn penalty above 50k edges (BAB-55).
- Mid-Poly PBR Phase 2 (`bake_mesh_maps` T1, `tools/bake_maps.py` + `tools/bake_maps_worker.py`):
  `writer`/`admin` S3-leased durable Cycles bake job running on a temp snapshot in `render_jobs`
  FIFO queue (supports `get_render_job` / `list_render_jobs` / `cancel_render_job` and MCP
  `bake-*` tasks) without mutating the open scene or filepath. Bakes `curvature`
  (`approximation: true`, world-space bmesh mean-curvature tanh encoding), `ao`, `ws_normal`,
  `position`, `thickness` (`approximation: true`, inside-raycast AO), `ts_normal`, and Principled
  `pbr_base_color`/`pbr_roughness`/`pbr_metallic` to `PNG16`/`PNG8`/`EXR` with `sha256` and
  `pixel_stats`. Verified in Blender 5.3 headless `tests/bake_maps_blender.py` (25/25 checks).
- Skin-weight queries (read-only, reader role, no lease): `inspect_vertex_weights` (given or
  selected vertices, Edit Mode included, with KD-tree mirror pairs and L/R-swapped per-group
  delta), `inspect_weight_asymmetry` (per-vertex mirror comparison with counts, top-N,
  by-group and by-height breakdown, unpaired vertices) and `inspect_bone_weight_zone` (zone
  stats, distance to the rest bone segment, sphere/box outliers, mirror zone, hard weight
  steps along edges and detached weight islands). Raw authored weights and rest positions;
  bounded JSON. `check_weights` also lists non-deform groups that carry weight and, on request,
  per-group hard steps and detached islands; `inspect_deformation` accepts a `vertex_group`
  region, measures edge/face stretch in pose (`stretch`) and reports shape-key deltas, values and
  driver states in pose (`shape_keys`), with mask modifiers switched off while measuring.
  `render_diagnostic_pass` renders the matching heatmaps (`weight`, `stretch`, `shape_key`).
  Before/after views are two calls on two copies; no side-by-side composite (BAB-35).
- Assembly inspection: parent/child tree, transforms, world/overall bounds, bottom
  Z, constraints, modifiers, mesh/armature stats and duplicate mesh parts, with
  depth/child limits. It is not a constraint solver or physical-fit validator.
- Spatial constraints: world AABB overlap/touch/separate/contains, axis overlaps,
  minimum AABB gap, parent-child flags, constraint targets and optional ground
  checks. It is AABB-based, not mesh-exact collision or physical fit.
- Group measurement: named groups, union AABB bounds, missing members and
  group-to-group AABB relationships.
- Group transform: authored world-space offset, XYZ Euler rotation and uniform
  scale around a median/cursor/origin/custom pivot, stale-revision refusal, undo,
  selection/active preservation, before/after locations/rotation/scale and a
  rollback when a non-uniform parent would require shear. Constraints/drivers may
  override evaluated results and are reported.
- Typed scene-graph queries: roots, children, descendants, ancestors and detailed
  object description, bounded by depth/items; collections are reported but not
  traversed.
- Recent-project listing from `recent-files.txt` with existence, size, mtime and
  current/dirty state. S3 rejects `open_recent_project` with
  `LEASE_UNSUPPORTED_DEFERRED_EFFECT` before scheduling an open. The owner opens
  the chosen project in Blender; the agent then observes fresh context and obtains
  a new lease. Earlier `tests/project_open_e2e.py` deferred-open evidence is
  historical and does not qualify the current guarded path.
- Display transforms: `transform_observation` resizes, pads and rotates (90/180/270)
  a delivered image and stores one root-source-to-delivered affine; display-pixel
  picks invert the whole chain. Crops of rotated transforms are supported only when
  axis-aligned; fractional source rectangles return `AMBIGUOUS_TARGET`.
- Frozen geometry snapshot: `immutable_snapshot` stores the observation camera and
  visible evaluated mesh triangles, instance metadata, material slots and UV sets
  in a bounded gzipped sidecar; `pick_surface` keeps hitting that geometry after
  scene edits and reports live revision/`stale`. Other geometry tools still require
  live mode; captures over 120k triangles, 1024 instances or 128MB report
  `snapshot_geometry=false` and exact queries refuse.
- Scene revisions and script diffs now include shape-key coordinates and common
  modifier settings/targets. Since 0.4.97 every vertex, UV and shape-key point is read
  in bulk (no sampling); vertex weights of very large meshes are still sampled
  (`diff.limited`). They round to 1e-5 and omit nested modifier collections, image
  pixels and some node properties.
  Equal revisions or `changes_detected=false` therefore cannot certify an
  entirely unchanged scene; use focused inspections for critical properties.
- Local moodboard: bridge-managed image copies from observations/local files,
  newest-first/tag listing, mean RGBA/alpha/palette inspection, pixel crop, padded
  contact-sheet grid, local video path validation, opt-in poster decoding of one or
  up to 8 frames through a child Blender (bounded PNGs plus fps/frame/duration
  metadata) and an optional frame contact sheet. No generation, video streaming or
  cloud moodboard.
- Local rules: persistent JSON instructions with tags, priority and enabled state,
  CRUD tools and active rules in `get_capabilities`. The bridge stores/exposes them
  but does not inject or enforce them; the client agent applies them.
- Local operation history: JSONL metadata records for mutating bridge calls (tool,
  status, request id, duration, scene revision, affected objects, redacted arguments
  and error code) with `list_operations`, `get_operation`,
  `operations_for_object` and `operation_history_summary`. `set_operation_lease`
  tags subsequent records; `prune_operations`/`clear_operations` require confirm.
  Script text is replaced by its length and steps by their count. All script
  executions, including `read_only` and `no_undo`, are recorded; dedicated read-only
  tools are not recorded. Script flags skip undo but cannot enforce read-only
  scene access. This is not an undo stack; a lease is a metadata tag, not a lock.
- Proxy multi-instance selection: `bridge_list_instances`,
  `bridge_select_instance`, `bridge_release_instance`; tools/list stays usable
  when several bridges exist, while bridge tools require a selection.
  `bridge_pin_scene`/`bridge_release_scene` pin a scene context per connection
  without switching the Blender window; stable client keys persist only their own namespace under
  `pins-v2/`; legacy shared `pins.json` is never inherited, while a missing scene returns
  `SCENE_NOT_FOUND`. Operator-heavy tools may still use the window scene. Blender UI
  instance/session/release binding is still not implemented.

## Add-on access (BAB-32, 0.4.90)

Implemented and verified headless (`tests/addons_blender.py`, 16/16, throwaway add-on in a
temporary `BLENDER_USER_SCRIPTS`): disabled installed add-ons are listed with `enabled=false`;
`inspect_addon` returns preference values with secret-looking keys redacted and bounded
docs (docstring, bl_info/manifest texts, README); `set_addon_preferences` writes only with
`confirm=true` and refuses secret/read-only keys; `call_addon_operator` pushes an undo
checkpoint and returns the bounded diff. Not verified: real Ctrl+Z after an add-on call
(`ed.undo` cannot run headless). Enabling/disabling add-ons is not exposed.

## Agent desk (BAB-31)

Implemented and verified headless (`tests/agent_desk_blender.py`, 24/24): the
`agent_workspace_dir` preference gives `execute_bpy_script` a `ws` object (modules from
that folder run with full, unsandboxed Python; `ws` file I/O is confined to the folder;
`ws.state` persists until the add-on reloads); `overlay_draw`/`overlay_clear`/`overlay_list`
store agent drawing layers (edges, per-face colored fills, segments, points, labels)
without scene, selection or undo changes; `edit_journal`
returns Edit Mode edge-selection and seam diffs polled once per second (meshes above
300k edges are skipped; changes inside one second merge). The GPU draw handler was seen
working once in a native Blender 5.3 GUI session (points and labels); in 0.4.91 edge
lines (1752 segments) and per-face fills (17008 triangles, UV stretch heatmap) were seen
drawing correctly over an 9856-face mesh in Edit Mode, depth-tested. Do not claim the workspace is a sandbox: enabling a
folder is the owner's trust decision.

## Owner activity under a lease (0.4.96)

Reads (`read_only` scripts, inspections) need no lease. Selection, view, mode, frame and
annotations rebase a lease even without `live_coedit`; an owner edit of a datablock the lease
wrote is `LEASE_CONFLICT`. A failed agent call keeps the lease. Verified by portable tests and
native `tests/lease_coedit_blender.py` (16 checks, real operators and depsgraph handlers in a
headless Blender) and in the owner's live Blender. Limits: classification relies on Blender's
update flags; owner edits on datablock types without a content digest (anything but objects,
meshes, materials and images) that the agent also wrote always count as a conflict; events
Blender emits after an agent call returns are attributed to the owner; with `live_coedit` off,
editing any other object still makes the next write `STALE_OBSERVATION`.

## Co-editing lease and ws_lib (0.4.92)

`live_coedit` is an owner preference, off by default. When on, the owner's edits and Ctrl+Z no
longer cancel an agent's lease: the revision is rebased before each write and counted in
`coedit_rebases`. The agent therefore writes over whatever the owner did a moment ago; scripts
must read live data inside the script, not reuse an earlier observation. Verified by portable
lease tests and live use; a simultaneous owner drag during an agent write is not tested.
Built-in `ws_lib/seams` needs the workspace folder (jobs are written there); its trial unwrap
starts a background Blender with the owner's user preferences, so other add-ons print their
own start-up errors into the job log. Mirror matching uses local coordinates with 1e-4 tolerance
and reports seams with no mirror edge as `no_partner` instead of guessing.

## Scene fingerprint cost (0.4.93)

Presence no longer fingerprints; its `scene_revision` is the last one an agent call computed and
may be `null` before the first call, with `scene_changed_since_revision` as a hint only. The write
fingerprint skips pixel sampling for clean file-backed images (path, size, source and flags only);
a change made while an image was dirty and then saved between two agent calls is caught only by
the depsgraph epoch, not by pixels. Mesh coordinate hashing still costs ~0.6 s per agent write on
a 10k-face character scene; it is not on the owner's editing path.

## Garment tools and reload (0.4.95)

`transfer_weights_robust` uses a uniform graph Laplacian (not cotangent weights) and needs the
source and targets without topology-changing modifiers; vertex normals decide the angle test.
`garment_penetration` measures the nearest body surface only: a garment vertex deep inside a
thin part can find the far side, and vertices further than `max_distance` are ignored. Both run
on the main thread (character scale: about 1.5 s together). `reload_bridge` reloads modules from
the installed folder; it cannot install files and the first install of 0.4.95 itself still
needs a Blender restart (0.4.94 and older have no reload). Leases, overlay layers and queued
calls are dropped by a reload.

## Overlay layers in snapshots (0.4.94)

`render_viewport` draws `overlay_draw` layers into its PNG (default `overlays=true`) over scene
depth taken from `draw_view3d` with the snapshot's matrices. The depth pass uses the viewport's
current shading (material preview costs one extra viewport draw) and briefly turns that
viewport's own overlays off; Blender does not redraw in between, the flag is restored in
`finally`. Without a GUI window there is no depth pass: layers then draw like `xray` (reported
as `overlay.depth=false`). Off-camera `current` views refit the viewport projection to the output
size (sensor fit auto); unusual `view_camera_offset`/lens-shift setups outside camera view are
not tested. Verified in an isolated native 5.3 window (`tests/overlay_snapshot_native.py`);
`observe_scene` and `capture_views` observations do not include the layers yet.

## Shared GPU admission (0.4.86)

Opt-in family coordination is implemented for participating Bridge workers and verified by portable scheduler, worker, recovery and admission tests. The scoped isolated synthetic native acceptance passed; normal-profile activation remains an owner action. This is not machine-wide GPU exclusion: manual UI, foreign processes and unintegrated async/Comfy/CV submit paths are not coordinated; those unintegrated paths are denied by the configured worker-admission guard. Shared roots require explicit configuration and restart after change. Prior work without owned technical completion proof remains a blocker; local incomplete inventory cannot invent a family-wide job. Running/unknown work has no TTL release, and archives are retained without automatic GC. Details and bounds: [SHARED_GPU](SHARED_GPU.md). Phase C principal and write-lease rules are specified in [S3 authority](S3_AUTHORITY.md); portable coverage does not establish GUI interaction or owner-profile activation.

## R1 — remaining

- **Bounded hashing**: linked-library and node data hashing is bounded; very large
  meshes are sampled.

## R2 — Pixel → surface → UV (remaining)

- Exact source-face mapping across topology-changing modifiers (nearest-surface
  sampling exists but is approximate).
- Panoramic projection and explicit `UNSUPPORTED_PROJECTION` behavior.
- Exact triangle/material/UV-set behavior for linked-library and multi-instance cases
  beyond the tested collection instance.
- Evaluated seam/UV inspection exists (`inspect_evaluated_mesh`); indices are
  `index_preserved` only for topology-preserving modifiers and otherwise unmapped.
- Exact UV metrics exist for authored meshes within a work budget; evaluated-
  topology overlap and renderer-level UV validity remain unverified.

## R3 — Rig, measure, compare, validate

- `inspect_object`: component ids resolved, authored/evaluated separation,
  source↔evaluated mapping.
- `inspect_rig`: weight normalization checks, region components and frame binding;
  `inspect_deformation` now provides rest-vs-pose mesh displacement evidence.
- `measure_geometry`: section, nearest/local surface, exactness, tolerance and
  uncertainty; current distance/intersection uses the first object per scope.
- `compare_observations`: native reprojection/explicit alignment, protected
  properties, per-criterion verdicts.
- `validate_task_result`: real measured verdicts (`pass/fail/blocked/unknown/
  not_applicable`), not only evidence presence.
- `plan_next_view`: frustum/occlusion/coverage analysis and cost, not presets.

## R4 — CV and ComfyUI

- Metric depth from raw `MOGE_GEOMETRY` + EXR/NPZ + camera FOV. Current preview is
  relative.
- VLM/scene description; QwenVL weights are not wired.
- Image generation, Trellis2 image→3D, PBR/UltraTex/StableMaterials.
- ComfyUI job tickets, idempotency, cancel, progress, one-heavy-job lock, durable
  history.
- Model weight hashes; current provenance records model identifiers only.

## R5 — RigStudio

- `rig_studio_command` now preserves RigStudio's versioned JSON response and its
  own token errors on the main thread. It does not add GUI undo to direct calls.
- `inspect_character_source` checks 52 ARKit names and bounded stored/evaluated
  deltas, plus restoration and basic skin/UV/material evidence. A source pass does
  not prove expression quality, GLB roundtrip or target-runtime behavior.
- `inspect_glb_character` checks embedded GLB/glTF morph POSITION deltas,
  skin references, UV coordinates and material references without scene import.
  External resources, unsupported required
  extensions and work beyond its limits remain unverified. A pass is artifact
  evidence, not source equivalence, visual quality or engine acceptance.
- Typed RigStudio workflow pack: capabilities → profile/model → landmarks →
  fit.preview/candidate → weights → existing rig, with
  `expected_revision`/`expected_scene_token`.
- No public RigStudio docs exist; use the local adapter contract.

## R6 — Durability and performance

- Child-process frame/sequence/MP4/export jobs and a FIFO queue exist; a Comfy job
  kind, unattached-child cancellation or per-percent progress notifications remain
  absent. Task status notifications are implemented for subscribed task IDs.
- Per-percent progress notifications and cooperative cancellation for long calls;
  MCP task handles and task status notifications exist for render/export/Comfy submissions.
  The tasks extension forbids `notifications/progress`; progress is polled from job records.
- **Boundary (not planned for the local add-on):** BlenderKit/cloud terrain and
  accounts, Mixar AI/Paint backend generation, native OS UI input, and a live video
  stream. Semantic UI receipts, local heightmap terrain, Comfy checkpoint templates
  and decoded video frames/contact sheets are the local equivalents.
- p50/p95, VRAM, FPS and UI-responsiveness measurements.
- Approval/step-budget/no-progress guard in the bridge.
- Diagnostic vision passes (`render_diagnostic_pass`): clay, matcap, wireframe (edge cage),
  uv_checker, material_id, normal, ao, depth and the skinning heatmaps weight, stretch and
  shape_key are implemented and verified headless with exact state restore. A scene's own
  compositor and sequencer are switched off for the passes that do not need them (an empty
  compositor tree used to leave no PNG at all). Normal is world-space encoded as n*0.5+0.5 over black; depth is the native
  Cycles Z pass remapped over the framed objects' view-axis bounds, with the metric bounds in
  metres returned in the pass `detail` (the image alone is not a metric measurement).
  BAB-30 closed: the earlier "compositor bypass under S3 admission" was a misdiagnosis — a
  marker-group bisect showed plain and admitted renders identical; the flat outputs came from
  pass-flag/socket ordering, signed normals clamped by PNG, and an unnormalized Z pass.

## R7 — Acceptance and release

- Fixture generator for AE-01…AE-24; only ad-hoc fixtures now.
- CI-like script for all tests and conformance.
- Version 0.5/1.0 release criteria and packaging.
- Agent UX: `outputSchema`, progressive tool discovery, actionable `remediation`,
  prompt-injection labeling, node-tree/scene-semantics inspection, API
  docs search, asset browsing, a benchmark suite, native UI button/menu/mouse
  automation, UI wait/receipts and a continuous viewport stream.

## Do not claim

- Exact immutable geometry snapshots or byte-identical observation pairs.
- Instance/triangle/barycentric/source-face mapping as fully exposed.
- Section/local-surface/exact measurement or real task verdicts.
- Metric depth, VLM scene description, image generation, Trellis2 or PBR.
- Per-percent progress notifications and cooperative cancellation; task handles and
  status notifications cover job submissions. The tasks extension forbids progress
  notifications on the task stream; poll job records for progress.
- Native node evaluation or a shading verdict; `inspect_node_tree` reports the
  graph and optional socket defaults but does not evaluate outputs.
  `inspect_animation` covers actions/slots/fcurves/NLA/drivers/shape keys.
- Native widget clicks, menu navigation or text entry through `ui_act`; it performs
  semantic state changes only.
- A blocking `ui_wait` for UI controls and UI receipts that survive a bridge reload;
  `ui_call_status` covers in-process action receipts only.
- Promptable SAM3 inside `analyze_reference`; use `segment_reference`.
- That `execute_bpy_script` is a hostile-code sandbox.
- That MeshQuery recognizes parts of an unlabeled model: `part_label` comes from material names,
  face sets or component numbers at a hardcoded confidence, and a snapshot keeps answering the old
  label after a rename or a faces→slot edit (BAB-54). See the
  [MeshQuery audit](audits/2026-12-06-meshquery/README.md).
- That every `mesh_query` filter is honored: `material_name` only affects `target="faces"`
  (BAB-53).
- That `policy_cost` is complete on meshes above 50k edges: the turn penalty is skipped there
  (BAB-55).
- That the `pbr_validate` profile thresholds are properties of materials: they are one Neiri
  costume's tuning, and brightness is not metal (BAB-56).
- Absolute metric depth read off the depth image alone; the metric bounds live in the pass
  `detail`, and AO on an isolated object carries no occlusion information by construction.

## How to update this file

Use the [explicit portable/native runners](DEVELOPMENT.md#current-candidate-and-separate-qualification-commands) for current qualification and record their actual result counts. Focused commands below are diagnostics with their own fixture/authority requirements, not evidence of a full release pass.

Move an item to “Implemented and verified” only when code, a test and the user-facing
docs/skill agree. Update [GUIDE](GUIDE.md), the agent skill and
[ARCHITECTURE](ARCHITECTURE.md) in the same change. Run:

```bash
python tests/contract_conformance.py --portable-only
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/r1_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/display_transform_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/viewport_headless.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/mesh_inspect_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/scenes_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/assets_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/checkpoints_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/uv_overlap_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/uv_metrics_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/render_jobs_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/materials_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/assembly_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/spatial_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/scene_graph_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/projects_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/operations_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/rules_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/moodboard_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/material_layers_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/paint_masks_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/procedural_materials_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/deformation_blender.py
# Historical/manual diagnostics only, not current release gates:
# S3 rejects deferred restore/open with LEASE_UNSUPPORTED_DEFERRED_EFFECT.
# python tests/restore_e2e.py
# python tests/project_open_e2e.py
python tests/ui_live.py
python tests/skill_check.py
python tests/docs_check.py
```


## Candidate translation first slice (0.4.82)

The four typed candidate extensions are implemented for bounded plain native meshes.
Factory Blender 5.2.3 integration verifies an unsaved source, fractional translation,
worker save/reopen, independent numeric/protected-state checks, NEW exclusive output
and stale-source refusal. Unit regressions cover durable keys, authenticated record/
report/artifact tampering, lost ownership, timeout reaping and publication intent
reconciliation. Native fixtures also check save cancellation/changes and mutual
legacy render/export admission. [Full domain and limits](CANDIDATE_TRANSLATION.md).

Complex rigs, materials, UV maps, modifiers, external assets, write adapters, live
merge, visual/artistic acceptance and an OS sandbox are not part of this slice.
The owner's installed addon is not updated automatically. Restarted jobs are readable
but cannot be silently rebound/accepted. Publication has no overwrite fallback and
does not claim a universal exactly-once filesystem transaction.

## Client context S1 (0.4.83)

Implemented client identity, independent stable scene pins, per-client audit labels, durable candidate idempotency namespaces and strict read-only `bridge_clients`; see [client context](CLIENT_CONTEXT.md). PR #1 adds durable candidate listing and owned-child cancellation. Worker isolation is implemented by S2 managed slots; S3 principal and write-lease admission is implemented as documented in [S3 authority](S3_AUTHORITY.md). Live owner sessions retain their loaded version until an explicit session-boundary upgrade.

The 0.4.83 revision encoder now covers large finite float32 mesh coordinates without int32/int64 overflow; obtain fresh observations after upgrading because the opaque revision encoding changed.

## S2 managed slots, 0.4.84

Implemented: persistent factory-only scene-copy slots, typed pose/shape/visibility edits and world-space measures, frozen ordinary image bundles, shared FIFO view-render tasks with contact sheets and cancellation, owned TTL/watchdog cleanup, and exclusive appendable selection publication. See [S2 scope and evidence](AGENT_SLOTS.md). Remaining: arbitrary bpy/full tool parity, OS sandboxing, custom provider portability, live merge, and automatic recovery of lost process ownership; S3 principal and write-lease admission is implemented. Managed family admission does not control foreign applications or manual UI.

## Legacy render and discovery stability, 0.4.85

Legacy final and viewport renders report operator cancellation and reject stale outputs. Discovery skips unrelated records for explicit selection and bounds auto-discovery probes; short success and transport-failure caches key the record path/stat, identity, port, token and request headers. Authentication failures and mismatched health identities are not cached. Fake HTTP regressions pass; native Blender qualification was not run for this maintenance slice.

## Command line (0.4.104)

`bab` ([README](../README.md#command-line-bab)) is a second front end over the same client
core as the MCP proxy; it is not a separate protocol. Limits: one client key is one client, so
two agents sharing a key share one lease and one scene pin (give each agent its own key); the
stored lease context is a bearer secret kept next to the discovery records, with the same file
protection as the bridge tokens; images are not printed, only saved with `--images`; MCP tasks
and `subscriptions/listen` have no CLI equivalent (poll `get_render_job` / `bab status`).
