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

- [ ] **BAB-21 Comfy job kind on the render/export queue and unattached-child cancellation.**
- [ ] **BAB-22 Cooperative cancellation for long calls.** The tasks extension forbids
  `notifications/progress`; progress stays polled from job records.
- [ ] **BAB-23 Measurements:** p50/p95, VRAM, FPS and UI responsiveness.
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
  Headless `tests/agent_desk_blender.py`: 21/21 checks. Native 5.3 GUI check 2026-11-20: points
  and Cyrillic labels drawn over the owner's viewport (`screen.screenshot_area`), cleared after.
  Note: a plain add-on disable/enable reloads only the top module; submodules stay stale until
  they are dropped from `sys.modules` or Blender restarts.
- [ ] **BAB-29 Agent UX:** `outputSchema`, progressive tool discovery, actionable `remediation`,
  prompt-injection labeling, a benchmark suite, UI wait/receipts.
