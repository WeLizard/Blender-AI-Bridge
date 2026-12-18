# Development and release

This is the detailed developer guide. The short rules for coding agents are in
[AGENTS.md](../AGENTS.md). Architecture is in [ARCHITECTURE](ARCHITECTURE.md).

## Prerequisites

- Blender 5.2.x LTS (tested with Steam 5.2.3 on Windows; Python 3.13).
- Python 3.11+ for the stdio proxy and documentation checks.
- `jsonschema` and `referencing` for `tests/contract_conformance.py` (system Python,
  not the add-on).
- Optional local ComfyUI at `http://127.0.0.1:8188` for the ComfyUI test.

The add-on itself uses only Blender's Python and the standard library. Do not add
runtime Python packages to the add-on.

## Legacy stability regressions (0.4.85)

Run `python -m unittest tests.test_legacy_render_cancel tests.test_discovery_latency -v`
for fake-Bpy render cancellation and fake HTTP discovery coverage. The discovery
benchmark reports same-fixture old/new timings for selected and automatic lookup;
these tests do not replace factory-startup Blender runtime qualification.

On this project's Windows host, set `TEMP`, `TMP`, `TMPDIR` to `F:\Temp`;
set `BLENDER_AI_BRIDGE_DISCOVERY_DIR` and `BLENDER_AI_BRIDGE_OPERATIONS_LOG` to
explicit ignored F: test paths before headless or proxy tests. The contract
conformance harness respects the discovery override for its child process.

## Shared GPU admission (0.4.86)

Portable tests cover scheduler, worker lifecycle, prior-work reconciliation and dispatch guards. The Phase B runtime suite passed 218 tests with 2 existing skips, including deterministic cancel/grant interleaving and archive-first receipt recovery. CPU coverage alone is not sufficient for native acceptance.

The isolated two-host Blender/MCP acceptance passed on 2026-11-05 against runtime ZIP SHA-256 30a71048e425361cdd39f92bbc2dc673e8ea7f607c88af1efa48525c98da888d. It completed 24 + 8 views and one queued peer view after coordinator loss, cancelled one queued render, recorded 45 contention samples and 2,120 ledger samples with a maximum of one blocking GPU record, and made 1,014 MCP tool calls across 140 advertised tools. PNG checks covered signature, 256×256 dimensions, byte size and SHA-256 only; this is not visual acceptance. The test used a synthetic fixture without the owner profile or live Comfy, and does not establish machine-wide exclusion of foreign apps/manual UI or production-scene performance. See the [tracked Phase B plan](superpowers/plans/2026-11-04-post-s2-sequence.md).

Final 0.4.86 packaging changes documentation only. Its ZIP is qualified by exact equality of all 83 runtime entries with the native-tested ZIP and current addon source; the final ZIP receives its own extension-validation run. The earlier canonical install used the native-tested runtime-identical ZIP, so this docs-only repack does not require another install.

## Authority and release qualification (0.4.87)

Phase C adds per-launch principal credentials, trusted effect declarations and mandatory host write leases. The historical Phase C suite for 0.4.87 ran 271 tests: 269 passed and two were skipped. A separate conformance-harness suite ran 15 tests and all passed. At that release, `tests/package_install_blender.py` asserted the 0.4.87 add-on version, 139 add-on tools and the packaged authority modules; current assertions follow the current package freeze. Native evidence is recorded against a specific archive and run; portable tests alone do not establish Blender GUI interaction, normal-profile activation or external-client acceptance. Do not use the owner's loaded profile for qualification.

## Repository layout

```
addon/blender_ai_bridge/     add-on, server, proxy, tools, UI
tests/                       headless Blender, MCP, contract, ComfyUI, skill, docs
skills/blender-ai-bridge/    client-side agent skill
docs/                        this documentation system + research package
AGENTS.md                    short rules for coding agents
install.py                   legacy add-on installer
package_extension.py         ZIP builder
install_skill.py             skill installer
```

## Build and install

```bash
python -m compileall -q addon tests
python package_extension.py
blender --background --factory-startup --disable-autoexec --command extension validate dist/blender_ai_bridge-<version>.zip
python install.py --blender-version 5.2
```

The extension is installed through **Preferences > Get Extensions > Install from
Disk…**; the legacy path uses the add-ons folder. Restart/reload Blender after
server-side changes.

For package smoke, run `tests/package_install_blender.py` in a factory-startup
background Blender with `-- --zip <absolute-zip> --outdir <new-F:-directory>` and
`BLENDER_USER_EXTENSIONS` set to an empty folder on F:. It installs into that isolated
directory and checks the live tool registry. Without the variable the test refuses to run:
installing an extension makes Blender sync `<user extensions>/.local` with the enabled
extensions, and under factory startup that deletes the owner's extension dependencies.

## Local Windows development profile

Develop and verify on a local Windows build from the canonical checkout. Cloud
archives are source material until the matching local build passes acceptance.

Use the ignored `dist/dev-profile-propbr` directory for the 0.4.101
ProPBR developer profile. The previous 0.4.100 profile is in `dist/dev-profile`.
Use a fresh PowerShell 7 process. From the project root, run:

```powershell
$devProfile = (Resolve-Path 'dist/dev-profile-propbr').Path
$env:BLENDER_USER_CONFIG = Join-Path $devProfile 'config'
$env:BLENDER_USER_SCRIPTS = Join-Path $devProfile 'scripts'
$env:BLENDER_USER_DATAFILES = Join-Path $devProfile 'datafiles'
$env:BLENDER_USER_EXTENSIONS = Join-Path $devProfile 'user-extensions'
$env:BLENDER_AI_BRIDGE_SLOT_ROOT = Join-Path $devProfile 'slots'
$env:BLENDER_AI_BRIDGE_CANDIDATE_ROOT = Join-Path $devProfile 'candidates'
Remove-Item Env:BLENDER_AI_BRIDGE_DISCOVERY_DIR -ErrorAction SilentlyContinue
Remove-Item Env:BLENDER_AI_BRIDGE_SHARED_GPU_ROOT -ErrorAction SilentlyContinue
$env:BLENDER_AI_BRIDGE_OPERATIONS_LOG = Join-Path $devProfile 'operations.jsonl'
$env:TEMP = 'F:\Temp\blender-ai-bridge-propbr-dev'
New-Item -ItemType Directory -Force $env:TEMP | Out-Null
$env:TMP = $env:TEMP
$env:TMPDIR = $env:TEMP
& 'C:/Program Files (x86)/Steam/steamapps/common/Blender/blender.EXE' --disable-autoexec
```

In the new Blender window, use **3D Viewport > Sidebar > AI > Start Bridge**
and connect your MCP client to the developer instance. Its discovery and
credentials are per launch. Select the developer instance in `bridge_list_instances`.
Use disposable files in this window. Headless checks use a separate discovery
directory and never load this profile.

## Checking interactive face handoff

Run `tests/lease_coedit_blender.py` in an isolated factory-startup Blender with the same
background flags as the other acceptance tests. It exercises the real registry, lease,
selection changes, shared scenes, failed checkpoint rollback and Blender undo/redo.
Run `python tests/test_execution.py` to check the queue budget independently.
The main-thread pump checks its 8 ms budget between calls. A single slow tool can exceed it.

## Live reload

The add-on is Python code loaded into Blender. Disabling and re-enabling it from
Preferences is usually enough, but submodules may stay in `sys.modules` and serve old
code. If behavior does not change:

1. Stop the bridge.
2. Disable the add-on.
3. In Blender's Python console (not the agent sandbox), remove
   `blender_ai_bridge` and all `blender_ai_bridge.*` entries from `sys.modules`.
4. Re-enable the add-on and press **Start Bridge**.

The stdio proxy discovers the new port/token automatically and retries once after a
stale connection. Existing client sessions may still cache the old tool schema;
start a new client session after a schema change.

## Test matrix

```bash
python -m compileall -q addon tests
python tests/skill_check.py
python tests/docs_check.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/docs_search_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/smoke_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/features_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/contract_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/r1_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/display_transform_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/r2_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/mesh_inspect_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/scenes_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/assets_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/asset_catalogs_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/asset_inspect_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/terrain_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/color_management_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/animation_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/node_tree_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/checkpoints_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/uv_overlap_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/uv_metrics_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/uv_artifacts_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/render_jobs_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/materials_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/material_layers_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/paint_masks_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/paint_channels_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/paint_projects_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/procedural_materials_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/deformation_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/skin_query_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/assembly_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/spatial_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/scene_graph_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/projects_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/operations_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/script_policy_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/character_acceptance_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/glb_character_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/revision_evidence_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/rig_studio_bridge_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/execution_server_blender.py
python tests/test_execution.py
python tests/test_rig_studio_bridge.py
python tests/glb_character_test.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/rules_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/moodboard_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/agent_desk_blender.py
BLENDER_USER_SCRIPTS=<tmp> blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/addons_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/viewport_headless.py
python tests/mcp_e2e.py
# Historical/manual diagnostics only, not current release gates:
# python tests/restore_e2e.py
# python tests/project_open_e2e.py
python tests/mcp_tasks_e2e.py
python tests/mcp_task_notifications_e2e.py
python tests/proxy_instances.py
python -m unittest tests.test_bab_cli
python tests/bab_cli_e2e.py
python tests/surface_address_proof.py --report <file>
python tests/texture_alignment_proof.py --report <file>
python tests/scene_pin_e2e.py
python tests/contract_conformance.py --portable-only
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/comfy_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/comfy_queue_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/comfy_jobs_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/comfy_templates_blender.py
```

| Test | What must stay true |
|---|---|
| `docs_search_blender` | bundled docs keyword search, all-terms ranking, empty/no-match/limit/overlong query errors |
| `smoke_blender` | add-on registers, server starts, basic dispatch works |
| `features_blender` | render/diff/rig/export/Unicode and legacy tools work |
| `contract_blender` | all 12 contract tools work through the envelope |
| `r1_blender` | revision, frozen immutable pick after scene edits, immutable refusal for non-pick tools, restore, display-pixel crop/pick and known-point picks |
| `display_transform_blender` | resize/padding/90° rotation, explicit affine, display-pixel pick back to the same source pixel, wrong transform/invalid rotation errors |
| `r2_blender` | instance id, triangle/barycentric, source mapping, material, UV sets, all intersections and no-hit/UV errors |
| `mesh_inspect_blender` | authored seams, boundary/non-manifold edges, UV layers, islands, area, degeneracy and evaluated post-modifier counts/UV seams, nearest-surface source sampling and disable flag |
| `scenes_blender` | scene list/create/duplicate, headless switch refusal, unsaved rule and cleanup |
| `proxy_instances` | two fake bridges, list/select/release and forwarding to the selected instance |
| `test_bab_cli` | `bab` against a fake bridge, one process per command: tools/find/help, exit codes, image shaping, lease and pin kept across processes and per client key, lease dropped on a new host epoch, instance selection, batch |
| `surface_address_proof` | BAB-67 through `bab` on an isolated background Blender: image pixel and pick name the same object; location, barycentric rebuild and corner-loop UV against analytic answers (affine quad, both sides of a UV seam, non-affine hexagon); `unavailable` source mapping under a modifier; occlusion order and selected-target occluders; background, missing UV set, out of bounds, stale refusals; the same rules on an immutable snapshot after the scene changed |
| `test_stage_own_hunks` | `scripts/stage_own_hunks.py`: `HEAD` plus one agent's hunks keeps an insertion at its place in `HEAD` when another agent's uncommitted lines sit above it |
| `test_texture_alignment` | texture-alignment core on 17 numpy surfaces with a painted answer: every boundary found along the whole form line within tolerance, nothing reported on plain texture, round tube or flat sheet; soft fold identical under three triangulations; mesh address rebuilds the point; region, chosen lines, time limit, pictures. Detail scan on 5 surfaces with 14 drawn details: each found with its class, the shift of the paint off its relief within 0.3 mm on flat, bent and coarse meshes, shade told from paint, nothing on folded cloth, on corners of a coarse mesh or beside a stitch; addresses, region, time limit, pictures |
| `texture_alignment_proof` | BAB-68 and BAB-72 through `bab` on an isolated background Blender: one call per fixture, offsets and UV of every station against the painted boundary, relations, thin line, material slots, decoded PNGs with both lines; a panel with eight drawn details (classes, shift vectors, UV of every point, pictures with both outlines, both scans by default, `look_for`, time limit); refusals, face-selection scope, chosen lines, overlay under a lease, unchanged scene |
| `bab_cli_e2e` | `bab` against an isolated background Blender: instances, help, read call, unleased write refused, leased write in a new process, pin, batch, release, MCP proxy beside it |
| `scene_pin_e2e` | proxy scene pin, pinned `scene_overview`/script context, persisted pin after a proxy restart, base-scene restore after release, missing-scene error and proxy tool registration |
| `assets_blender` | local library list/search, object/material append, stale and missing-asset errors |
| `asset_catalogs_blender` | catalog parsing, ALL entry, parse error, missing library, confirmed catalog assignment/persistence/idempotence/clear, stale SHA, unknown catalog, outside-library refusal and unchanged parent |
| `asset_inspect_blender` | child-process asset metadata (description/author/tags/preview availability), stored-preview PNG export (dimensions/SHA-256/mean RGBA), no-preview asset, object/material stats, missing asset/type/path and parent scene unchanged |
| `terrain_blender` | local heightmap list/dimensions, displaced-grid import counts/bounds/active object/material, missing path and invalid subdivisions |
| `color_management_blender` | OCIO-aware sRGB fallback, data masks, material inspection fields and linear heightmap sampling |
| `animation_blender` | action/slot/fcurve/keyframe summary, optional fcurve details, NLA, drivers, shape keys, armature pose paths and missing object/action errors |
| `node_tree_blender` | material/world shader and geometry-group node/link summaries, socket defaults/links, bounds/truncation and missing/unknown owner errors |
| `checkpoints_blender` | recovery copy, metadata/SHA-256, readability, listing and deferred restore preflight/scheduling |
| `uv_overlap_blender` | overlapping vs clean UV layers, missing UV error, cell budget and no mutation |
| `uv_metrics_blender` | exact triangle-clipping overlap area/pairs, UV/world area, texel density, separate layer and missing object/UV errors |
| `uv_artifacts_blender` | authored UV selection, numeric relative area stretch, decoded PNG pixels, MCP reader call and scene-state invariance |
| `propbr_jobs_blender` | ownership, timeout without status polling, cancellation, strict receipts and teardown |
| `render_jobs_blender` | child PNG sequence/MP4/GLB export, progress, records/listing, BUSY guard, FIFO queue append/cancel/autostart and unknown job |
| `materials_blender` | material graph/textures, paint channels, heuristic stack, missing material/object |
| `material_layers_blender` | node-layer create/assign, set color/factor/enabled/blend, remove/reconnect and errors |
| `paint_masks_blender` | noise/checker/image masks, factor multiply/link, roughness/metallic/emission-strength/alpha channel overrides and normal bumps, masked updates and mask/channel cleanup on remove |
| `paint_channels_blender` | arbitrary available float/color/vector Principled channels by alias/socket name, RGBA normalization, XYZ vectors, per-socket range clamping, unsupported-socket rejection, missing-override refusal and chain rebuild after removal |
| `paint_projects_blender` | save/list/load/update/remove local layer presets, base values/masks/channels/normals roundtrip, path-name rejection and unchanged parent scene |
| `procedural_materials_blender` | six texture presets, node wiring, material-only/slot assign/replace, missing object/preset/slot errors |
| `deformation_blender` | rest-vs-pose displacement, region filter, zero-at-rest, frame/pose restore and missing rig (admin principal under a write lease) |
| `skin_query_blender` | vertex weights with mirror pairs, per-vertex L/R asymmetry, bone weight zone, hard weight steps and detached islands, non-deform weights, Edit Mode selection, pose stretch against a brute-force count, mask modifiers switched off and restored, shape-key deltas with mask, relative chain, mute and driver state, weight/stretch/shape-key heatmap renders (colours, numbers equal to `inspect_deformation`, driven `hide_render` kept hidden, pinned key keeps its mask, state restored), no scene change, 51k-vertex timing (reader principal; stretch called directly) |
| `assembly_blender` | hierarchy, bounds, constraints, duplicates, depth limits and missing root |
| `spatial_blender` | AABB overlap/separate, parent-child, constraint target, ground, missing object, group measurement and group offset/rotation/scale with shear rollback |
| `scene_graph_blender` | typed roots/children/descendants/ancestors/describe, limits and missing object |
| `projects_blender` | recent-file dedupe, existence/current/dirty, limit, deferred open and dirty refusal |
| `operations_blender` | mutating-call logging including scripts marked read-only/no-undo, script redaction, error records, filters/get/summary/limit, lease tagging/filter/summary, confirm-gated prune/clear and missing id |
| `rules_blender` | persistent add/list/sort/filter/update/disable/remove, capabilities exposure and missing-id/invalid input |
| `moodboard_blender` | image copy/list/tag/inspect palette/crop bounds/contact-sheet dimensions, video validation, opt-in one/multi-frame poster decode/clamping/undecodable refusal, frame contact sheet and missing-image errors |
| `comfy_jobs_blender` | fake-server submit/node-errors, completed/failed/running/queued/unknown polling, pending cancel, running refusal and unavailable server |
| `comfy_templates_blender` | built-in txt2img/img2img graph structure, img2img upload, prompt submission and parameter validation errors |
| `viewport_headless` | GUI-only viewport and UI tools fail with `HEADLESS_VIEWPORT_UNAVAILABLE` / `HEADLESS_UI_UNAVAILABLE`; unknown UI receipt returns `RECEIPT_NOT_FOUND` |
| `ui_live` | live `ui_context`/`ui_observe`/`ui_act`, stale-token refusal and full UI state restore |
| `mcp_e2e` | stdio proxy, legacy + 2026-07-28, stale-port recovery, Unicode |
| `restore_e2e` | Historical/manual diagnostic of deferred checkpoint open; S3 rejects that deferred route, so this is not a current release gate |
| `project_open_e2e` | Historical/manual diagnostic of deferred project open; S3 rejects that deferred route, so this is not a current release gate |
| `mcp_tasks_e2e` | tasks discovery, render task creation/poll/completed result/output file, cancel-finished and missing task id |
| `mcp_task_notifications_e2e` | subscriptions/listen ack, initial/terminal notifications, subscription meta, completed result/output, missing-capability and unknown-task ack |
| `contract_conformance` | schemas match, cores validate, registry pointers resolve, image delivery and negative codes pass |
| `comfy_blender` | MoGe depth/normals and SAM3 work through the local server |
| `skill_check` | skill frontmatter, size, local links and references |
| `docs_check` | documentation links and wiki plan consistency |

The test scenes are headless and disposable. Never run test scenes in the user's
live `.blend`; if a live check is unavoidable, use read-only tools and restore state.
Headless tests that call mutating tools append to the operation history; set
`BLENDER_AI_BRIDGE_OPERATIONS_LOG` to a temporary file for the test run so test
records never mix with the live bridge history.

## Character motion evidence (offline)

`scripts/motion_character_acceptance_blender.py` renders an explicit pose/morph
timeline from a source `.blend` in a disposable background Blender process. It
requires `--factory-startup --disable-autoexec`, a JSON config, and a fresh output
directory on F:. Its manifest hashes the source, config, script and every frame and
records whether scene state was restored. It never saves the source. The sequence
shows authored controls and expressions; it does not prove physics, corrective
deformation, collision freedom or GLB runtime equivalence. Existing drivers and
actions are suspended during the probe.

`scripts/bake_shape_key_stack_blender.py` supports only the audited `WIP_head`
modifier stack. It creates a dense export copy with all relative morphs and checks
topology, vertex provenance, UVs, materials and weights for every key. Run without
`--output-blend` first for a dry-run; use a fresh output path under F: for a copy.
The copy still needs posed comparison and a fresh GLB export/import before runtime
use. The bake does not transfer shape-key actions/drivers.

The Neiri evidence and results are recorded in
`F:/Projects/BlenderWork/docs/motion-acceptance/neiri-2026-10-23/REPORT.md`.

## Contract change workflow

When a tool's input or output changes:

1. Update the proposal/spec or document the intentional extension.
2. Update `tools/contract_schemas.py` (or the generator source) and the tool schema.
3. Update `tools/schema.py` only if the schema uses a new construct.
4. Update the tool function and response envelope.
5. Update `tests/contract_conformance.py` and the relevant tool test.
6. Update the agent skill reference and this documentation.
7. Run the full suite and conformance.
8. Bump the version and rebuild/reinstall.

Rules:

- Contract tools return the envelope, not duplicate top-level fields.
- Invalid/extra/malformed arguments return `INVALID_INPUT` with `violations`.
- Every returned artifact/transform id must resolve inside the same response.
- Stale exact queries return `STALE_OBSERVATION`.
- Missing or oversized frozen geometry returns
  `SNAPSHOT_GEOMETRY_UNAVAILABLE`, never a fake or partial snapshot.
- `analyze_reference` does not accept a prompt; promptable SAM3 is
  `segment_reference`.
- Do not add workarounds that reset poses, shape keys, transforms or selection to
  hide a failure.

## Skill maintenance

The skill is the agent-facing canonical layer. Keep it short and operational.

```bash
python install_skill.py --target qoder
python tests/skill_check.py
```

Update `SKILL.md` when the first-session checklist, core loop, safety or tool map
changes. Update `references/tools.md`, `errors.md`, `workflows.md` or
`observation-contract.md` when exact shapes or behavior change. The skill is
client-side and is not part of the extension ZIP. Re-running the installer backs up
the previous copy under the sibling `skill-backups/` directory, outside the scanned
skills folder.

## Documentation maintenance

- `README.md` — quick start, install, MCP config, quick tool table.
- `docs/GUIDE.md` — human/agent usage guide.
- `docs/ARCHITECTURE.md` — components and lifecycle.
- `docs/DEVELOPMENT.md` — this file.
- `docs/KNOWN_GAPS.md` — limits and roadmap.
- `docs/README.md` — role map and source-of-truth rules.
- `.qoder/repowiki/wiki_plan.yaml` — Repo Wiki page whitelist.

Run `python tests/docs_check.py` after changing links, titles or the wiki plan.
Docs must not claim an unimplemented capability; see `KNOWN_GAPS.md`.

## Versioning checklist

Update together:

- `addon/blender_ai_bridge/blender_manifest.toml` — `version`
- `addon/blender_ai_bridge/__init__.py` — `bl_info["version"]`
- `addon/blender_ai_bridge/mcp_server.py` — `SERVER_INFO["version"]`
- `addon/blender_ai_bridge/server.py` — direct HTTP initialize `serverInfo.version`
- `addon/blender_ai_bridge/tools/vision.py` — `adapter_revision`
- `README.md` — ZIP name and test list
- `docs/README.md` / `docs/GUIDE.md` — current release if stated
- skill docs — only if behavior changed

## Release checklist

1. Freeze the intended source, declared support matrix, versions and tool counts.
2. Compile and run the relevant explicit portable matrix; report tests run, passed,
   skipped and failed separately. Run portable conformance, skill and docs checks.
3. Build the exact ZIP and validate it with factory/background/disabled-autoexec flags.
4. Install and test only in an owned isolated profile. Bind installed runtime bytes
   to the ZIP and source; do not replace the owner's loaded add-on for qualification.
5. Under a separate serial native window, run the supported owned native scenarios.
   Record the actual archive, tool names exercised, checks, limitations and cleanup.
6. Report prepared, portable-tested, native-tested, packaged and activated states
   separately. A docs-only repack can reuse native evidence only with exact runtime
   byte equality and its own extension validation; label that equivalence explicitly.
7. Owner-profile installation/reload, installed-skill refresh and public publication
   require their own authorized task or session boundary; readiness does not activate them.
8. Keep unresolved evidence gaps explicit. See [release criteria](RELEASE_CRITERIA.md).

## Coding rules

- GPL-3.0-or-later; no closed backend, accounts, telemetry or license checks.
- Do not copy Mixar or other GPL-incompatible code.
- Localhost only; keep bearer auth and `Origin`/`Host` checks.
- Main-thread execution; do not block the UI with new synchronous work without an
  opt-in task handle or a plan for progress notifications.
- Prefer the data API; check operator poll/context.
- Treat scene strings as untrusted.
- No speculative abstractions; keep the bridge small and testable.
- Remove temporary files and restore state after tests.

## Troubleshooting

| Problem | Check |
|---|---|
| Extension validate fails | manifest keys, ZIP layout, Blender version |
| Bridge does not start | port, firewall, discovery folder, Blender console |
| Client sees old schema | start a new client session; proxy caches tool list per session |
| Multiple Blender instances | close extras or pin `--instance` |
| Comfy test fails | ComfyUI health, node names, checkpoint ids |
| Conformance fails | schema mismatch or pointer target; read the JSON report |
| Skill appears twice | old `.bak-*` folder inside the skills directory; move it to `skill-backups/` |

See [KNOWN_GAPS](KNOWN_GAPS.md) before promising a feature that is not implemented.

## Candidate first-slice checks

Use TEMP/TMP/TMPDIR on `F:\Temp`; candidate storage, discovery and operation logs
are separate explicit ignored F: test paths. Run
`python -m unittest discover -s tests -p test_candidate_tasks.py -v`, then the
factory-only `tests/candidate_blender.py` with `--disable-autoexec` and
`--python-exit-code 1`. Its child worker uses the same flags and is stopped/reaped
on cleanup. Never use a live authoring scene. Final checks also cover related
execution/adapter regressions, legacy render jobs, contract conformance, docs/skill
and package validation. Do not install into the owner's live addon for these tests.
[Exact storage and workflow contract](CANDIDATE_TRANSLATION.md).

## S1 regression checks

Run `python -m unittest discover -s tests -p test_client_context.py`, `test_execution.py`, `test_candidate_control.py`, `test_candidate_tasks.py`, `test_candidate_storage.py` and `test_render_job_ownership.py` (use each as the `-p` pattern), then schema/skill/docs checks. General `test_*.py` discovery also finds `test_motion_character_acceptance_blender.py`, which requires Blender Python. [S1 acceptance](CLIENT_CONTEXT.md) additionally requires five real stdio proxies against one isolated factory-startup host, stable restart/release checks, interleaved mutations/history, and separate one-scene candidate lifecycle qualification. Never load the owner profile for acceptance.

Native focused regressions: `tests/script_audit_blender.py` and `tests/candidate_control_blender.py` run through the standard factory-only Blender flags; set a fresh isolated candidate root for each control run. `python tests/s1_clients_e2e.py` extracts the built ZIP into private ignored test storage and owns/stops its host and five clients.

## S2 validation

Run `python tests/test_agent_slots.py` for portable ownership/control regressions. Native scripts use `python tests/run_agent_slots_native.py tests/agent_slots_blender.py` and the same runner for `slot_lifecycle_blender.py`, `test_slot_operations_blender.py`, and `test_slot_render_blender.py`. GPU families must run one at a time. The runner asserts factory/background/disable-autoexec/Python-exit flags and isolates all profiles/discovery/storage. See [S2 validation and limits](AGENT_SLOTS.md).

## Current candidate and separate qualification commands

The 0.4.108 development candidate declares 170 add-on tools plus six proxy tools (176 total). [Retained recovery](RECOVERY.md) is implemented; source implementation, CPU checks, package validation/install, native acceptance and normal-profile activation remain separate evidence states. Qualification is recorded per exact source/archive/run; implementation alone is not qualification. Bind results to the exact source/archive/run. Historical Phase B/C totals describe their own freezes, not a current runner total.

For the in-place save check, run `blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/project_save_blender.py` with isolated roots. The test saves a temporary document through the guarded registry and reopens it.

The public portable runner uses an explicit 35-module allowlist: the 29 core modules plus six extras (`test_conformance_phases`, `test_portable_runner`, `test_recovery_callbacks`, `test_recovery`, `test_s3_preflight`, and `test_revision_receipt`). It performs no test discovery or native startup. Use an existing caller-owned temporary directory and an existing report parent; the report filename must be fresh:

```bash
python tests/run_portable.py --report-file <fresh-report.json> --temp-root F:\Temp
python tests/run_portable.py --report-file <fresh-subset-report.json> --temp-root F:\Temp --module test_recovery
```

`--module` can be repeated only for allowlisted names. The runner also executes portable contract checks. Read the result and exit code: `unit_tests.run`, `passed`, `skipped`, failure/error cases and events, `expected_failures` and `unexpected_successes` are separate fields. `passed` counts actual successful tests only; expected failures are separate, and multiple subtest failure events can belong to one case. A module count or CPU selfcheck is not a full-suite pass. The complete E allowlist result must come from its own run report, not a reconstructed sum of earlier suites.

For schema declarations and pointer helpers alone, without Blender or network:

```bash
python tests/contract_conformance.py --portable-only
```

That does not exercise live image delivery or negative-code behavior. Historical 0.4.87 owned conformance exercised seven contract tool names live and passed 16 checks; five of the 12 tools were not exercised live.

The public native runner requires an explicit coordinator-issued serial window, an existing absolute private temporary parent, a fresh absolute output root with an existing parent, an absolute Blender executable, and the exact frozen archive/version/hash:

```bash
python tests/run_native.py --zip <absolute-exact-zip> --expected-version 0.4.108 --expected-zip-sha256 <sha256> --blender <absolute-blender.exe> --temp-root F:\Temp --output-root <fresh-absolute-output-root> --allow-native-window
```

It runs S3, recovery and conformance in that order. Before each stage process it rechecks the frozen ZIP hash/version. A later stage starts only after exit zero and the previous stage's exact-run durable report, package identity, full expected scenario set and owned cleanup barriers pass. Missing, failed, incomplete or unknown evidence never advances the pipeline. On interruption it waits for the retained stage process for a bounded grace period (`--cleanup-grace-seconds`, default 180, allowed 1–600); if cleanup remains unknown it reports pending/unknown and does not terminate the stage or adopt/kill nested PIDs. Do not start another native/GPU window while that outcome remains pending.

Each stage owns minimized GUI factory fixtures, private profiles and retained process handles. S3 includes factory headless children; recovery's native positive scope is `gpu_task`/`gpu_owner` with actual CPU process lifetimes, not all seven recovery kinds live or a GPU performance test. Conformance separately requires all 12 schemas, exactly seven named live contract tools and 16 checks, a complete successful durable report and client exit zero. The runner is an evidence collector, not permission to activate the owner's profile or a claim of machine-wide GPU exclusion, live owner Comfy use, UI grant/revoke button interaction, or visual-quality acceptance.

Individual stage commands are available for separately coordinated diagnostics. S3 now also requires the explicit temporary parent:

```bash
python tests/s3_mcp_e2e.py --zip <absolute-exact-zip> --expected-version 0.4.108 --expected-zip-sha256 <sha256> --blender <absolute-blender.exe> --temp-root F:\Temp --output-root <fresh-absolute-stage-output> --allow-native-gpu-window
```

Live `tests/contract_conformance.py` separately requires `--addon-root <extracted-package-parent> --credential-file <owned-admin-file> --fixture-pass-file <owned-marker> --report-file <fresh-owned-report>`. These files come from an explicitly owned fixture; passing no arguments does not discover or start a host. Require exit zero and a complete successful durable report. Normal-profile activation remains separate.
