# Blender AI Bridge

<div align="center">

<img src="docs/assets/hero.png" alt="Blender AI Bridge — an AI agent working inside a live Blender scene" width="100%">

### Give your AI agent real hands inside Blender

[![License](https://img.shields.io/badge/license-GPL--3.0--or--later-2ea44f.svg)](https://www.gnu.org/licenses/gpl-3.0.html)
[![Blender](https://img.shields.io/badge/Blender-4.2%2B%20·%205.2%20LTS-orange.svg)](https://www.blender.org/)
[![Protocol](https://img.shields.io/badge/protocol-MCP-6f42c1.svg)](https://modelcontextprotocol.io)
[![Network](https://img.shields.io/badge/network-127.0.0.1%20only-blue.svg)](#security)
[![Telemetry](https://img.shields.io/badge/telemetry-none-blue.svg)](#security)
[![Python](https://img.shields.io/badge/dependencies-stdlib%20only-yellow.svg)](#requirements)

</div>

A free, open Blender add-on that opens a **local MCP bridge** to any AI agent —
Qoder, Claude Code, Codex, Cursor or your own client. The agent gets a typed view of the
scene, can run `bpy`, render previews, measure geometry and export files, while Blender
stays yours: **no hosted backend, no account, no telemetry, no Python packages.**

The add-on runs a localhost HTTP server inside Blender. A stdlib-only stdio proxy
translates MCP requests into that server, so every action is authenticated by a
per-launch bearer token and bound to `127.0.0.1`.

| | |
|---|---|
| **See the scene** | typed scene graph, world-space bounds, material graphs, UV overlap, rest-vs-pose deformation evidence |
| **Act in it** | guarded `bpy` scripts, material and layer authoring, terrain, color management, local asset catalogs |
| **Look through it** | viewport capture with overlays drawn at scene depth, reference analysis through your own local ComfyUI |
| **Ship from it** | renders with durable job records, exports and deterministic packaging |

```mermaid
flowchart LR
    A["AI agent<br/>Qoder · Claude Code · Codex · Cursor"] -->|MCP · stdio| B["stdio proxy<br/>standard library only"]
    B -->|HTTP · 127.0.0.1 · bearer token| C["Blender add-on<br/>localhost server"]
    C --> D["scene · bpy · render · export"]
    C -.->|optional| E["local ComfyUI<br/>127.0.0.1:8188"]
```

### Quick start

```bash
git clone https://github.com/WeLizard/Blender-AI-Bridge.git
cd Blender-AI-Bridge
python package_extension.py
```

1. **Blender → Edit → Preferences → Get Extensions → Install from Disk…** and pick
   `dist/blender_ai_bridge-0.4.101.zip`.
2. Enable the add-on and start the bridge from its panel; copy the printed token.
3. Point your MCP client at the stdio proxy with that token — the agent is in.

Full walkthrough: [GUIDE](docs/GUIDE.md). Tool-by-tool reference: [Tools](#tools).

> **Blender AI Bridge is not a sandbox.** `execute_bpy_script` is an accident guard
> against clumsy edits, not a security boundary against hostile code. Run only agents
> you trust, and keep the loopback server on `127.0.0.1` with its token.
> See [Security](#security).

## Canonical repository and two independent runtimes

Canonical project: [WeLizard/Blender-AI-Bridge](https://github.com/WeLizard/Blender-AI-Bridge).
This repository preserves two independent implementations. Choose one explicitly:

| Implementation | Source and entry point | Build | Qualification |
|---|---|---|---|
| Legacy Blender AI Bridge 0.4.101 (development candidate) | `addon/blender_ai_bridge/`; HTTP server and stdio proxy described below | `python package_extension.py` from this root | 167 add-on + 6 proxy tools; 31-module explicit portable runner; retained recovery is implemented; qualification is recorded per exact source/archive/run; implementation alone is not qualification |
| Observer 0.2 | `observer/host_extension/` and `observer/baib/`; run `python -m baib --help` from `observer/` | `python scripts/build_host.py --out <new-file.zip>` from `observer/` | Read-only host and gateway; portable tests do not prove native Blender/GPU or external MCP-client acceptance |

The legacy addon build includes only its explicit addon source and root documentation;
it does not import/package Observer, experiments or research. Observer's host builder is
separate. Neither implementation automatically starts, replaces or installs the other.
[Migration and provenance](docs/MIGRATION_2026-11-04.md) explains source locations,
historical snapshots, test commands and limitations. `observer/README_RU.md` is the
preserved upstream README; its old `Rig-Studio/bridge/` paths are historical. Use
`F:\Projects\BlenderWork\blender-ai-bridge\observer` for this checkout.

A small, free (GPL-3.0-or-later) Blender addon that exposes the scene to external
AI agents over MCP. No hosted backend, no account, no Mixar dependency.

The addon runs a localhost HTTP server inside Blender. A stdlib-only stdio proxy
translates MCP requests to that server, so the model can inspect the scene, run
bpy scripts, render previews, measure geometry and export files.

## Documentation

The full documentation system starts at [docs/README.md](docs/README.md). It maps each
role to its canonical source:

- [GUIDE](docs/GUIDE.md) — install, first session, workflows, safety and troubleshooting.
- [ARCHITECTURE](docs/ARCHITECTURE.md) — components, request/observation lifecycle and trust.
- [DEVELOPMENT](docs/DEVELOPMENT.md) — build, tests, live reload and release.
- [KNOWN_GAPS](docs/KNOWN_GAPS.md) — the truthful status board and roadmap.
- [Release criteria](docs/RELEASE_CRITERIA.md) — proposed engineering gates and qualification boundaries.
- [Shared GPU admission](docs/SHARED_GPU.md) — opt-in family coordination and its limits.
- [S3 authority and write leases](docs/S3_AUTHORITY.md) — principals, credentials, admission and lease lifecycle.
- [Agent skill](skills/blender-ai-bridge/SKILL.md) — the client-side instructions an agent loads.
- [Repo Wiki plan](.qoder/repowiki/wiki_plan.yaml) — page whitelist for Knowledge Center.

## Requirements

- Blender 4.2+ (tested on 5.2.2 LTS, Python 3.13).
- Any MCP client: Qoder, Claude Code, Codex, Cursor, etc.
- No Python packages. The proxy uses only the standard library.
- Optional: local ComfyUI at `http://127.0.0.1:8188` for `analyze_reference`
  (MoGe v2 checkpoint + normal render nodes, and the SAM3 custom nodes/checkpoint).
  Override the endpoint with `BLENDER_BRIDGE_COMFY_URL`; only loopback HTTP is accepted.

## Install

### As a Blender extension (recommended)

```bash
python package_extension.py
```

Then in Blender: **Edit > Preferences > Get Extensions > Install from Disk…** and pick
`dist/blender_ai_bridge-0.4.101.zip`. The manifest declares localhost network access and
file writes to the bridge temp folder and export destinations.

### Legacy addon folder

```bash
python install.py --blender-version 5.2
```

Or copy `addon/blender_ai_bridge` into:

```
%APPDATA%\Blender Foundation\Blender\5.2\scripts\addons\
```

Then enable **Blender AI Bridge** in Preferences > Add-ons, open the 3D Viewport
sidebar (`N`) > **AI** > **Start Bridge**.

## Connect an MCP client

Press **Copy MCP Config** in the sidebar and paste the JSON into the client's MCP
configuration. The server is registered as `blender_bridge`.

```json
{
  "mcpServers": {
    "blender_bridge": {
      "command": "C:\\Program Files\\...\\Blender\\5.2\\python\\bin\\python.exe",
      "args": ["C:\\...\\scripts\\addons\\blender_ai_bridge\\mcp_server.py"]
    }
  }
}
```

Start Blender and the bridge before the client calls tools. The proxy discovers
running instances through `%USERPROFILE%\.blender-ai-bridge\<pid>.json`; if more
than one is open, call `bridge_list_instances` then `bridge_select_instance`, or
pass `--instance <id>`.

The proxy accepts both the legacy MCP handshake (`2025-03-26`) and the stateless
`2026-07-28` flow (`server/discover`, per-request `_meta`, `resultType`, cache
hints). Long job submissions can opt into the MCP tasks extension; other tool calls remain synchronous.

## Command line: `bab`

`bab` reaches the same running bridge from a terminal, without an MCP client. Use it
from Codex, DeepSeek, shell scripts or any agent that can run commands, and to keep
~20 MCP tool descriptions out of an agent's context. The MCP proxy keeps working in
parallel; both share one client core (`bridge_client.py`).

Install the command once (writes `bab`, `bab.ps1` and `bab.cmd` launchers into this
Python's `Scripts` folder, which is usually on `PATH`):

```bash
python install_cli.py                       # runs the repository copy of bab_cli.py
python install_cli.py --source "<addons>/blender_ai_bridge/bab_cli.py"   # or an installed copy
```

Without installing: `python addon/blender_ai_bridge/bab_cli.py <command>`.

```bash
bab instances                         # running bridges (pid, port, scene, file, version)
bab tools                             # every tool: name and one line
bab find bone weight                  # search names, descriptions and argument names
bab help inspect_object --brief       # call shape: required/optional argument types
bab help inspect_object               # full input schema and annotations
bab call scene_overview               # call one tool; arguments are a JSON object
bab call execute_bpy_script '{"code": "import bpy\nresult = [o.name for o in bpy.data.objects]", "read_only": true}'
bab call execute_bpy_script --args-file script_args.json   # or --args-file - for stdin
bab lease acquire                     # observe_write_context + write_lease_acquire
bab call execute_bpy_script '{"code": "import bpy\nbpy.ops.mesh.primitive_cube_add()"}'
bab lease release
bab batch calls.jsonl                 # {"tool": ..., "arguments": {...}} per line, one session
```

Output is JSON on stdout; `call` drops the text copy of `structuredContent`, and images
are omitted unless you pass `--images DIR` (`--raw` prints the full MCP result); each
entry of `images` carries the `index` that a tool's `content_index` refers to.
Exit codes: `0` ok, `1` the tool returned an error (its JSON is still on stdout),
`2` bad command line or arguments, `3` bridge unreachable or transport error,
`4` the call needs a write lease. Errors other than tool errors go to stderr.

Every `bab` run is a new process, so the session state lives on disk under
`%USERPROFILE%\.blender-ai-bridge\cli\`, keyed by a **client key**: `--client-key`,
else `BLENDER_AI_BRIDGE_CLIENT_KEY`, else a key created once on first use. The scene
pin (`bab pin <scene>` / `bab unpin`), the remembered instance (`bab select <id>` /
`bab release`) and the write lease survive between calls for that key. The lease
secret is stored there, never printed, and is dropped when Blender restarts. Give
each concurrent agent its own key (for example `BLENDER_AI_BRIDGE_CLIENT_KEY=codex-rig`):
two agents on one key share one lease and one pin. With several Blender instances,
target one per call with `--instance <id>` or remember one with `bab select`;
`bab session` shows the key, target, pin and whether a lease is held.

## Agent skill

The repository ships an Agent Skill in `skills/blender-ai-bridge/` that teaches a
client the bridge-specific rules: session setup, units, strict argument shapes,
observation/stale handling, safe edits and recovery. It is client-side and is not
part of the Blender extension ZIP.

```bash
python install_skill.py --target qoder     # ~/.qoder/skills/
python install_skill.py --target claude    # ~/.claude/skills/
python install_skill.py --target custom --dest <path>
```

Start a new client session after installing. `AGENTS.md` contains the developer
rules for working on this repository. See `skills/README.md` for the skill layout.

## Tools

| Tool | Purpose |
|---|---|
| `scene_overview` | Counts, roots, selection, active object, camera, units, render settings |
| `scene_hierarchy` | Full outliner tree with types, visibility and materials |
| `scene_graph_query` | Typed roots/children/descendants/ancestors/describe queries with limits |
| `get_object_details` | Transforms, bounds, mesh stats, UVs, weights, shape keys, modifiers, material nodes, animation |
| `list_scene_meshes` | Stable mesh names, dimensions and face counts |
| `inspect_api` | Live Blender 5.2 RNA: operator arguments, type properties/functions, 5.2 notes |
| `search_documentation` | Local keyword search over bundled release docs with ranked file/line snippets |
| `list_addons` | Add-ons/extensions: modules, enabled flag, preference keys, operator prefixes; `include_disabled` for installed but disabled ones |
| `inspect_addon` | One add-on's operators, declared properties, required arguments, preference values (secrets redacted) and bounded docs/README |
| `set_addon_preferences` | Write add-on preference values only with `confirm=true`; secret and read-only keys refused |
| `call_addon_operator` | Call an add-on operator with declared arguments and an optional editor context; undo checkpoint and bounded diff |
| `overlay_draw` / `overlay_clear` / `overlay_list` | Agent drawing layers over the 3D viewport (edges, colored faces/heatmaps, segments, points, labels); UI only |
| `edit_journal` | Edit Mode edge-selection and seam changes, polled once per second |
| `execute_bpy_script` | bpy execution with an accident guard, optional undo checkpoint and bounded diff; arbitrary Python can mutate even when `read_only=true` |
| `rig_studio_command` | RigStudio's public versioned JSON API, including complete result/error and its own revision tokens |
| `bridge_call_status` | Retrieve the outcome of a timed-out call without submitting its mutation again |
| `inspect_scene` | Contact sheet across cameras/view presets/frames, rejected when the scene revision changes |
| `get_capabilities` | Engines, Workbench, GPU, observation modes, units and store |
| `observe_scene` | Immutable observation: image + scene snapshot + revision + camera + frame |
| `crop_observation` | Full-resolution fragment with a source coordinate map |
| `pick_surface` | Pixel → evaluated surface, normal, polygon, UV/UDIM, occluders; stale-safe |
| `compare_observations` | Before/after pixel diff, bounding box and heatmap |
| `list_observations` | Recent observations with revisions and missing channels |
| `inspect_object` | One object in an observation, authored/evaluated details |
| `inspect_rig` | Rest/pose bones, roll/matrices, constraints, weight summaries, meshes and shape keys |
| `inspect_character_source` | Bounded ARKit52 source probe: skinned mesh, UV/material presence, stored and evaluated morph deltas, neutral restoration; export/runtime remain unverified |
| `inspect_glb_character` | Read one local GLB/glTF artifact for ARKit52 morph names and POSITION deltas, skin links, UVs and material references; visual quality and runtime remain unverified |
| `inspect_deformation` | Rest-vs-pose evaluated-vertex displacement per deformed mesh, with frame/pose restore |
| `inspect_animation` | Actions/slots/fcurves/keyframes, NLA, drivers and shape-key animation |
| `inspect_node_tree` | Material/world/group/compositor node types, links, groups and optional socket defaults |
| `capture_views` | Per-view canonical observations plus a contact sheet, tile bounds and merged registry |
| `measure_geometry` | Minimum surface distance or intersection count between scopes |
| `plan_next_view` | Suggested next orbit/detail/isolate/frame observations |
| `validate_task_result` | Evidence-presence inventory; criteria stay `unverified` until independently measured |
| `analyze_reference` | Strict Agent Eyes contract: local ComfyUI MoGe relative depth/normals with provenance |
| `comfy_queue` | Read local ComfyUI running/pending prompt ids and recent history; read-only |
| `list_comfy_templates` | Built-in checkpoint txt2img/img2img template names and parameters |
| `submit_comfy_template` | Submit a built-in checkpoint graph (with img2img upload) to local ComfyUI |
| `submit_comfy_workflow` / `get_comfy_job` | Submit a generic Comfy prompt graph and poll completed/failed/running/queued state |
| `cancel_comfy_job` | Delete a pending Comfy prompt; running prompts are refused because `/interrupt` is global |
| `segment_reference` | Extension: promptable SAM3 masks on an existing image artifact |
| `render_viewport` | Camera/current or framed front/side/top/three_quarter/hero render fallback |
| `viewport_state` | GUI 3D Viewport state: area/region, shading, view transform, mode, selection |
| `viewport_frame` | GUI 3D Viewport PNG via `Window.screenshot`; headless returns `HEADLESS_VIEWPORT_UNAVAILABLE` |
| `viewport_navigate` | Semantic orbit/pan/zoom/frame-selected/center-cursor in the GUI viewport |
| `ui_context` | Windows, screens, workspaces, areas, regions, active space settings, modes and `ui_token` |
| `ui_observe` | Semantic UI context plus an optional 3D Viewport PNG in one observation |
| `ui_act` | Semantic workspace/mode/shading/overlay/gizmo/region/view/editor actions with stale-token refusal and a receipt |
| `ui_call_status` | Recover a UI receipt; confirm a deferred workspace change without re-running the action |
| `render_scene_image` | Final scene-camera render returned as a PNG image |
| `view_image` | Re-open an image from the bridge temp folder or the project |
| `place_camera` | Create/re-pose a camera aimed at a world point |
| `inspect_geometry` | rests_on / contact / surface / clearance measurements |
| `inspect_mesh_seams` | Authored seam/boundary/non-manifold edges plus UV-discontinuity edges per UV layer |
| `inspect_evaluated_mesh` | Evaluated (post-modifier) seam/UV edges and UV stats; exact source indices or a bounded nearest-surface sample |
| `inspect_uv_map` | UV bounds, area/ratio, islands, degenerate/outside polygons and UV-seam counts |
| `inspect_uv_overlap` | Approximate UV overlap cells, area/fraction and overlapping polygon pairs |
| `inspect_uv_metrics` | Exact UV triangle overlap, UV/world area and texel density |
| `inspect_uv_artifacts` | Inline authored UV layout and relative area-stretch PNGs for one named layer |
| `inspect_texture_alignment` | One call over an object or its selected faces: form lines against texture lines (signed surface distance), raised or sunk details against their paint (shift vector), paint with no relief under it (baked-in shade), mesh addresses and PNGs with both outlines |
| `list_scenes` | Local scenes, window bindings, object counts, frame, camera and dirty state |
| `create_scene` | Create an app-style local scene (camera, light, copied settings) or an empty one, optionally bind it |
| `switch_scene` | Bind an existing scene to a window without saving; stale-scene refusal |
| `list_recent_projects` | Recent projects from `recent-files.txt` with existence, size, mtime and current/dirty state |
| `open_recent_project` | S3 denies the deferred open before scheduling; the owner opens in Blender, then obtain fresh context and a lease |
| `transform_observation` | Resize/pad/rotate a delivered observation image with an explicit source-to-delivered affine |
| `list_operations` / `get_operation` | Local metadata history of mutating bridge calls; script text is never stored |
| `operations_for_object` / `operation_history_summary` | Filter history by affected object/lease; summarize counts by tool/status/lease |
| `set_operation_lease` | Tag subsequent logged calls with a lease id/label; metadata only, not a lock |
| `prune_operations` / `clear_operations` | Confirm-gated retention: prune by keep_last/age or delete the history log |
| `list_asset_libraries` | Local asset libraries, paths, import settings and scan counts |
| `list_asset_catalogs` | Catalogs parsed from `blender_assets.cats.txt` with UUID/path/name |
| `search_asset_library` | Search datablock names in local asset-library `.blend` files |
| `inspect_asset` | Read asset metadata/stats in a child Blender; optional stored-preview PNG export |
| `assign_asset_catalog` | Assign/clear an asset catalog with confirm, safety copy, stale-SHA and configured-library checks |
| `add_rule` / `list_rules` | Persistent local agent rules with tags, priority and enabled state |
| `update_rule` / `remove_rule` | Edit or delete a stored rule; active rules are also returned by `get_capabilities` |
| `add_moodboard_image` / `list_moodboard_images` | Local reference album: copy observation/local images, list newest-first with tags |
| `inspect_moodboard_image` / `crop_moodboard_image` | Mean RGBA/palette/alpha inspection and bounded pixel crop |
| `arrange_moodboard_grid` | Compose selected/all references into a padded contact-sheet PNG |
| `view_moodboard_video` | Validate a local video; opt-in one/up-to-8 poster frames and an optional contact sheet |
| `append_library_asset` | Append/link one asset into the scene; stale-revision refusal |
| `list_terrain_assets` | List local heightmap images with dimensions; no cloud terrain catalog |
| `import_terrain_asset` | Build a displaced grid mesh from a local heightmap's linear non-color values |
| `create_checkpoint` | Write a recovery copy of the current unsaved state to the bridge temp folder |
| `list_checkpoints` | List recovery copies with scene/frame/size/SHA-256 metadata |
| `restore_checkpoint` | S3 denies the deferred restore before scheduling; the owner restores in Blender, then obtain fresh context and a lease |
| `submit_render_job` | Render a frame, PNG sequence or MP4 in a child Blender from a temp snapshot; `queue=true` appends instead of `BUSY` |
| `submit_export_job` | Export scene/selected/named objects in a child Blender from a temp snapshot; shares the FIFO queue |
| `get_render_job` / `list_render_jobs` | Poll/refresh durable render and export job state, output and errors |
| `describe_propbr_operation` | Read the selected ProPBR operation from a local worker |
| `submit_propbr_job` | Queue Inspect, Scan, Bake, Audit or Seams on a pinned GLB copy |
| `cancel_render_job` | Cancel a running child or remove a queued job owned by this bridge |
| `inspect_material` | Material graph, Principled inputs, textures, UV maps, image colorspace/interop_id/is_data |
| `inspect_paint_channels` | Texture channels and color attributes on a mesh |
| `inspect_paint_layer_stack` | Heuristic image-texture layer paths to Base Color (not exact Mixar layers) |
| `create_layered_material` | Local Blender node layers with masks, arbitrary float/color/vector Principled channel overrides and normal bump; not Mixar Paint |
| `save_paint_project` / `list_paint_projects` | Save/list local node-layer presets as JSON; image masks reference paths |
| `load_paint_project` / `remove_paint_project` | Replay a preset onto an object as a new material, or delete the preset file |
| `create_procedural_material` | Local noise/wood/marble/checker/gradient/brick material presets; optionally assigned |
| `set_paint_layer` / `remove_paint_layer` | Edit/remove a local node layer by name |
| `inspect_assembly` | Parent/child assembly tree, bounds, constraints, modifiers and duplicate mesh parts |
| `inspect_spatial_constraints` | AABB overlap/touch/separate/contains, parent-child flags, constraints and ground checks |
| `measure_groups` | Named-group union bounds, missing members and group-to-group AABB relationships |
| `move_groups` | Rotate/scale/translate named groups around a pivot with stale/shear refusal, undo and selection preservation |
| `bridge_list_instances` | Proxy: healthy local Blender bridges, scene/pid/port and selection |
| `bridge_select_instance` / `bridge_release_instance` | Proxy: pin or release one bridge instance for this MCP connection |
| `bridge_pin_scene` / `bridge_release_scene` | Proxy: pin/release a scene context for subsequent calls; stable client keys persist per instance and client |
| `export_scene` | GLB, GLTF, FBX, USD, USDZ, STL, OBJ with selection restore |

The vision contract tools (`get_capabilities`, `observe_scene`, `pick_surface`, `crop_observation`,
`compare_observations`, `inspect_object`, `inspect_rig`, `capture_views`, `measure_geometry`,
`plan_next_view`, `validate_task_result`, `analyze_reference`) return the Agent Eyes envelope:
`request_id`, `status`, `data`, `content`, `errors`, `provenance`, `confidence`. Canonical
observations under `data.observations` validate against `observation.schema.json` v0.1; artifact
and transform IDs are listed in `data.registry`. Contract responses are envelope-only;
tool-specific fields live under `data`.

Stable identifiers: `scene_overview` returns `roots[].object_id`, `roots[].session_uid` and an
`armatures[]` summary; `scene_hierarchy` and `get_object_details` include `session_uid`.
`inspect_rig` accepts either the object name or the numeric `session_uid` as `rig_id`.
`execute_bpy_script` accepts `code` or the `script` alias, plus `label`, `read_only`/`no_undo`;
read-only calls do not create an undo step.

## Agent workflow

1. `scene_overview`, then `scene_hierarchy` or `get_object_details`.
2. Check exact API signatures with `inspect_api` when a version-specific call is uncertain.
3. Before live writes, call `observe_write_context`, then `write_lease_acquire` with
   its scene id and revision. Use typed writes with a writer principal; renew between
   operations as needed and release when finished. This lease also gates live renders
   and exports. See [S3 authority](docs/S3_AUTHORITY.md).
4. Use raw `execute_bpy_script`, `call_addon_operator`, or `rig_studio_command` only
   as admin while holding a lease, even with `read_only=true`. The proxy cannot renew
   the same channel while a call is blocked, so set a TTL longer than the operation.
5. Verify every visible change with `render_viewport`; use the framed presets when the
   scene has no useful camera.
6. Measure contact/clearance with `inspect_geometry` where parts must fit.
7. Deliver with `export_scene` while the lease is active.

The example uses arbitrary Python and therefore requires an admin principal and an active write lease.

```python
import bpy

bpy.ops.mesh.primitive_cube_add(size=0.2, location=(0, 0, 0.1))
cube = bpy.context.active_object
cube.name = "BridgeCube"
result = {"name": cube.name, "dimensions": list(cube.dimensions)}
print("created", cube.name)
```

## Installed add-ons (RigStudio example)

For RigStudio, call its public JSON API directly. Observe first and pass its exact
revision and token fields back in the command:

```text
rig_studio_command(command={"command":"workflow.inspect"})
rig_studio_command(command={"command":"workflow.build", "expected_revision":7,
                            "expected_workflow_token":"<token from inspect>"})
```

The bridge also supports generic installed add-ons. Discover and inspect their
operator contracts before calling them:

```text
list_addons(query="rig_studio", include_operators=true)
inspect_addon(module="bl_ext.rig_studio_f.rig_studio")
call_addon_operator(
  operator="rig_studio.fit_preview",
  arguments={"preview_json": "..."},
  area_type="VIEW_3D"
)
```

RigStudio uses separate token families for profile, existing-rig and workflow
commands. Pass the token returned by the corresponding inspection unchanged;
Bridge's `scene_revision` does not replace any RigStudio token. Direct JSON API
calls do not push GUI undo steps. The generic operator path remains available for
other installed add-ons.

Faceit 2.3.73 on Blender 5.2 may fail in its lash clean/smooth path with
`enum "BONE_SELECT" not found` from `bpy.ops.object.vertex_group_smooth`. `BONE_SELECT` is not
removed: it is a dynamic enum item that Blender only exposes when the active object is an armature
in Pose Mode. Run the FaceIt step with the armature active and in Pose Mode, or call
`vertex_group_smooth` without `group_select_mode` / with `ALL` or `BONE_DEFORM`. This is a FaceIt
context issue, not a missing enum.

## Security

- The HTTP server binds to `127.0.0.1` only, requires a per-launch bearer token,
  rejects browser `Origin` headers and checks the `Host` header.
- `bpy.app.online_access` is reported in `/health` and `get_capabilities`; local
  operation is loopback-only, so Blender's online-access opt-out does not disable it.
- The discovery record is written under `~/.blender-ai-bridge` with owner-only
  permissions where the OS supports it.
- `execute_bpy_script` blocks `os`, `sys`, `pathlib`, `subprocess`, `socket`,
  `threading`, `open`, `eval`, `exec`, dunder attributes and the destructive
  `wm` operators. This is an accident guard, not a sandbox against hostile code:
  bpy can still write files through operators.
- Export paths are limited to the home folder and the current project.
- The stdio transport accepts responses up to 16 MB; returned images are capped at 8 MB.
- `crop_observation` rejects rectangles outside the source image with `OUT_OF_BOUNDS`.

## Agent eyes

The vision layer follows the observation contract from the Agent Eyes research:

- `observe_scene` writes an immutable `observation_id` with the image, a compact scene summary,
  `scene_revision`, frame, camera matrix/lens/sensor, units, mode and explicit `missing_channels`.
  The full snapshot is written to `snapshot_uri`; the response never inlines it. Use
  `numeric_delivery: "artifact_reference"` to get `snapshot_ref` (URI + SHA-256). `view` accepts
  a contract object or a string alias: `scene_camera`, `diagnostic`, `camera`, or a view preset.
- `pick_surface` maps a pixel back through that saved camera to the evaluated surface: object,
  world hit, normal, distance, polygon, UV layer/coords/UDIM, mapping quality and occluders.
  A changed scene revision returns `STALE_OBSERVATION` instead of silently mixing old pixels
  with new geometry.
- `crop_observation` returns a full-resolution fragment plus the source coordinate map.
- `compare_observations` returns a pixel diff, changed fraction and bounding box, and a heatmap.
- Modes: `rgb` uses the scene's engine/materials/lights; `neutral` and `object_id` use Workbench
  as diagnostic modes and declare that materials/lighting (and for object_id, normals) are missing.

The first vertical slice is: observe → pick the surface under a pixel → make a limited edit →
observe again → compare. Depth/normal reconstruction and SAM masks run through local ComfyUI;
a local VLM is not connected.

The vision tools return the Agent Eyes envelope (`request_id`, `status`, `data`, `content`,
`errors`, `provenance`, `confidence`). `data.observations` contains canonical observation cores;
all 31 generated cores validated against `observation.schema.json` v0.1 with zero errors.
Artifacts and transforms are registered under `data.registry`. The complete research package,
including `specs/tools_contract.json`, `specs/evaluation_cases.json` and the implementation plan,
is in `docs/agent_eyes_package/`.

R0 contract checks: every contract tool now carries the strict `tools_contract.json` input schema,
argument validation returns `INVALID_INPUT` envelopes, `get_capabilities` registers sessions and
`observe_scene` returns `SESSION_NOT_FOUND` for unknown ones, and every registry artifact/transform
pointer resolves to the same response. `tests/contract_conformance.py` audits schemas, observation
cores, pointers, image delivery and negative codes. Promptable SAM3 lives in the extension tool
`segment_reference`, because the strict `analyze_reference` schema has no prompt field.

R1 truthfulness (0.4.9–0.4.10): scene revision now covers local/world transforms, mesh topology, vertex positions and UVs (bounded), weights, shape keys, modifiers, armature rest/pose, material/world node identity and sampled socket values, lights, camera, frame/subframe, selection and render settings. Observations run inside a state guard that restores camera, frame/subframe, active/selected objects, mode, engine and shading, and returns `STATE_RESTORE_FAILED` if it cannot. `immutable_snapshot` now freezes the observation camera plus visible evaluated mesh triangles, instance metadata, material slots and UV sets into a bounded gzipped sidecar; exact picks keep using that geometry after the scene changes. Oversized captures report the limit instead of storing a partial snapshot.

R2 surface mapping (0.4.11): `pick_surface` now returns a depsgraph `instance_id`/`persistent_id`, evaluated triangle index and barycentrics, a source-face mapping status (`exact` or `unavailable`), material slot, all mesh UV sets, geometric and best-effort shading normals, and supports `all_intersections` and `selected_objects_only` with multiple object ids. Seams, exact UV metrics (now available through `inspect_uv_metrics`), panoramic rays and exact source mapping across topology-changing modifiers remain partly pending; `inspect_evaluated_mesh` provides a bounded nearest-surface sample for those modifiers.

## Current limits

The authoritative status board is [docs/KNOWN_GAPS.md](docs/KNOWN_GAPS.md). At 0.4.85:
translation-only display crop/pick, R2 instance/triangle/barycentric/UV pick, mesh-seam/UV-map/UV-overlap
inspection, material/paint-channel inspection, local scene tabs, local asset-library search/append,
recovery checkpoint copies, durable child-process render/export jobs with a FIFO queue, local operation
history, GUI viewport state/frame/navigation and semantic UI context/observe/act work. Frozen
`immutable_snapshot` geometry/UV picks work within the 120k-triangle, 1024-instance and 128MB capture
bounds; larger observations report `snapshot_geometry=false` and exact queries refuse honestly. Display
resize/padding/rotation, frozen snapshots, arbitrary native widget clicks, viewport streaming,
panoramic rays, metric depth, VLM, Trellis2/PBR, per-percent MCP progress
notifications (task status notifications are implemented) and node
evaluation are not implemented. Model-estimated depth/normals/masks
must not be used as native measurements. See [GUIDE](docs/GUIDE.md) and the
[observation contract](skills/blender-ai-bridge/references/observation-contract.md).

Research input: [Agent_Eyes_Research_2026-10-21.pdf](docs/Agent_Eyes_Research_2026-10-21.pdf).

## Practices borrowed

The implementation is original, but six habits are deliberately taken from
[Loopcut](https://github.com/Samffprice/loopcut) (GPL-3.0), another Blender 5.2 agent fork,
and from Mixar's published MCP bridge:

- **Measure the result, not the model's claim.** `execute_bpy_script` compares fingerprints
  taken before and after: transforms, visibility, modifiers, material/node counts, vertex and
  active-UV hashes, plus render settings. Image pixel edits and some node-property edits are
  listed as untracked in `diff_note`.
- **One-click back.** Every script call pushes a Blender undo checkpoint first.
- **Ask the running API.** `inspect_api` reads RNA from the live process and includes tested
  Blender 5.2 notes (layered actions, node-group interfaces, image `media_type`, `//` paths).
- **Frame the subject.** `render_viewport` can build a temporary camera for named objects
  instead of depending on whatever camera the file happens to have.
- **Inspect across views.** `inspect_scene` builds one contact sheet from cameras or view
  presets and frames, with a before/after scene-revision check; stale captures are refused.
- **Ask the live enum.** The engine list is obtained by probing Blender's dynamic enum, since
  RNA's static `enum_items` can hide Cycles and Workbench.

Approval before a mutation stays in the MCP client; the bridge does not hide scene edits.

## Tests

Use the explicit portable allowlist and, under a separate authorized window, the serial native runner described in [development](docs/DEVELOPMENT.md#current-candidate-and-separate-qualification-commands). The commands below are focused diagnostics, not an instruction to run every native script or evidence that every route passed.

```bash
python -m compileall -q addon
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/docs_search_blender.py  # bundled docs search
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/smoke_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/features_blender.py
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/contract_blender.py
python tests/mcp_e2e.py             # legacy handshake + MCP 2026-07-28 discovery
python tests/contract_conformance.py --portable-only  # 12 schema declarations and pointer helpers only
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/r1_blender.py  # revision, frozen snapshot pick, restore
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/lease_coedit_blender.py  # owner selection/annotation keep the lease; conflicts refused
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/display_transform_blender.py  # resize/pad/rotate pick
python tests/r2_blender.py  # instance/triangle/barycentric/UV/all-intersections
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/viewport_headless.py  # GUI-only errors
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/mesh_inspect_blender.py  # seams, UV maps, evaluated mesh
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/scenes_blender.py       # scene list/create/headless switch
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/assets_blender.py       # local library search/append
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/checkpoints_blender.py  # recovery copies
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/uv_overlap_blender.py   # approximate UV overlap
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/uv_metrics_blender.py    # exact UV overlap/texel density
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/uv_artifacts_blender.py  # authored UV layout and area-stretch PNGs via MCP
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/render_jobs_blender.py  # PNG/MP4 jobs, BUSY, FIFO queue, cancel
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/propbr_jobs_blender.py  # ProPBR queue and receipt
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/materials_blender.py    # material/paint inspection
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/material_layers_blender.py  # node-layer create/edit/remove
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/paint_masks_blender.py  # noise/checker masks
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/paint_channels_blender.py  # arbitrary Principled channels
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/paint_projects_blender.py  # layer project presets
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/procedural_materials_blender.py  # procedural presets
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/deformation_blender.py   # rest-vs-pose deformation
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/skin_query_blender.py   # read-only skin-weight queries
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/asset_catalogs_blender.py  # catalog parsing
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/asset_inspect_blender.py  # asset metadata + preview PNG
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/terrain_blender.py  # heightmap terrain import
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/color_management_blender.py  # OCIO sRGB/data color spaces
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/animation_blender.py  # actions/NLA/drivers/shape keys
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/node_tree_blender.py  # material/group node trees
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/assembly_blender.py     # assembly tree/bounds
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/spatial_blender.py      # AABB/constraints/groups
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/scene_graph_blender.py  # typed graph queries
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/projects_blender.py     # recent projects listing
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/operations_blender.py   # operation history
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/rules_blender.py        # local rules store
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/moodboard_blender.py    # local moodboard
blender --background --disable-autoexec --python-exit-code 1 --python tests/agent_desk_blender.py  # workspace ws, overlay, edit journal
BLENDER_USER_SCRIPTS=<tmp> blender --background --disable-autoexec --python-exit-code 1 --python tests/addons_blender.py  # disabled add-ons, prefs, docs, operator undo+diff
# Historical/manual diagnostics only; S3 rejects deferred restore/open.
# These are not current release gates:
# python tests/restore_e2e.py
# python tests/project_open_e2e.py
python tests/mcp_tasks_e2e.py        # MCP tasks: render task create/poll/output/missing id
python tests/mcp_task_notifications_e2e.py  # subscriptions/listen task status notifications
python tests/proxy_instances.py      # multi-instance list/select/release with fake bridges
python -m unittest tests.test_bab_cli   # bab CLI: separate processes keep pin, lease and selection
python tests/bab_cli_e2e.py           # bab against an isolated background Blender (instances, help, read, leased write)
python tests/surface_address_proof.py # pixel -> object/triangle/barycentric/UV against analytic answers (BAB-67)
python -m unittest tests.test_texture_alignment  # texture lines and details against the form on surfaces with a known answer (numpy)
python tests/texture_alignment_proof.py # inspect_texture_alignment through bab against painted answers (BAB-68, BAB-72)
python tests/ui_live.py              # live GUI ui_context/ui_observe/ui_act with state restore
python tests/skill_check.py          # agent skill structure and links
python tests/docs_check.py            # documentation links and wiki plan
python tests/comfy_blender.py        # requires local ComfyUI with MoGe v2 and SAM3
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/comfy_queue_blender.py  # Comfy queue status (fake server)
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/comfy_jobs_blender.py   # Comfy workflow jobs (fake server)
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/comfy_templates_blender.py  # checkpoint templates (fake server)
```

The contract test covers all 12 Agent Eyes tools, canonical cores, registry, evidence and stale
refusal. Canonical observations can also be checked against
`docs/agent_eyes_package/Agent_Eyes_Blender_2026-10-21/specs/observation.schema.json` with
`jsonschema`.

## Roadmap

The plan and current status live in [docs/KNOWN_GAPS.md](docs/KNOWN_GAPS.md) and the
upstream audit in [docs/PARITY.md](docs/PARITY.md). Next: scene tabs, checkpoints,
durable jobs, asset libraries and materials/paint, then remaining R1/R2/R3 surface
and rig work, local CV expansion and release criteria. An optional
built-in chat panel is not part of the current bridge.

## License

GPL-3.0-or-later. The implementation is original; it borrows architectural ideas
from Mixar's published MCP bridge (also GPL) but no Mixar code is copied.

## Typed candidate translation (0.4.82)

`candidate_inspect`, `candidate_translate`, `candidate_status` and `candidate_accept`
translate one eligible native mesh in a child copy, independently verify its saved
state, and publish a NEW `.blend` exclusively. Source/stale/unsupported checks are
explicit; this does not merge into the live scene or expand Observer authority.
[Domain, storage configuration, numeric evidence and limits](docs/CANDIDATE_TRANSLATION.md).

## Legacy stability (0.4.85)

Legacy final/viewport rendering now reports Blender operator cancellation and refuses
to accept a stale output image. Discovery filters a selected instance before probing
others; automatic probes have a bounded timeout and briefly cache transport failures.
Authentication failures and mismatched instance identities are not cached. The focused
fake HTTP and render regressions pass; this maintenance slice has no native Blender
runtime qualification.

## Client context and job control (0.4.83)

[S1 client context](docs/CLIENT_CONTEXT.md) gives each proxy its own scene pin and audit lease namespace, with stable `--client-key` / `BLENDER_AI_BRIDGE_CLIENT_KEY` recovery and read-only `bridge_clients`. [PR #1 job control](docs/CANDIDATE_JOB_CONTROL.md) adds candidate listing/cancellation. S2 implements isolated managed slots; S3 per-launch principals and mandatory host write leases are described in [S3 authority](docs/S3_AUTHORITY.md).

Additional checks: `python -m unittest discover -s tests -p test_client_context.py`, `python -m unittest discover -s tests -p test_candidate_control.py`, `python -m unittest discover -s tests -p test_execution.py`. Native acceptance remains an isolated factory-startup Blender check; upgrading the owner's loaded add-on requires a session boundary.

## Managed agent slots (0.4.84)

Independent background Blender copies support typed pose/shape/visibility edits, evaluated measures, 18+ view renders through one family FIFO GPU queue, contact sheets, fast status/cancel, TTL/watchdog cleanup and exclusive new `.blend` selection publication. Ordinary image dependencies are frozen and packed only in copies. This is an explicit managed tool subset; raw Python, nested jobs and live merges remain unavailable. Read [the S2 handbook](docs/AGENT_SLOTS.md).

## Release preparation and qualification

The 0.4.89 development candidate declares 141 add-on tools plus six proxy tools (147 total), with 91 runtime package entries and 17 documentation entries. The public portable runner has 30 explicit modules (24 core + 6 extras). [Retained recovery](docs/RECOVERY.md) adds authenticated preview/apply controls that preserve original records and artifacts. Qualification is recorded per exact source/archive/run; implementation alone is not qualification. Native acceptance, publication and normal-profile activation remain separate.

Historical Phase C qualification for 0.4.87 recorded 271 tests run: 269 passed and two skipped, plus 15 separate conformance-harness tests run and passed. Its owned main Blender/MCP run passed 17 scenarios. Separate conformance checked all 12 schema declarations but exercised seven contract tool names live, with 16 checks; it did not exercise all 12 tools live. Native evidence binds to the tested archive, not later source edits.

The public portable runner is `python tests/run_portable.py --report-file <fresh-report.json> --temp-root F:\Temp`; it uses a 31-module allowlist (25 core + 6 extras), including S3 preflight and revision-receipt regressions. Read actual run/passed/skipped/failure/error/expected-failure fields from the result; the module count is not a passed-test count. The public native entry point is `tests/run_native.py`, with explicit frozen-archive and window flags documented in [development](docs/DEVELOPMENT.md#current-candidate-and-separate-qualification-commands).

See [release criteria](docs/RELEASE_CRITERIA.md) for proposed 0.5/1.0 gates and [development](docs/DEVELOPMENT.md) for separate portable/native commands. Owner-profile activation and public publication are separate owner actions.
