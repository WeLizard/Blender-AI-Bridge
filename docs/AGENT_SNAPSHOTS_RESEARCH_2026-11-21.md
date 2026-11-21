# What else to capture for a VLM agent (research, 2026-11-21)

A web survey, compared with the vision audit registry in [TASKS](TASKS.md). Only sources that
were found are listed; papers marked "abstract" were read through their abstract or search
snippet, not the full text.

## Findings

| Capture | Why it helps an agent | Source | Bridge state |
|---|---|---|---|
| Set-of-Mark: numbers on regions, vertices, faces, islands | the agent names an element by id instead of describing it; gains reported for GPT-4V, two web-agent studies saw none | [SoM 2310.11441](https://arxiv.org/abs/2310.11441), [microsoft/SoM](https://github.com/microsoft/SoM) | partial: `overlay_draw` labels now reach `render_viewport` images (BAB-41); paired JSON of ids is still BAB-33 |
| SoM on multi-view mesh renders (textured + part colours) | numbers parts consistently across views | [CubePart 2605.28763](https://arxiv.org/html/2605.28763v1) (abstract) | no |
| XYZ axes and a metric ruler in the frame | axes alone helped GPT-4V, a scale helped further; follow-up covers GPT-4o and Claude 3.7 | [3DAxiesPrompts 2312.09738](https://arxiv.org/abs/2312.09738), [3DAxisPrompt 2503.13185](https://arxiv.org/html/2503.13185v1) | no; cheap through `overlay_draw` segments + labels |
| Multi-view contact sheet (incl. 2x2 normals) | holes and missing parts are visible in one image | [Judging to Improve 2606.20364](https://arxiv.org/pdf/2606.20364) (abstract), [Gen3DEval CVPR 2025](https://openaccess.thecvf.com/content/CVPR2025/papers/Maiti_Gen3DEval_Using_vLLMs_for_Automatic_Evaluation_of_Generated_3D_Objects_CVPR_2025_paper.pdf) | partial: `capture_views` contact sheet |
| Normals and depth as inputs | geometry defects show better in normals | [3D-DefectBench 2607.10826](https://arxiv.org/html/2607.10826) | yes (BAB-30) |
| Code → render → compare with target loop | the comparison step gives the main gain on BlenderGym | [VIGA 2601.11109](https://arxiv.org/abs/2601.11109) (abstract), [BlenderGym 2504.01786](https://arxiv.org/abs/2504.01786) | partial: diff heatmap exists; reference side by side in the same camera does not |
| Scene graph + render for self-critique | ties layout numbers to the picture | [SceneCraft 2403.01248](https://arxiv.org/pdf/2403.01248) | yes (`scene_graph_query`) |
| Bounding boxes / parts / whole from fixed views | proportions before detail | [ShapeCraft 2510.17603](https://arxiv.org/abs/2510.17603) (abstract) | partial |
| Material render for comparison with a sample | material matching | [VLMaterial 2501.18623](https://arxiv.org/abs/2501.18623) | partial |

No published evidence was found for matcap, silhouette, curvature or AO as VLM inputs, nor for
weight/UV/defect heatmaps specifically; their value rests on our own tasks (BAB-34/35/36).

## Recommended next steps (in order)

1. **Set-of-Mark in snapshots (BAB-33).** Now that layers reach `render_viewport`, add a helper
   that labels faces/islands/bones and returns the paired JSON (id → position, neighbours).
2. **Axes and ruler.** `overlay_draw` segments for world axes and a metre scale near the object,
   labelled; one call, no new rendering code.
3. **Contact sheet for `render_viewport` presets.** front/side/back/three_quarter (+ normals) in
   one PNG with captions.
4. **UV frame (BAB-34).** UV layout image with checker and per-island stretch/texel-density
   colours.
5. **Weights in pose, before/after (BAB-35).** Two poses on one sheet.
6. **Defect highlight.** non-manifold, flipped normals, self-intersections (BVHTree) painted
   through `overlay_draw` faces with a JSON list.
7. **Reference in the same frame.** Camera from the reference projection, side by side and a
   semi-transparent overlay; sections through `bisect_plane` drawn as lines.
