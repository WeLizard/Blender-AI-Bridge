# Tools the bridge will need for the next character stages (research, 2026-11-21)

Upcoming Neiri work (queue `F:\Projects\Нейри\docs\TASKS.md`): dress the character from raw Tripo
garments (T-141, T-120, T-117), bake skin and face maps (T-122, T-124), face rig and visemes
(T-003, T-118), breast/butt spring physics (T-125), Unity export (T-127), combat and locomotion
clips (T-140, T-133), Geometry Nodes effects (T-144, T-135). Compared with what other Blender
MCP servers ship and with published methods.

## What other servers have

- [ceeyang/blender_mcp](https://github.com/ceeyang/blender_mcp), 159 tools: a *Rig Diagnostics*
  group (`check_rig` — zero-length bones, several roots, unweighted vertices, unnormalised
  weights, unapplied scale, missing constraint targets, L/R naming; `find_unweighted_vertices`,
  `get_bone_influence`, `normalize_weights`), `check_mesh`/`mesh_cleanup`, `bake_texture`
  (selected-to-active), `export_for_game` (duplicate, apply modifiers, triangulate, export).
- [dcc-mcp-blender](https://github.com/dcc-mcp/dcc-mcp-blender), 200+ tools: `transfer_maps`,
  `bake_textures`; `retarget_animation`; pose library (`save_pose`/`load_pose`);
  `validate_export_readiness`, `validate_animation`, `compare_asset_snapshot`; export presets;
  `blender-dev` `reload_modules` (add-on code reload without restarting Blender).
- [BlenderWeave](https://lobehub.com/mcp/pedronaugusto-blender-weave), [carlosh7](https://github.com/carlosh7/blender-mcp),
  [maghonemi](https://github.com/maghonemi/blender-mcp) (`transfer_weights`, `get/set_vertex_weights`),
  [dwgx/blender-copilot](https://github.com/dwgx/blender-copilot) (VRChat avatar export) —
  the same building blocks with different names.
- The official Blender Lab server ([overview](https://voyager.so/blog/blender-mcp)) exposes the
  Python API and scene inspection; no specialised character tools were found.

## Methods worth wrapping

- **Robust skin weight transfer** (Abdrashitov et al., SIGGRAPH Asia 2023): copy the body's
  weights only within a distance and normal-angle limit, inpaint the rest. Free add-on
  [sentfromspacevr/robust-weight-transfer](https://github.com/sentfromspacevr/robust-weight-transfer);
  a [Blender 5.2 fork](https://github.com/link-0402/robust-weight-transfer) uses SciPy instead of
  the missing Windows libigl wheel. An agent skill adds the same transfer plus a per-pose
  `garment_depth` check: how much deeper each garment vertex sits inside the body than at rest
  ([scenario-labs/skills PR 359](https://github.com/scenario-labs/skills/pull/359)).
- **ARKit export checker**: exact 52 names on every mesh, order, blendshape normals, keys left
  non-zero ([CaptureForge roadmap](https://github.com/H0wZy/captureforge)); refuse an FBX/GLB when
  the armature does not match the expected bone set.

## Gaps in our bridge, ordered by the stage that needs them

| # | Tool (proposed) | For | We have now |
|---|---|---|---|
| 1 | `garment_penetration` — per pose set, garment-vs-body signed depth per vertex (BVH, not AABB), worst list + heatmap through `overlay_draw` | dressing T-141/T-120/T-117, skirt T-131 | `inspect_spatial_constraints`/`measure_groups` are AABB only; `inspect_deformation` measures displacement, not contact |
| 2 | `transfer_weights_robust` — distance + normal limits, inpaint, smooth; dry-run report of inpainted vertices | dressing | project script `tools/rig/soft_weights.py`; nothing in the bridge |
| 3 | `check_weights` — unweighted / unnormalised vertices, influences over 4 (Unity), empty and non-deform groups, L/R asymmetry | dressing, Unity export | partly in `inspect_rig` / project `intake_check.py` |
| 4 | `submit_bake_job` — selected-to-active, cage/extrusion, maps (albedo, normal, AO, roughness, emit), target UV/atlas, child process like export jobs | skin/face bake T-122/T-124, Tripo garments | none; done by raw Python today |
| 5 | `validate_export_readiness` — before `submit_export_job`: applied scale, one root, deform-bones only, ≤4 influences, ARKit 52 + visemes per mesh, shape-key normals, materials/textures resolved; refuses with a list | Unity T-127 | after the fact only: `inspect_glb_character`, `inspect_character_source` |
| 6 | `reload_bridge` — reload all add-on submodules from disk | every bridge update (today: restart Blender) | none (`KNOWN_GAPS`: submodules stay stale) |
| 7 | Shape-key delta report and heatmap (BAB-36), visemes list | face T-003/T-118 | ARKit names only |
| 8 | Pose set and pose library: named test poses (squat, step, arms up, sit) applied and restored for checks 1, 3 and sheets | dressing, physics T-125 | `slot_set_pose` in slots only |
| 9 | Motion checks: foot sliding and ground contact, joint flips per frame | clips T-140/T-133 | `inspect_animation` (data only, no quality) |
| 10 | Spring-chain inventory: chains, colliders, bone weights for `cc_breast_*`/`cc_butt_*`/`cc_skirt_*` | physics T-125 | none |

Suggested order: 6 (cheap, removes restarts), then 1–3 (dressing is the current stage), 4, 5,
then 7–10 as their stages start. Retargeting stays in the project's `neiri-videomocap` scripts;
Geometry Nodes work is covered by `inspect_node_tree` and raw Python.
