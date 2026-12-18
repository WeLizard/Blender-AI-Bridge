# Work queue

Statuses: `[ ]` open, `[~]` in progress, `[!]` waits for the owner, `[x]` done and verified.

This is the project's single work queue (owner decision, 2026-11-15). Pick work here.
[KNOWN_GAPS](KNOWN_GAPS.md) stays the truthful status board: what is implemented and
verified, and what not to claim. An item is closed only under the same rule as there:
code, a test and the user-facing docs/skill agree, and KNOWN_GAPS is updated in the
same change. Record actual run counts from the
[explicit runners](DEVELOPMENT.md#current-candidate-and-separate-qualification-commands);
a module count is not a pass.

The items below were taken from the open parts of KNOWN_GAPS on 2026-11-15; the
roadmap stage is in brackets. Order inside a section is not a priority.

## Owner actions

- [!] **BAB-01 Native qualification of the 0.4.89 candidate.** Serial `tests/run_native.py`
  against an exact frozen archive in an authorized native window; portable tests do not
  establish GUI interaction. Done when the run report is recorded per source/archive/run.
- [!] **BAB-02 Normal-profile activation.** S2 managed slots, S3 principal/write leases and
  shared GPU admission are implemented and qualified only in isolated profiles; activating
  them in the owner's loaded profile is a session-boundary owner action.
- [!] **BAB-03 Observer native acceptance.** Blender/GPU runtime, add-on installation and
  external MCP-client acceptance of Observer 0.2 are still unperformed.
- [!] **BAB-64 Decisions gating the S4 audit follow-up.** Three are the owner's, not the agent's:
  whether `docs/MIGRATION_2026-11-04.md` (a record of where directories were physically moved) is
  exempt from the BAB-62 path sweep or scrubbed too; whether TZ §8 sources become public URLs or a
  narrow `.gitignore` exception; and whether code work starts on BAB-53/BAB-54/BAB-55 now or after
  the region contract (BAB-57) is read.

## R1 — scene revision

- [ ] **BAB-04 Bounded hashing made exact or declared.** Linked-library and node data hashing
  is bounded and very large meshes are sampled; revisions omit nested modifier collections,
  image pixels and some node properties, so equal revisions cannot certify an unchanged scene.

## R2 — pixel → surface → UV

- [ ] **BAB-05 Exact source-face mapping across topology-changing modifiers** (nearest-surface
  sampling exists and is approximate).
- [ ] **BAB-06 Panoramic projection and explicit `UNSUPPORTED_PROJECTION`.**
- [ ] **BAB-07 Linked-library and multi-instance picks.** Exact triangle/material/UV-set
  behaviour beyond the tested collection instance.
- [ ] **BAB-08 Evaluated-topology UV overlap and renderer-level UV validity.** Exact UV metrics
  exist for authored meshes within a work budget only.

## R3 — rig, measure, compare, validate

- [ ] **BAB-09 `inspect_object`:** component ids resolved, authored/evaluated separation,
  source↔evaluated mapping.
- [ ] **BAB-10 `inspect_rig`:** weight normalization checks, region components and frame binding.
- [ ] **BAB-11 `measure_geometry`:** section, nearest/local surface, exactness, tolerance and
  uncertainty; every object per scope, not the first one.
- [ ] **BAB-12 `compare_observations`:** native reprojection or explicit alignment, protected
  properties, per-criterion verdicts.
- [ ] **BAB-13 `validate_task_result`:** real measured verdicts (`pass/fail/blocked/unknown/
  not_applicable`), not only evidence presence.
- [ ] **BAB-14 `plan_next_view`:** frustum/occlusion/coverage analysis and cost, not presets.

## R4 — CV and ComfyUI

- [ ] **BAB-15 Metric depth** from raw `MOGE_GEOMETRY` + EXR/NPZ + camera FOV; the preview is relative.
- [ ] **BAB-16 VLM scene description**; QwenVL weights are not wired.
- [ ] **BAB-17 Image generation, Trellis2 image→3D, PBR/UltraTex/StableMaterials.**
- [ ] **BAB-18 ComfyUI job tickets:** idempotency, cancel of running work, progress, one-heavy-job
  lock, durable history (submit/poll and pending-only cancel exist).
- [ ] **BAB-19 Model weight hashes in provenance**; only model identifiers are recorded now.

## R5 — RigStudio

- [ ] **BAB-20 Typed RigStudio workflow pack:** capabilities → profile/model → landmarks →
  fit.preview/candidate → weights → existing rig, with `expected_revision`/`expected_scene_token`.

## R6 — durability and performance

- [x] **BAB-73 Save a named document without taking focus.** 2026-12-13, Codex line 0.4.105 (numbered BAB-66 there; merged into main in 0.4.108). 2026-12-18: 0.4.108 installed into the owner's live Blender 5.3.1 and hot-reloaded with no running jobs and a free lease; `bab tools` listed 176 tools including `inspect_texture_alignment`, `assign_edit_material` and `save_current_blend`; one read-only `inspect_texture_alignment` call on the open scene returned no errors. The lease, path, revision, file token and explicit confirmation are checked before native Save. Reopen passed in isolated Blender 5.3.1. Portable runner passed 402 of 404 tests with two platform skips. After an approved hot reload, the installed stdio proxy listed 175 tools, saved the open document in the same Blender process, verified the updated disk token and observed a clean file. The lease was released.

- [ ] **BAB-21 Comfy job kind on the render/export queue and unattached-child cancellation.**
- [ ] **BAB-22 Cooperative cancellation for long calls.** The tasks extension forbids
  `notifications/progress`; progress stays polled from job records.
- [~] **BAB-23 Measurements:** p50/p95, VRAM, FPS and UI responsiveness.
  2026-12-13, Codex line 0.4.104 (merged into main in 0.4.108). Queue budget between requests and exact Edit Mode material handoff
  implemented. Isolated Blender 5.3.1 registry checks passed (29/29). On one isolated
  garment with 84 selected faces, 25 registry reads took 2.95 ms median, 30.47 ms p95,
  137.79 ms max. Observation, acquisition and assignment took 727, 202 and 433 ms.
  Full production-scene GUI frame latency remains open.
- [ ] **BAB-24 Approval/step-budget/no-progress guard in the bridge.**
- [ ] **BAB-25 S2 slots remainder:** arbitrary bpy/full tool parity, OS sandboxing, custom
  provider portability, live merge, automatic recovery of lost process ownership.
- [x] **BAB-30 Diagnostic normal/AO/metric-depth passes on Blender 5.3.** CLOSED 2026-11-20.
  `render_diagnostic_pass` now ships clay/matcap/wireframe/uv_checker/material_id/normal/ao/depth
  (verified headless, exact state restore, pixel-level assertions incl. negative-normal face
  visibility and depth gradient). The earlier "compositor bypassed inside call_tool's S3
  admission" was a MISDIAGNOSIS: a pure-red marker compositor group rendered identically
  (red fraction 1.0) through plain script, read-only tool and write tool with full admission,
  and RenderLayers Image/Normal/Depth sockets matched plain-vs-write exactly (bisect probes,
  since removed). Real causes of the flat outputs: pass flags must be enabled BEFORE the
  RenderLayers node is created; Cycles normals are signed and PNG clamps negatives to black
  (fixed with n*0.5+0.5 remap + alpha mask); the Z pass needs explicit normalization (Map Range
  over framed view-axis bounds, metric bounds reported in `detail`); film_transparent must be
  True or alpha=1 keeps the background in the mask. 5.3 names: compositor output NodeGroupOutput
  (+interface socket), Map Range is ShaderNodeMapRange (output "Result"), Mix is ShaderNodeMixRGB
  (Factor/Color1/Color2), VecMath ShaderNodeVectorMath, AO socket "AO"/"Ambient Occlusion",
  scene.node_tree removed; Wireframe modifier evaluates to a cage but renders solid (diagnostic
  wireframe uses bevelled edge curves instead). No admission or authority change was needed.

## R7 — acceptance and release

- [ ] **BAB-26 Fixture generator for AE-01…AE-24**; only ad-hoc fixtures exist.
- [ ] **BAB-27 One script for all portable tests and conformance** (CI-like), with run counts.
- [ ] **BAB-28 0.5/1.0 release criteria and packaging** — proposed gates are in
  [RELEASE_CRITERIA](RELEASE_CRITERIA.md).
- [x] **BAB-31 Agent desk** (`tools/agent_desk.py`, 2026-11-20). Owner-trusted workspace folder
  (`agent_workspace_dir` preference) gives `execute_bpy_script` a `ws` object: full-Python modules
  loaded from that folder and cached until they change, file I/O confined to it, `ws.state`
  persisting between calls. `overlay_draw`/`overlay_clear`/`overlay_list` draw agent proposals
  (mesh edges by index, segments, points, labels) without touching scene data or selection.
  `edit_journal` reports Edit Mode edge-selection and seam diffs polled once per second.
  Headless `tests/agent_desk_blender.py`: 21/21 checks (32/32 with BAB-34/39 additions). Native 5.3 GUI check 2026-11-20: points
  and Cyrillic labels drawn over the owner's viewport (`screen.screenshot_area`), cleared after.
  Note: a plain add-on disable/enable reloads only the top module; submodules stay stale until
  they are dropped from `sys.modules` or Blender restarts.
- [x] **BAB-32 Add-on gaps** (audit 2026-11-20, 0.4.90). `list_addons(include_disabled=true)`
  shows installed but disabled add-ons with `enabled=false`; `inspect_addon` returns current
  preference values (secret-looking keys redacted) and bounded docs (docstring, bl_info/manifest
  texts, README); new `set_addon_preferences` writes only with `confirm=true` and refuses
  read-only/secret keys; `call_addon_operator` pushes an undo checkpoint (`label`, `no_undo`) and
  returns the bounded diff. `entry.module` is a string in 5.x, so names/versions/paths now come
  from `sys.modules`. Headless `tests/addons_blender.py` 16/16 (throwaway add-on in a temporary
  `BLENDER_USER_SCRIPTS`). Real Ctrl+Z after an add-on call is GUI-only and not tested headless.
- [x] **BAB-38 Co-editing lease** (2026-11-20, 0.4.92). Every depsgraph event (any click in
  Edit Mode) changes the scene revision, and undo/redo opened a new document epoch, so while the
  owner worked an agent's lease failed with `STALE_OBSERVATION`/`LEASE_TARGET_CHANGED` almost
  every time. New owner preference `live_coedit` (default off): the lease holder's revision is
  rebased to the live one at acquire and before each write (`coedit_rebases` in the lease
  status), Ctrl+Z only marks the scene changed. Exclusivity between agents, credentials, expiry
  and document/scene targets are unchanged; file load still invalidates. Agents cannot change
  the bridge's own preferences through `set_addon_preferences`. Portable tests in
  `tests/test_s3_authority.py` (28/28), `tests/addons_blender.py` 17/17.
- [x] **BAB-39 Built-in ws_lib** (2026-11-20, 0.4.92). `addon/blender_ai_bridge/ws_lib/` ships
  modules that `ws.load(name)` falls back to when the workspace folder has no file of that name
  (`ws.modules()` lists both). `seams`: islands with boundary-loop count (disk check),
  `asymmetric`/`mark_mirror` seam symmetry, `show`/`show_islands`, non-blocking `trial` unwrap in a
  background Blender (`unwrap_job`) with per-island area/conformal/flip metrics, and `heatmap`
  through `overlay_draw` faces. Headless `tests/agent_desk_blender.py` 32/32 including a real
  background unwrap. Used live on a 9856-face suit (81 islands, 10 non-disks found).
- [x] **BAB-40 UI stalls while the owner edits** (2026-11-20, 0.4.93). The presence record was
  refreshed after depsgraph events (at most once per second) and computed a full scene
  fingerprint each time: 814 ms on a 10-object scene with three 4K maps, so Blender froze about
  every second during Edit Mode work. Presence now reports the last computed revision plus
  `scene_changed_since_revision` without fingerprinting (`RevisionTracker.peek`). The fingerprint
  reads pixels only of dirty, generated or packed images (reading `image.pixels` copies the
  whole buffer, ~60 ms per 4K map). Tests: presence_blender (fingerprint call counter),
  slot_dirty_images_blender, agent_desk, test_s3_authority. Remaining cost: mesh hashing in
  `render._scene_revision` (~600 ms on that scene) still runs once per agent write.
- [x] **BAB-41 Overlay layers in snapshots** (2026-11-21, 0.4.94). `render_viewport` images were
  made offscreen (`render.opengl` / final render) and never contained `overlay_draw` layers, so
  agents could not see their own face colouring and the owner had to send screenshots. After the
  image is written, the layers are drawn into a `GPUOffScreen` with the snapshot's own matrices
  (scene/preview camera via `calc_matrix_camera`, or the viewport view refitted to the output
  size) over scene depth from `draw_view3d`, then alpha-composited onto the PNG; works for
  `camera`, `current` and preset views. Blender's own overlays are switched off for the depth
  pass only (outline and edit wire wrote depth in front of the surface and cut gaps along
  edges), then restored. New `overlays` argument (default true); result metadata `overlay`
  (`applied`, `layers`, `depth`, `covered_pixels`). Labels scale with the image. For the exact
  owner screen with Blender's own overlays `viewport_frame` (Window.screenshot) already exists.
  Native GUI `tests/overlay_snapshot_native.py` (isolated `BLENDER_USER_RESOURCES`) 14/14:
  occlusion behind geometry, no edge gaps in Object and Edit Mode, alignment off-camera, preset
  final render, clean image with `overlays=false`. Portable runner: 374/379, the 3
  `test_revision_receipt.ImagePixelFingerprint` errors predate this change (mock images lack
  `source`, added by BAB-40). Not checked yet: the owner's live Blender (install pending).
- [x] **BAB-43 Garment tools** (2026-11-21, 0.4.95). `check_weights` (weight QA for Unity),
  `garment_penetration` (BVH signed depth per vertex at REST, frames and current pose, `deeper_than_rest`),
  `transfer_weights_robust` (Abdrashitov et al. 2023: distance/normal-limited copy + harmonic
  inpainting by CG in numpy, loose pieces nearest, ≤4 influences, undo). Headless
  `tests/garment_blender.py` 22/22, character scale 51k/19k vertices: transfer 0.8 s, three poses
  0.6 s, check 0.2 s. Plan and sources: [NEXT_STAGE_TOOLS](NEXT_STAGE_TOOLS_2026-11-21.md).
- [x] **BAB-44 reload_bridge** (2026-11-21, 0.4.95). Re-imports all bridge modules from the installed
  folder and restarts the server without restarting Blender; refuses while slots/jobs run.
  Native isolated `tests/reload_bridge_native.py` 10/10 (edited installed file goes live, new
  server instance). Note for native tests: create the `BLENDER_USER_RESOURCES` folder first,
  otherwise Blender silently falls back to the normal user profile.
- [x] **BAB-46 Owner co-editing without lost leases** (2026-11-21, 0.4.96). Every owner click
  (face selection in Edit Mode, annotation stroke) ended the agent's lease with `LEASE_EXPIRED`,
  even for `read_only` scripts. Causes: `read_only` scripts were declared as writes; any failed
  leased call closed the lease (the owner's Edit Mode made agent scripts fail); without
  `live_coedit` every depsgraph event was a conflict, and `coedit_rebases` was hidden at 0.
  Now: `read_only` scripts and inspections need no lease (a detected change fails the call with
  `READ_ONLY_SCRIPT_CHANGED_SCENE`); failed calls keep the lease at the observed state; owner
  events are classified (selection, view, mode, Edit Mode enter/exit, annotations rebase always;
  an owner edit of what the lease wrote is `LEASE_CONFLICT`, confirmed by a content digest).
  Portable tests 388 (383 passed, BAB-42 errors unchanged); native `lease_coedit_blender.py` 16/16.
- [x] **BAB-48 Fast scene fingerprints** (2026-11-21, 0.4.97). `execute_bpy_script` took ~33 s on
  the character scene: the before/after snapshot and the scene revision walked every vertex, UV
  and shape-key point in Python. Now one `foreach_get` per array (numpy, float64 quantized to
  1e-5, `quantized-f64-v3`), no sampling of coordinates; the weight walk runs only for objects
  with vertex groups, and its sampling is now reported in `diff.limited`. Synthetic 2.0M-vertex
  scene: snapshot 17.4 s -> 0.96 s, revision 10.8 s -> 0.95 s. `dir()` is back in the script
  sandbox builtins.
- [x] **BAB-49 render_viewport takes the owner's view** (2026-11-21, 0.4.97). With several
  windows the bridge captured the first 3D area of the first window, and in Rendered shading
  (Cycles) `render.opengl` returned a grey silhouette. Now a draw callback remembers which 3D
  area's view changed last; `render_viewport` and `viewport_state/frame/navigate` take that area
  across all windows (else the largest), accept explicit `window_index`/`area_index`, and name
  the area in the response (`meta.viewport` / `target`: window, screen, workspace, area,
  shading, `selected_by`, instance, file). Rendered areas are captured from the screen
  (`render_mode: viewport_screenshot`); a Rendered area outside camera view gives a final camera
  render for `view="camera"`. Portable `test_viewport_focus` and `test_legacy_render_cancel`.
- [x] **BAB-50 OCIO-aware image color spaces** (2026-11-28; committed 2026-12-02 in 0.4.99). Added one bridge-owned
  image color-space helper for Blender 5.3 configs without generic `interop_id='srgb'`;
  it selects sRGB Rec709 scene/display fallbacks, supports the legacy name/is_data API,
  and fails closed for incompatible spaces. Material image masks use separate non-color
  datablocks, terrain heightmaps are read as linear data, and `inspect_material` reports
  `interop_id`/`is_data`. Headless Blender 5.3 `color_management_blender.py` passes 12/12;
  portable suite runs 397 tests with 392 passed, two skipped and only the three known
  BAB-42 errors. Skill and docs are aligned.
- [x] **BAB-51 Skin-weight queries (MeshQuery, weights part)** (2026-12-02, 0.4.99). Read-only
  `inspect_vertex_weights`, `inspect_weight_asymmetry`, `inspect_bone_weight_zone` in
  `tools/skin_query.py` replace one-off background-Blender weight scripts; `check_weights` gains
  `weighted_non_deform_groups`; `inspect_deformation` gains a `vertex_group` region. UV-seam
  vertical slice is now in `tools/mesh_query.py` (see entry below). `skin_query_blender.py` 34/34 (51k vertices: asymmetry 0.5 s);
  `deformation_blender.py` moved to an admin principal under a write lease and passes;
  `garment_blender.py` 22/22. Live: stdio MCP proxy on a headless bridge with the character
  file open read-only lists 161 tools; asymmetry of an 11.5k-vertex body answers in 0.14 s.
- [x] **Mid-Poly PBR Phase 1 (`pbr_validate` T2 + `rebuild_pbr_from_source` T3)** (2026-12-02, 0.4.99+,
  [TZ_MIDPOLY_PAINTING](TZ_MIDPOLY_PAINTING.md)). Added `tools/pbr_midpoly.py`: read-only
  `pbr_validate` (`midpoly_tripo`/`relaxed`/`stylized` profiles, sRGB `[30, 230]` + baked-lighting
  normal correlation, Roughness std/entropy/`[0.20, 0.85]`, border-aware binary Metallic, Normal/FWN
  and M-01 colorspace/UV checks, bmesh face orientation) and S3-leased `rebuild_pbr_from_source`
  (idempotent `BAB_REBUILT_PBR` group preserving Base Color/UVs and clamping optional Normal Map;
  Cycles/lookdev only until baked for glTF/Unity). Headless Blender 5.3 `pbr_midpoly_blender.py`
  passes 26/26 (including Cycles CPU `EMIT` bake cross-check). Registry: 157 add-on + 6 proxy = 163 tools.
  Limitations (same audit): the profile numbers are calibrated on one known Neiri costume, not
  measured properties of materials — `metal_threshold=0.72` reads albedo brightness as metal, and
  `roughness_min_std=0.02` forces noise onto an already uniform correct material
  (`tools/pbr_midpoly.py:39`, `:49`, `:1539-1553`). See BAB-56.
- [x] **MeshQuery UV-seam vertical slice (`GEO-08`)** (2026-12-02, 0.4.99+). Added
  `tools/mesh_query.py` and `tools/mesh_query_unwrap_worker.py`: `mesh_snapshot`, `mesh_query`
  (parameterized in-memory SQLite over Object/Edit Mode mesh, part provenance), `mesh_path_candidates`,
  `mesh_loop_candidates` (honest stops: `closed`/`boundary_hit`/`pole_hit`/`non_quad_hit`/
  `constraint_hit`), `mesh_uv_trial` (exact split-vertex Euler topology `χ = V - E + F`, borders,
  genus, `disk` vs `annulus`, `bab_meshquery.seam_ratio_v1`, disposable background Blender unwrap +
  Jacobian stretch/conformal/foldover/overlap QA, `failed_candidate` gates, baseline delta), and
  S3-leased `mesh_uv_commit` (writes `UV_MeshQuery_Candidate`, preserves geometry/weights/shape keys/
  material slots/source UVs, hash-guarded). Headless Blender 5.3 `tests/mesh_query_blender.py` passes
  38/38. Registry: 163 add-on + 6 proxy = 169 tools.
  Limitations (MeshQuery audit 2026-12-06, [report](audits/2026-12-06-meshquery/README.md)):
  the slice was verified for seam/UV planning, not for part recognition. `material_name` is
  silently dropped outside `target="faces"` (BAB-53), `mesh_snapshot` hashes only
  topology/geometry/uv/transform/seam so a material rename or face-set edit keeps an old
  `part_label` valid (BAB-54), `overlap_truncated` is computed but gates nothing,
  `parts_summary[:40]` truncates without a flag and `policy_cost` omits the turn penalty above
  50k edges (BAB-55).
- [x] **Mid-Poly PBR Phase 2 (`bake_mesh_maps` T1)** (2026-12-02, 0.4.99+,
  [TZ_MIDPOLY_PAINTING](TZ_MIDPOLY_PAINTING.md)). Added `tools/bake_maps.py` and
  `tools/bake_maps_worker.py`: durable FIFO `render_jobs` child-Blender Cycles baker (`writer`/`admin`,
  S3 lease, MCP `bake-*` task support, cancellable) keeping the live scene untouched. Bakes
  `curvature` (`approximation: true`), `ao`, `ws_normal`, `position`, `thickness`
  (`approximation: true`), `ts_normal`, `pbr_base_color`, `pbr_roughness`, `pbr_metallic` to linear
  `PNG16`/`PNG8`/`EXR` with `sha256` and `pixel_stats`. Headless Blender 5.3
  `tests/bake_maps_blender.py` passes 25/25. Registry: 164 add-on + 6 proxy = 170 tools.
  Limitation (same audit): the baker is verified by hashes and pixel statistics, not by whether the
  baked set reads correctly on an asset nobody labeled — that claim belongs to BAB-57.
- [ ] **BAB-47 Migrate old native tests to S3 leases [P2].** `r1_blender.py`, `r2_blender.py` (seen
  2026-12-17: setup fails with `LEASE_REQUIRED` before any pick), `features_blender.py`,
  `operations_blender.py`, `script_policy_blender.py`, `viewport_headless.py`,
  `smoke_blender.py`, `materials_blender.py`, `material_layers_blender.py`,
  `paint_masks_blender.py` and `terrain_blender.py` call write tools without a principal
  or lease and fail the same way at 0.4.95 (`CREDENTIAL_REQUIRED`, `LEASE_REQUIRED`, or
  follow-on empty-result assertions).
- [ ] **BAB-45 Next-stage tools [P2].** Bake job, export readiness check, shape-key deltas,
  pose sets, motion checks, spring chains — order in [NEXT_STAGE_TOOLS](NEXT_STAGE_TOOLS_2026-11-21.md).
- [x] **BAB-42 Fix ImagePixelFingerprint test mocks [P2]** (2026-12-03). The generated
  image fixture declares its Blender metadata and checks the corresponding fingerprint.
- [ ] **BAB-29 Agent UX:** `outputSchema`, progressive tool discovery, actionable `remediation`,
  prompt-injection labeling, a benchmark suite, UI wait/receipts.

- [x] **BAB-52 ProPBR local jobs** (2026-12-04). Optional owner-configured worker in
  the Bridge FIFO. Inspect, Scan, Bake, Audit and Seams from the Blender panel or
  MCP, with pinned inputs, retained jobs and no source or scene writes.

## S4 — MeshQuery semantic audit (2026-12-06)

Report and reproducible evidence: [docs/audits/2026-12-06-meshquery](audits/2026-12-06-meshquery/README.md)
(head `b27bf0b`, report sha256 `90e6f95541bcf16e777ae04b60d23a69899456ad5b4bf5be0ea58dacd0f52b54`).
The tests passed 38/38 and the defects below were reproduced, so the integration is real and the
goal is not: an agent still cannot reliably name a part of an unlabeled model, bound it to an
exact surface region and edit only that. The nearest goal these items serve is the audit's route
"unlabeled model → observations → found part → exact surface region → reviewed preview → change
only that region". Thresholds that have no measured baseline are written as "fixed at closing"
instead of invented.

- [ ] **BAB-53 Filters never silently drop [P0].** `material_name` is applied only in the
  `target="faces"` branch (`tools/mesh_query.py:1333` vs `:1387-1391`), so an edge or path query
  with a material filter answers as if the filter were absent. Either support it on every target
  or reject the call with `INVALID_INPUT` naming the filter. — how to verify: a `target × filter`
  matrix in `tests/mesh_query_blender.py` where every unsupported pair returns an error with text,
  plus the audit case (`repro/semantic_regression_probe.py`, `edge_material_filter`) flipped from
  `bug_reproduced: true` to a passing assertion.
- [ ] **BAB-54 Semantic metadata is part of snapshot freshness [P0].**
  `_hash_topology_geometry` (`tools/mesh_query.py:80`, keys at `:105-119`) hashes
  topology/geometry/uv/transform/seam only, so `STALE_SNAPSHOT` (`:329-331`, commit gates
  `:2480-2491`) ignores a material rename, a faces→slot reassignment and a sculpt face-set edit;
  the stale snapshot keeps returning the old `part_label`, which is derived from the material name.
  Add a `material_hash`, compare it where topology is compared, and report `part_origin`,
  `part_confidence` and `stale_fields` in provenance. — how to verify: the three reproduced
  regressions (material_rename, material_reassignment, face_set) change the hash and refuse the
  stale snapshot in `tests/mesh_query_blender.py`.
- [ ] **BAB-55 Report limits and real costs instead of hiding them [P0].** Above
  `MAX_PATH_EDGES_FOR_TURN = 50000` (`:45`, used at `:1757`) the turn penalty is skipped, so
  `policy_cost` (`:1785-1792`) understates any route that needs a turn; `overlap_truncated`
  (`:1081`) is computed and never used; `parts_summary[:40]` (`:1210`) truncates silently. Publish
  a turn-inclusive cost with a `turn_cost_omitted` flag, and surface every limit as
  `truncated`/`limit_hit` that validation gates actually read. — how to verify: on a grid above
  50k edges the published cost equals a re-summed cost; above 40 parts the answer carries
  `parts_truncated: true`.
- [ ] **BAB-56 PBR gates derived from input statistics [P0].** `metal_threshold=0.72`
  (`tools/pbr_midpoly.py:1539`, schema default `:1660`) decides metal from albedo brightness, and
  `roughness_min_std: 0.02` (`:49`) with `noise_scale=45.0` (`:1544`) demands noise even when the
  source is uniform and correct; `bump_distance`/`bevel_radius`/`normal_strength_max`
  (`:1549-1553`) are one costume's tuning presented as rules, which contradicts
  [TZ_MIDPOLY_PAINTING](TZ_MIDPOLY_PAINTING.md) §3. Derive the decision from evidence
  (annotation, specular channel, owner confirmation), warn instead of blocking on uniform input,
  and return the numbers actually used. — how to verify: fixtures skin / skin+hardware / steel /
  aluminium in `tests/pbr_midpoly_blender.py`; the strap case no longer resolves to `metal=1`.
- [ ] **BAB-57 Region contract before new code [P0].** Adopt the audit's §5 contract as the shape
  of a semantic region: stable `region_id`, name and synonyms, parent part, side, adjacency;
  object/source mesh/snapshot with revisions and raw-vs-evaluated stated; face IDs plus boundary
  edges plus barycentric coordinates; UV/UDIM texel mask for boundaries that cross a face (one
  identifier type cannot serve both painting and seam-cutting); the observations used, visibility
  and coverage, confirmed versus assumed area; provenance per result; uncertainty where unknown is
  never 1.0; preview and the operation's allowed region and protected neighbours. — how to verify:
  accepted schema in docs plus a serialized example before any recognizer exists.
- [ ] **BAB-58 Acceptance that tests the user goal [P0].** Use the original Neiri as the
  regression asset, then independent models with anonymized object and material names, different
  topology and scale, so the test cannot read hints. Tasks: "show every fingernail, leave the skin
  unselected", "select the stocking's top edge and the adjacent cloth, separate from the thigh",
  "the underside of the left shoe, not the upper or the heel", "find the dress where the tail
  exits and show what the tail covers", "select the rubber grip and its boundary with the metal".
  Measure meaning, mask IoU with boundary error separately for large and tiny parts, write
  precision inside the allowed region, observability of hidden and uncovered area, consistency
  across cameras, freshness after mesh/UV/material/pose edits, and behavior with no backend or a
  timeout. Fixture, real backend and full agent scenario are three separate results. — how to
  verify: all three published per part class; the boundary-error threshold is fixed together with
  the reference masks, before the run, not afterwards.
- [ ] **BAB-59 Extend observations and surface binding [P1].** Exact object/face/vertex IDs,
  depth and coordinate transforms, verified channels, close-ups for occluded areas and correct
  revisions, so evidence can be projected onto the source surface instead of guessed. — how to
  verify: evaluated→source mapping is reported with its error and is never claimed exact.
- [ ] **BAB-60 Cut the schema actually delivered to the model [P1].** 161 440 characters of tool
  JSON was measured in characters, not tokens. Load schemas per domain with
  `load_tool_schemas`, keep the full set reachable, and measure the real context saving. — how to
  verify: token counts before/after in one named client, MCP version compatibility kept, every
  feature still reachable.
- [ ] **BAB-61 Skill loop and workflow by verifiable preconditions [P1].**
  `skills/blender-ai-bridge/SKILL.md:66` puts `execute_bpy_script` in the core loop and
  `mesh_query` only in the inspect row (`:102`, `:104`), which is why agents keep writing
  one-off Python (audit §11). Add a region route (snapshot → `mesh_query` → path/loop candidates →
  `mesh_uv_trial` → `overlay_draw`), keep raw script for what no typed tool covers, replace "two
  mandatory tweaks" with stop criteria, and gate stages on preconditions. — how to verify:
  `tests/skill_check.py` green and a BAB-58 run where the part task produces no self-written
  `.py`.
- [ ] **BAB-62 Documentation and bibliography hygiene [P2].** TZ T8 acceptance
  ("`grep -r \"F:\\Projects\" docs README.md` empty") is not met: `README.md:78`,
  `docs/MIGRATION_2026-11-04.md:3,4,6`, `docs/NEXT_STAGE_TOOLS_2026-11-21.md:3`, 9 lines in
  `docs/DEVELOPMENT.md` and machine paths in 14 tracked scripts. Also `b27bf0b` gitignored
  `docs/research/`, so the sources cited by TZ §8 resolve only on the owner's machine.
  — how to verify: agreed sweep scope is empty, TZ §8 links resolve from a fresh clone,
  `docs_check.py` green.
- [ ] **BAB-63 Full MeshQuery UV planning [P2, separate goal].** Multi-island planning,
  UDIM/mirrored cases and texel-density allocation beyond the seam vertical slice. Tracked here so
  it is not confused with semantic recognition. — how to verify: its own acceptance sheet.

## Vision audit registry (2026-11-20)

Weaknesses found by the code audit plus research (SpatialVLM/SpatialRGPT, Set-of-Mark, glTF
skin limits, Blender UV/weight/shape-key docs). Plain RGB is not enough for metric reasoning;
coordinates help only next to visual marks. Closed so far: native metric depth and normals
(BAB-30), deterministic `verify_geometry`, add-on gaps (BAB-32), agent overlay (BAB-31).

- [ ] **BAB-33 Set-of-Mark labels in observations [P1].** Vertex/edge/face/island ids drawn on
  rendered views with a paired JSON of positions and neighbours (adjacent verts/edges/faces).
  `overlay_draw` labels cover the live viewport only.
- [ ] **BAB-34 Sections and UV artefacts [P1].** `bmesh.ops.bisect_plane` section view on an
  evaluated copy; UV layout export (PNG/SVG); stretch heatmap; per-island texel-density labels.
  Partial (2026-12-03): `inspect_uv_artifacts` returns a PNG layout and relative area stretch
  PNG for a named authored UV layer. Sections, SVG, per-island texel-density labels and
  evaluated-topology artifacts remain open.
- [ ] **BAB-35 Weight QA [P1].** Weight heatmap renders, posed before/after views; defect
  signatures: hard 0→1 steps at joints, leak hot spots, unweighted vertices, L/R asymmetry
  (raw sum/≤4-joint validation already exists in `verify_geometry`). Partial (BAB-51): numeric
  per-vertex L/R asymmetry, bone zones with far-from-joint outliers and posed region
  displacement. Partial (2026-12-02): hard weight steps and detached weight islands
  (`inspect_bone_weight_zone`, `check_weights` `steps`/`islands`) and rest-vs-pose edge/face
  stretch with dominant bones (`inspect_deformation` `stretch`; mask modifiers switched off while
  measuring, which also makes `vertex_group` regions work on masked bodies).
  `skin_query_blender.py` 57/57 (51k vertices: steps+islands 0.5 s, stretch 0.3 s). Live on an
  11.5k-vertex character copy: 0.8 s for all groups, 0.15-0.28 s per bone, 0.19-0.39 s per
  pose. Heatmap renders (2026-12-02): `render_diagnostic_pass` `weight` (one vertex group on
  the weight-paint ramp) and `stretch` (signed edge change rest -> current pose, blue/white/red)
  render the framed meshes alone; before/after views = the same call on two copies in the same
  pose (live: hip_flex groin close-ups of a character before and after a rig rework).
  Remaining: a side-by-side composite in one call.
- [ ] **BAB-36 Corrective shape-key inspection [P2].** Per-key delta (`key.co - basis.co`):
  affected set, max/mean displacement, delta bbox and heatmap; isolate-render of one key at its
  trigger pose (vertex-group mask respected). Partial (2026-12-02): `inspect_deformation`
  `shape_keys` reports every key against its relative key (moved vertices, max/mean world delta
  with the vertex-group mask, bounds and top vertices for active or named keys), its value in the
  measured pose, `applied_max`, and the driver state (active/muted/invalid/python); tested in
  `skin_query_blender.py`. Live on a 126-key character copy: 0.5-0.6 s per pose. Heatmap and
  isolate render (2026-12-02): `render_diagnostic_pass` `shape_key` pins one key alone (shape-key
  lock, vertex-group mask respected) in the current pose and colours its delta.
- [ ] **BAB-37 Stronger `measure_geometry` [P1].** Sections, nearest-point, tolerance and
  uncertainty instead of distance/intersection on the first object of a scope.

## Command line (0.4.104)

- [x] **BAB-66 `bab`: the bridge without MCP** (2026-12-17, 0.4.104). Terminal agents (Codex,
  DeepSeek), scripts and batches reach the running bridge with no MCP client and without loading
  every tool description. `bridge_client.py` now holds discovery, the loopback transport and one
  client session (instance selection, scene pin, private lease context, the `bridge_*` tools);
  `mcp_server.py` keeps only MCP framing on top of it and `bab_cli.py` is the second front end.
  Commands: `instances`, `select`/`release`, `session`, `tools`, `find`, `help [--brief]`,
  `call` (inline JSON, `--args-file`, `--operation-key`, `--images`, `--raw`), `batch`, `pin`/
  `unpin`, `status`, `lease acquire|renew|release|status`. JSON on stdout; exit codes 0/1/2/3/4
  (ok, tool error, usage, bridge, lease needed). Every run is a new process, so the lease context
  and pending acquire nonces persist per client key and instance under `<discovery>/cli/` and are
  dropped when the host epoch changes; the default key is created once. `install_cli.py` writes
  `bab`, `bab.ps1` and `bab.cmd` launchers (JSON quoting checked in Git Bash, pwsh and cmd).
  Unused `load_pins`/`save_pins` (replaced by `pins-v2`) were removed; the `proxy_instances.py`
  fake now answers `bridge/client_update` like the real server (it failed on HEAD before).
  Verified: `test_bab_cli.py` 7 green (one process per command: tools/find/help, exit codes,
  images, lease and pin across processes and per key, lease dropped on a new host epoch, instance
  selection, batch); full portable allowlist 33 modules / 416 run / 414 passed / 2 skipped;
  `proxy_instances.py` OK; the HEAD-plus-this-change export 32 modules / 404 run / 402 passed /
  2 skipped. `tests/bab_cli_e2e.py` 22/22 on an isolated background Blender 5.3.1 (173 tools):
  instances, tools, find, help, read call, read-only script without a lease, unleased write
  refused with exit 4, `lease acquire`, leased write in a new process, another key refused, pin
  kept across processes, batch, release, write refused again, MCP proxy beside the CLI; ~0.25 s
  per call, 1.46 s worst. The installed `bab` also listed the owner's running bridge (read only).
  Not in scope: one key shared by two concurrent agents shares one lease and
  pin by design; the docs say to give each agent its own key. Progress for BAB-29/BAB-60 on the
  terminal path only: `find` and `help --brief` fetch one schema at a time; the MCP path still
  delivers the full tool list.

## Agent tools survey (2026-12-17)

Source: [survey](audits/2026-12-17-agent-tools-survey/SURVEY.md) of open Blender agent
tools (MifBlender, Blender Lab MCP, Blender Agent Studio, BlenderProc, Open3D, BlenDiff,
GNToolkit and others). Ideas only: no foreign code is copied (PartField is non-commercial, §3.3).
The survey's CLI items are covered by BAB-66: every `bab` call can name its instance
(`--instance`), status and error classes are exit codes, and `bab find` searches the catalogue.

- [x] **BAB-67 Proof package: pixel → surface → UV [P0]** (2026-12-17, 0.4.105).
  `tests/surface_address_proof.py` builds a fixture with analytic answers in an isolated
  background Blender (`tests/isolated_bridge.py`, shared with `bab_cli_e2e.py`), observes it
  through `bab` and checks `pick_surface` against truth computed from raw mesh data: the
  rendered pixel and the pick name the same object, location, barycentric rebuild on the
  reported triangle, corner-loop UV (affine quad, both sides of a UV seam, non-affine hexagon),
  `unavailable` source mapping under a Subdivision modifier, occlusion order and occluders of a
  selected target, refusals (background, missing UV set, out of bounds, stale), and the same on
  an immutable snapshot after the scene changed. It found two bugs, fixed here: the UV came from
  a fan over the polygon while the triangle and barycentrics came from `loop_triangles`, so
  non-affine n-gons got a wrong UV (up to 0.39 in u); and `selected_objects_only` filtered
  surfaces before the occluder search, so `occluders` was always empty (live and immutable).
  The hit now also reports `triangle_loops`. Verified: 19/19 in the report
  [BAB-67-proof-report.json](audits/2026-12-17-agent-tools-survey/BAB-67-proof-report.json)
  (Blender 5.3.1, isolated). The owner's installed build was only listed (`bab instances`), not
  probed: it predates the fix. Not covered: exact source-face mapping under modifiers (BAB-05),
  linked libraries (BAB-07).
- [x] **BAB-68 Whole-part scan for colour boundaries offset from geometry [P1]** (2026-12-17,
  0.4.106). `inspect_texture_alignment`: one call over an object or its selected faces, no
  per-asset scripts. Form lines come from the evaluated mesh alone (sharp edges and the middle of
  soft folds; facets of a round tube are not lines); along each one the surface is unrolled into
  a strip sampled through every triangle's own UV, and texture lines (a boundary of colour or of
  pattern, or a thin line such as a stitch) are traced in it by evidence summed along the path;
  a texture line then belongs to the one form line that accompanies it, and the others it passes
  are listed beside. Per finding: signed distance along the surface, runs by state, stations with
  triangle, polygon, barycentric and UV, and PNGs (overview, unrolled strip, close-up; form
  yellow, texture red); `overlay` draws the same in the viewport. No second line means no number.
  Differs from the wording above on purpose: nothing is read through cameras, so there are no
  views to pick, no occlusion and no wire frame; UV seams are reported per form line
  (`uv_seam_fraction`); blur width is not reported. Verified: 17 controls with a painted answer
  (13 of 13 lines found over the whole edge, mean error at most 0.18 mm, no finding in the 4
  controls without one) in `tests/test_texture_alignment.py`; the tool itself through `bab` on
  an isolated background Blender, 21/21 in
  [BAB-68-proof-report.json](audits/2026-12-17-agent-tools-survey/BAB-68-proof-report.json);
  one blind call on a knitted sweater found both cuffs (edge of the flat part against the rib
  boundary: together at one place, up to 5.4 mm apart elsewhere, as the owner had marked by
  hand) and jeans as the second model. Stages, what earlier attempts lost and limits:
  [BAB-68-texture-alignment.md](audits/2026-12-17-agent-tools-survey/BAB-68-texture-alignment.md).
  Not covered: normal/height maps as a texture signal, layered or UDIM base colour, small
  raised details (BAB-72).
- [ ] **BAB-69 Show what changes before applying [P1].** Proposed edit → scene snapshot diff
  (objects, materials, rig, node groups as readable JSON) plus before/after frames → check that
  the base revision is unchanged → apply. Undo is not presented as reverting external file
  effects. No permanent copies. — how to verify: a material-only edit reports no shape, rig or
  neighbour-material change; a stale base refuses.
- [ ] **BAB-70 Reference-matched comparison [P1].** Fixed overview views plus separate detail
  crops, camera matched to the reference, same rig/pose/scale/light; source, target reference and
  candidate stored apart so a good generated reference never stands in for the source asset.
  Extends BAB-12/BAB-13. — how to verify: identical inputs compare equal; a known change shows in
  the matching close-up.
- [ ] **BAB-71 Optional inputs [P2].** A viewport sketch or selection as task input, stored with
  its revision and never treated as a computed surface path; semantic part proposals only where
  they cut manual work and their licences allow it.
- [x] **BAB-72 Raised details against their paint [P1]** (owner's request, 2026-12-17; done
  2026-12-17, 0.4.107). A generated model has small parts with real volume (a button, a buckle)
  and the texture can land on them askew, or show a detail or a shadow the mesh does not have.
  `inspect_texture_alignment` now runs a second scan in the same call (`look_for`: both by
  default, `lines`, `details`). It lays the surface out as height maps seen square-on with Base
  Color sampled into the same pixels, names what differs from both sides in every direction at
  three scales (raised, sunk, painted), then measures each candidate in a chart of its own
  against the surface without its details. Per detail: class (`relief_with_paint` in place,
  shifted or of a different shape; `relief_only`; `paint_only`), sizes, the vector from the
  relief to its paint, overlap, mesh addresses, a close-up with both outlines, a numbered
  overview, rings in the viewport on request. Paint with no relief is read as
  `shade_without_cause_in_form` (same hue, soft edge, no step beside it: baked-in light or
  shadow), `shade_beside_a_step` or `patch_without_relief`. Verified: 5 controls with 14 drawn
  details in `tests/test_texture_alignment.py` (every one found with its class, shift within
  0.1 mm on flat, bent and coarse meshes; nothing on folded cloth, on a 13-sided cuff or beside
  a stitch); the tool through `bab` on an isolated background Blender, 29/29 in
  [BAB-72-proof-report.json](audits/2026-12-17-agent-tools-survey/BAB-72-proof-report.json);
  one blind default call on a generated character (43 593 triangles, 4096 px texture): details
  complete in 5.8 s, two jacket buttons reported with paint 6.0 and 4.0 mm off the relief, and
  with the whole picture moved by 2.5 mm in memory both vectors changed by 2.2 to 2.4 mm.
  Method, sources and limits:
  [BAB-72-details.md](audits/2026-12-17-agent-tools-survey/BAB-72-details.md). Not covered:
  paint weaker than about 4 CIELAB units (a button with faint paint is `relief_only`), a shadow
  painted right beside a relief pairing with it as shifted paint, folds of cloth listed as
  `relief_only`, details narrower than an eighth of `detail_size`; a reading of shade is a
  sign, not a verdict.
