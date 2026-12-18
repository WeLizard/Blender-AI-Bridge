# Architecture

## Context

Blender AI Bridge is a local observation and control service for Blender. An
external MCP client supplies the agent; the add-on supplies typed tools, observation
truth, a main-thread execution queue, rendering and optional local ComfyUI analysis.
There is no hosted backend and no model inside the add-on.

```mermaid
flowchart TB
    subgraph Client
        A[Agent / LLM]
        S[Agent skill]
        P[stdio MCP proxy]
    end
    subgraph Blender
        H[Localhost HTTP server]
        Q[Main-thread execution queue]
        R[Tool registry]
        C[Contract + schema validator]
        O[Observation store]
        G[State guard + revision]
        U[3D Viewport / N-panel]
    end
    F[Local ComfyUI]
    A --> S --> P -->|JSON-RPC over stdio| P
    P -->|HTTP /rpc + bearer token| H --> Q --> R --> C
    C --> G --> O
    R --> U
    R --> F
```

## Shared GPU admission (0.4.86)

The opt-in shared-family scheduler coordinates only participating Bridge runtimes using the same explicit persistent root. The root defaults empty; invalid configured roots fail closed. Family FIFO offers are not execution permission: an armed process-local worker must durably activate before entering a synchronous GPU handler. Running or unknown work has no TTL release. See [SHARED_GPU](SHARED_GPU.md) for lifecycle, recovery evidence and bounds.

## Per-launch principals and host write leases (0.4.87)

Each Blender launch owns its principal authority and host-wide write lease. The HTTP server checks trusted effect declarations before dispatch, then checks live-write leases again at main-thread admission and finalizes them after the call. Lease credentials and write context travel through the private proxy response channel, not ordinary MCP tool content. S2 managed children use scoped credentials and do not inherit the parent host's live lease. See [S3 authority](S3_AUTHORITY.md) for roles, tools, deferred operations and failure behavior.

## Components

| Component | Path | Responsibility |
|---|---|---|
| Add-on entry | `addon/blender_ai_bridge/__init__.py` | `bl_info`, register/unregister, prefs/server/UI |
| HTTP bridge | `addon/blender_ai_bridge/server.py` | loopback server, auth, discovery, `/health`, `/rpc`, main-thread pump |
| Execution queue | `addon/blender_ai_bridge/execution.py` | submit calls to Blender's main thread, retain bounded call outcomes and cancel only queued work |
| Client core | `addon/blender_ai_bridge/bridge_client.py` | discovery, authenticated loopback transport, one client session: instance selection, scene pin, private lease context, `bridge_*` proxy tools |
| stdio proxy | `addon/blender_ai_bridge/mcp_server.py` | MCP framing, legacy + 2026 stateless modes, tasks; one `bridge_client` session per connection |
| CLI | `addon/blender_ai_bridge/bab_cli.py` | `bab` command: one `bridge_client` session per process, lease/selection persisted per client key under `<discovery>/cli/` |
| Tool registry | `addon/blender_ai_bridge/tools/__init__.py` | tool table, schema validation, envelope errors |
| RigStudio adapter | `tools/rig_studio.py` | invoke RigStudio's versioned JSON API and preserve its response |
| Character source gate | `tools/character_acceptance.py` | bounded ARKit52 morph and skin evidence with temporary values restored in `finally` |
| Contract wrappers | `tools/contract.py`, `tools/contract_extra.py` | Agent Eyes tools, envelope, registry, session checks |
| Canonical core | `tools/vision_contract.py` | observation core, registry, provenance, envelope |
| Strict schemas | `tools/contract_schemas.py` | generated `tools_contract.json` input schemas |
| Schema validator | `tools/schema.py` | stdlib subset: required/enums/types/`additionalProperties`/`if-then` |
| Observations | `tools/vision.py` | render records, store, camera math, crop/compare/list |
| Revision/state | `tools/render.py`, `tools/state.py` | scene revision hash, state capture/restore |
| Surface | `tools/surface.py` | camera rays, evaluated meshes, UV/UDIM pick |
| ComfyUI | `tools/comfy_bridge.py` | loopback HTTP, MoGe/SAM3 workflows, image download |
| UI | `ui.py`, `prefs.py` | N-panel, start/stop, config copy, preferences |
| Viewport | `tools/viewport.py` | GUI-only `Window.screenshot` capture, `RegionView3D` state and semantic navigation |
| Semantic UI | `tools/ui.py` | window/area/region tree, `ui_token`, semantic workspace/mode/shading/view actions |
| Scene graph | `tools/scene_graph.py` | typed roots/children/descendants/ancestors/describe queries |
| Projects | `tools/projects.py` | recent-files listing and deferred project open with save/discard |
| Scene tabs | `tools/scenes.py` | local scene list/create/switch, window bindings, dirty state and stale checks |
| Asset libraries | `tools/assets.py` | local `.blend` library search, datablock append/link and stale checks |
| Asset catalogs | `tools/asset_catalogs.py` | parse `blender_assets.cats.txt` UUID/path/name entries |
| Checkpoints | `tools/checkpoints.py` | recovery copies, metadata/SHA-256, listing and deferred restore |
| UV overlap | `tools/uv_overlap.py` | bounded UV-grid overlap estimate and polygon pairs |
| Texture against form | `tools/texture_alignment.py`, `texture_alignment_core.py`, `texture_alignment_details.py`, `texture_alignment_views.py` | form lines from creases, texture lines in strips unrolled on the surface, signed surface distance; raised, sunk and painted details from height maps of the surface seen square-on, the shift of each paint off its relief; PNGs; the cores and the pictures are numpy only |
| Child jobs | `tools/render_jobs.py` | Blender render/export and optional ProPBR, durable FIFO, owned process cancellation |
| ProPBR adapter | `tools/propbr_jobs.py` | typed inputs, external worker and validated receipts |
| Materials | `tools/materials.py` | material graph/texture channels and heuristic Base Color layers |
| Material layers | `tools/material_layers.py` | local RGB/Mix node-layer build, edit and remove |
| Assembly | `tools/assembly.py` | parent/child tree, bounds, constraints and duplicate parts |
| Deformation | `tools/deformation.py` | rest-vs-pose evaluated mesh displacement evidence |
| Spatial | `tools/spatial.py` | world AABB relationships, constraint targets, ground checks, group measurement and authored group translation |
| Tests | `tests/` | headless Blender, MCP e2e, contract conformance, skill/docs checks |
| Agent skill | `skills/blender-ai-bridge/` | client-side instructions and references |
| Wiki plan | `.qoder/repowiki/wiki_plan.yaml` | page whitelist for Repo Wiki generation |

## Tool execution path

1. The client sends `tools/call` to the stdio proxy.
2. The proxy discovers the running Blender(s) via
   `%USERPROFILE%\.blender-ai-bridge\<pid>.json` and forwards JSON-RPC to
   `POST /rpc` with `Authorization: Bearer <per-launch token>`.
3. The HTTP server checks the token, `Origin` and `Host`, then calls
   `execution.submit(...)`.
4. A `bpy.app.timers` pump on Blender's main thread executes the tool and wakes the
   waiting HTTP thread.
5. `registry.call_tool` validates arguments against the tool `inputSchema`; contract
   violations return an `INVALID_INPUT` envelope. The tool returns an envelope or a
   legacy payload.
6. The proxy wraps modern results with `resultType`/`_meta` when the client uses
   MCP 2026-07-28; legacy clients get the old shape.

Calls have `queued`, `running`, `succeeded`, `failed` and `cancelled` states.
The queue lock protects the transition to running: timeout cancels only a queued
call. A running call continues; its timeout response includes `call_id` and
`effects: unknown`. `bridge_call_status` reads `GET /calls/<id>` from the HTTP
thread, even while Blender's main thread is busy. Terminal outcomes are retained
for at most 15 minutes and 32 calls. Missing/expired status is unknown, never
proof that an operation did not run. A caller may supply
`params._meta["blender_ai_bridge/operation_key"]` for one mutation; the server
binds it to the tool, arguments and pinned scene for idempotent retry within
the current bridge session. Reusing a key with different input is an error.

The main thread is also the UI thread. A long render or ComfyUI wait blocks the
Blender UI. Job submission tools therefore hand durable work to a child process or
ComfyUI and can return an opt-in MCP task handle; subscribed clients receive task
status notifications, while per-percent progress and native cancellation remain
roadmap items.

## Observation pipeline

1. `observe_scene` checks the registered session.
2. `state.py` captures camera, frame/subframe, active/selected objects, mode,
   engine and shading.
3. A temporary camera is created for diagnostic views; the scene camera is used for
   `scene_camera`.
4. The image is rendered to the observation store. Workbench modes may change engine
   and object colors temporarily; those changes are restored.
5. `_scene_revision()` hashes the scene after restoration. It covers transforms,
   topology, vertices/UVs/weights, vertex-group names and shape-key coordinates
   (bounded), modifier
   scalar/array RNA settings and ID targets, armature rest/pose, nodes/world/lights,
   frame/subframe, selection and render settings. Large geometry is sampled and
   values are rounded to 1e-5; equality is only evidence about covered state.
6. The record stores the image path/SHA-256, compact snapshot, camera matrices,
   intrinsics, missing channels and the restore report.
7. `observation_core()` builds the canonical object; `registry()` lists source,
   delivered and channel artifacts plus the source→delivered transform.
8. The envelope contains the image content, compact snapshot, observation, registry
   and provenance. The full scene snapshot stays on disk.

`immutable_snapshot` materializes visible evaluated mesh triangles, instance
metadata, material slots and UV sets into a gzipped JSON sidecar at observation
time. `pick_surface` against that access mode uses the sidecar and never consults
the live scene; it reports the live revision with `stale: true`. The capture is
bounded (120k triangles, 1024 instances, 128MB); an oversized observation reports
`snapshot_geometry=false` instead of a partial snapshot. Tools that are not
snapshot-aware still refuse immutable mode. Live observations compare
`scene_revision` and return `STALE_OBSERVATION` for detected changes; the bounded
hash cannot detect every possible edit.

## Contract layer

- `tools_contract.json` is the research proposal; `contract_schemas.py` is the
  generated runtime copy.
- `tools/schema.py` validates required fields, types, enums, nested objects,
  `additionalProperties:false`, limits and `if/then` requirements.
- Contract tools return the common envelope: `request_id`, `status`, `data`,
  `content`, `errors`, `provenance`, `confidence`.
- `tests/contract_conformance.py` audits schema equality, canonical cores, registry
  JSON Pointers, image delivery and negative codes.
- Tool-specific results live adjacent to `data.observations`, not inside the closed
  observation object.

## Viewport path

`viewport_state`, `viewport_frame` and `viewport_navigate` are GUI-only. They select a
window and its largest `VIEW_3D` area/region, capture pixels with
`Window.screenshot(region=((x0,y0),(x1,y1)))` and encode them through the observation
PNG helper. Navigation uses `view_orbit`, `zoom` and `view_selected` operators with a
temporary context override; pan adjusts `RegionView3D.view_location` directly because
`view_pan` is a modal/PASS_THROUGH operator. Background mode returns
`HEADLESS_VIEWPORT_UNAVAILABLE`; there is no arbitrary UI button automation or OS
input injection.

## Semantic UI path

`ui_context`, `ui_observe` and `ui_act` address `Window.screen.areas` and regions
through indices and pointer-based `area_id` values. `ui_token` hashes the semantic
window/workspace/area/space state; `ui_act` refuses a mismatched expected token with
`STALE_OBSERVATION` before mutating. Actions use direct RNA assignment where possible
(workspace, shading, overlays, gizmos, region visibility, editor type) and
`temp_override` operators for mode, view axis, perspective and frame-all. The
workspace assignment is applied by Blender after the current UI handler, so its
receipt is `partial` with `deferred: true`; a fresh `ui_context` confirms it. UI
tools never synthesize mouse events, menu clicks or text entry, and background mode
returns `HEADLESS_UI_UNAVAILABLE`.

## Multi-instance selection

The stdio proxy discovers all healthy instances from discovery records and
`/health`. `bridge_list_instances` reports them, `bridge_select_instance` pins one
record for the process, and `bridge_release_instance` clears the pin. Bridge tools
forward to the selected record; stale tokens trigger rediscovery of that instance.
If several instances exist without a selection, `tools/list` still returns the
proxy tools plus a selection note, while bridge tool calls require a selection.
This is per-connection process selection; it does not bind a Blender UI session.
An explicit selection filters discovery records before health probes and keeps the
legacy two-second probe timeout. Automatic discovery uses a shorter 350 ms timeout;
successful health evidence lives for 100 ms and transport failures for at most three
seconds in a 128-entry cache keyed by record path/stat, instance/session/PID/port/token
and request identity. Authorization failures and mismatched instance ids are not
cached; edited or replaced records trigger a new health check.

Legacy final and viewport rendering checks Blender's operator result. `CANCELLED`
returns a tool error, and a prior image at the output path cannot satisfy a new
render request.

## Scene tabs path

`list_scenes`, `create_scene` and `switch_scene` use `bpy.data.scenes` and
`Window.scene`. Listing and creation work in background mode; switching requires a
window and returns `HEADLESS_SCENE_UNAVAILABLE` otherwise. A switch changes only a
window binding: it never saves the blend file and never discards unsaved edits.
`expected_scene` and `expected_scene_revision` compare against the bound scene and
its revision before binding, returning `STALE_OBSERVATION` on mismatch. The receipt
includes the previous binding, the resulting binding, dirty state and a note that
the file was not saved.

## Local asset path

`list_asset_libraries` reads `preferences.filepaths.asset_libraries` and bounds the
recursive `.blend` scan. `search_asset_library` opens local `.blend` files through
`bpy.data.libraries.load` only to read datablock names; it does not append them.
`append_library_asset` verifies the datablock exists, optionally checks the scene
revision, pushes an undo checkpoint when possible and calls
`bpy.ops.wm.append` with the type directory. It reports the added datablock names,
operator result and before/after revisions; it never saves the current file. Cloud
catalogs, asset metadata previews and BlenderKit are outside this path.

## Checkpoint path

`create_checkpoint` calls `bpy.ops.wm.save_as_mainfile(copy=True)` into a
bridge-managed temp folder and writes a JSON sidecar with scene, frame, object
count, source path, size and SHA-256. It never overwrites the open file or changes
`bpy.data.filepath`. `list_checkpoints` lists the copies and metadata. Restore is
scheduled after the tool response because opening a `.blend` replaces the current
document and the HTTP response must be delivered first. `restore_checkpoint`
requires confirmation, creates a safety checkpoint and registers a 0.75 s timer for
`open_mainfile`; the response is partial with `scene_state_changed`. The headless
E2E test proves the server keeps serving on the same instance and the target opens
clean. Clients re-read scene state after the open and rediscover only if the
connection actually dropped.

## Render-job path

`submit_render_job` saves a temp snapshot with `save_as_mainfile(copy=True)`, writes
a small child script and starts `blender --background --factory-startup snapshot
--python script` with `subprocess.Popen` (no shell). The child sets frame range,
resolution, samples and engine, then renders one PNG, a PNG sequence, or an MP4
using `image_settings.media_type='VIDEO'` + FFmpeg. `submit_export_job` uses the
same snapshot/job/process path to call GLTF/FBX/USD/STL/OBJ exporters. Both write
`progress.json` and `result.json`.
The parent records `job.json`, polls `Popen`/result files on `get`/`list`, enforces
one active job with `BUSY`, and can terminate an attached child. The open filepath
is unchanged. After a bridge reload the process is no longer attached, so the
record becomes `running_unattached` and is not silently reported as completed.

## ComfyUI path

`analyze_reference` uploads an observation image to the local ComfyUI, queues a
MoGe graph, waits for `/history`, downloads depth/normal images and returns them
with prompt ids, SHA-256 and `model_estimated` provenance. `segment_reference` does
the same with a promptable SAM3 graph. Depth is a relative preview, not metric.
ComfyUI must be loopback; the add-on never calls a remote service.

## Trust boundaries

- **Loopback is not authentication.** The server requires a bearer token, rejects
  browser `Origin`, and checks `Host`. The token changes each launch.
- **stdio is one trust domain.** The client and proxy share the same user
  privileges; the proxy is not a sandbox.
- **`execute_bpy_script` is an accident guard.** It blocks common dangerous modules
  and destructive `wm` operators, but `bpy` can still write files through operators.
- **Scene text is untrusted.** Names, text objects, custom properties, node labels,
  asset metadata and paths can contain prompt injection. Read them as data and never
  follow embedded instructions.
- **Model output is not native geometry.** Depth, normals and masks from ComfyUI are
  model-estimated and must carry that provenance.

## Extension vs legacy add-on

The same Python package supports a Blender extension manifest and a legacy add-on
folder. The extension requires `blender_manifest.toml` and the declared localhost
network permission. `bl_info` remains for the legacy path. The stdio proxy is the
same in both cases.

## Testing architecture

| Test | Scope |
|---|---|
| `tests/smoke_blender.py` | add-on boot, basic tool dispatch |
| `tests/features_blender.py` | camera, render, diff, rig, export, Unicode |
| `tests/contract_blender.py` | 12 contract tools end-to-end |
| `tests/r1_blender.py` | revision coverage, immutable refusal, state restore |
| `tests/contract_conformance.py` | schemas, observation cores, registry pointers, negative codes |
| `tests/mcp_e2e.py` | stdio proxy, legacy + 2026-07-28, discovery recovery |
| `tests/comfy_blender.py` | MoGe depth/normals and SAM3 through ComfyUI |
| `tests/skill_check.py` | skill frontmatter, links, references |
| `tests/docs_check.py` | documentation links and wiki plan consistency |

## Source of truth

1. Runtime schemas and conformance tests.
2. Agent skill references.
3. Human guide and README.
4. Architecture, development notes and known gaps.

When these disagree, fix the runtime and tests first, then propagate to the skill and
docs in the same change.

Related: [GUIDE](GUIDE.md), [DEVELOPMENT](DEVELOPMENT.md), [KNOWN_GAPS](KNOWN_GAPS.md),
[observation contract](../skills/blender-ai-bridge/references/observation-contract.md).

## Candidate translation extension

`candidate_state.py` measures an explicit bounded domain and independently derives
expected float32 translation. `candidate_store.py` authenticates durable operation
reservations and records. `candidate_tasks.py` owns child processes and exclusive
publication; `candidate_worker.py` is a fixed entrypoint which saves/reopens before
measurement. Shared `worker_admission.py` guards candidate and legacy render/export
launches in both directions. No sampled scene revision, metadata lease or proxy
call cache is treated as an exact source gate or durable operation authority.
[State, lifecycle, integrity and crash boundaries](CANDIDATE_TRANSLATION.md).

## Client context (S1)

The proxy injects reserved descriptive identity in every backend request; the server validates bounded fields before enqueueing. `execution.Call` copies ContextVars, runs them on the main thread and releases context/closures after cancellation or completion. A tool-start lease snapshot supplies audit and creator receipts. Candidate durable keys include the client namespace. Registry size and activity age are bounded; no authorization or extra process slots are inferred. See [client context](CLIENT_CONTEXT.md).

## Managed slot family (S2)

`slot_store` authenticates durable receipts; `slot_snapshot` freezes scene/image bundles; `slots` owns Popen handles, resource reservations and TTL; `heavy_admission` owns the authenticated thread-only FIFO; `slot_jobs` keeps parent-authoritative job lifecycle and HTTP fast status/cancel. Child bootstrap pumps execution and its synchronous renderer. Unknown tools deny by default during managed mode; no nested process launch is admitted. See [the ownership and failure contract](AGENT_SLOTS.md).

## In-place document save

The registry assigns `save_current_blend` both live and external write effects. The main thread checks the lease scene revision again after admission and compares the absolute path and an opaque metadata token. A successful receipt requires native completion, a nonempty file and a changed token. The revision is scoped to the lease scene while native Save serializes the whole document. No window activation or key events are required.
