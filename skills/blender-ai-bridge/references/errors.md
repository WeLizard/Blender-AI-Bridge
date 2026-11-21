# Error recovery

Contract tools return the Agent Eyes envelope:

```json
{
  "request_id": "...",
  "status": "error",
  "data": null,
  "content": [],
  "errors": [{"code": "STALE_OBSERVATION", "reason": "...", "details": {}, "retryable": false}],
  "provenance": null,
  "confidence": null
}
```

Read `errors[0].code` first, then `details`. Do not retry blindly; each code has a
different fix.

| Code | Meaning | Next action |
|---|---|---|
| `INVALID_INPUT` | Schema or argument violation | Read `details.violations`; fix the field path, remove extra keys, use the strict shape. |
| `SESSION_NOT_FOUND` | `observe_scene` used an unregistered session | Call `get_capabilities` with the same `session_id`, then retry once. |
| `OBSERVATION_NOT_FOUND` | Unknown or evicted observation id | Re-observe; do not synthesize an id. |
| `LEASE_CONFLICT` | The owner changed an object/material/image this lease wrote | Re-read it, tell the owner what you were about to change, release and acquire again; never overwrite blindly. |
| `READ_ONLY_SCRIPT_CHANGED_SCENE` | A `read_only` script (run without a lease) changed the scene | Undo is not pushed for it; report the change, take a lease and run writes without `read_only`. |
| `STALE_OBSERVATION` | Scene revision changed after capture | Re-observe. Never pass `allow_stale` for exact claims unless the user explicitly wants it. For a write lease while the owner keeps editing, retry observe+acquire, or ask the owner to enable `live_coedit`. |
| `SNAPSHOT_GEOMETRY_UNAVAILABLE` | Exact query needs frozen geometry, but this observation has none or exceeded the capture bound | Capture a new `immutable_snapshot` observation, or use live mode and state the limitation. |
| `OBJECT_NOT_FOUND` | Name/uid is absent in the observation scene | Re-list objects; names can gain `.001` suffixes. Prefer stable ids. |
| `MATERIAL_NOT_FOUND` | Material name is absent | List material slots with `inspect_material(object_id=...)`; use the exact name. |
| `LAYER_NOT_FOUND` | Node-layer name is absent | Inspect the material or use the names returned by `create_layered_material`. |
| `UNSAVED_CHANGES` | Project open needs explicit save/discard | Ask the user; call again with `unsaved='save'` or `'discard'` (discard creates a safety checkpoint). |
| `RIG_NOT_FOUND` | Armature not found | Check the rig name/uid and object type. |
| `OUT_OF_BOUNDS` | Pixel/crop outside the raster | Use `0 <= x < width`, `0 <= y < height`; read the observation size. |
| `NO_SURFACE_HIT` | Ray hit nothing | Check the camera, view, object scope and pixel; try a different observation. |
| `UNSUPPORTED_PROJECTION` | Panoramic or unsupported projection | Use `scene_camera` or `diagnostic` perspective/ortho. |
| `NO_NATIVE_GEOMETRY` | Object has no usable evaluated mesh | Pick another object or inspect the source data. |
| `UV_UNAVAILABLE` | No UV layer or UV mapping unavailable | Check `inspect_object` fields `uv`; do not invent UVs. |
| `TOPOLOGY_MAPPING_UNAVAILABLE` | Evaluated hit cannot map to source topology | Report the limitation; use authored geometry or a different query. |
| `CHANNEL_UNAVAILABLE` | Requested channel is not produced | Request `rgb`/`object_id`, or set `allow_partial=true` and report missing channels. |
| `IMAGE_NOT_DELIVERED` | No image content was delivered | Do not treat a path as visual evidence; retry delivery or use `view_image`. |
| `ARTIFACT_UNAVAILABLE` | Artifact id/role is unknown or file missing | Use an id returned by the same observation registry; re-observe if needed. |
| `INCOMPARABLE_OBSERVATIONS` | Different size/camera/frame/mode | Re-observe with the same view before comparing. |
| `AMBIGUOUS_TARGET` | More than one target/UV/transform matches | Narrow the scope/object ids or request explicit source pixels. |
| `CAPABILITY_UNAVAILABLE` | Backend or bridge does not implement it | Use the documented fallback; do not fake the capability. |
| `HEADLESS_VIEWPORT_UNAVAILABLE` | No GUI window/3D Viewport in background mode | Use render/observation fallback; do not claim live viewport access. |
| `HEADLESS_UI_UNAVAILABLE` | No GUI window for `ui_context`/`ui_observe`/`ui_act` | Use scene tools/render fallback; do not claim live UI control. |
| `HEADLESS_SCENE_UNAVAILABLE` | `switch_scene` has no GUI window | List/create scenes headless; switch only in a visible Blender window. |
| `STATE_RESTORE_FAILED` | Temporary diagnostic state could not be restored | Stop, restore manually, and report; do not continue mutating. |
| `MODEL_UNAVAILABLE` | Local ComfyUI node/model/checkpoint is missing | Check `get_capabilities`, ComfyUI health and model ids. |
| `UNCALIBRATED_ESTIMATE` | Model output is not calibrated for metric use | Mark it `model_estimated`; do not use it as a measurement. |
| `BUSY` | Blender or a heavy worker is occupied | Wait, reduce the request, or retry after the current job. |
| `JOB_NOT_FOUND` | Render job id is unknown | Use an id from `submit_render_job`/`list_render_jobs`; do not invent one. |
| `TIMEOUT` | Operation exceeded its budget | Reduce resolution/work, check for a stuck job, then retry. |
| `CANCELLED` | Request/task was cancelled | State what completed; do not assume rollback. |
| `TOLERANCE_NOT_DEFINED` | Quantitative criterion has no tolerance | Ask for a tolerance or return `blocked`, not `pass`. |

## Registry-level failures

- `INVALID_INPUT` with `violations` is produced before the tool function runs. The
  `path` is relative to the tool arguments; fix exactly that path.
- Unknown tool names or malformed JSON-RPC are protocol errors, not tool results.
  Do not retry them without changing the request.
- `tool_failed` with a traceback is a bridge bug or an unexpected Blender error.
  Report the tool name, request id and traceback; do not paper over it with a
  second mutation.

## Stale and undo

`ui_act` has a separate `ui_token` freshness check. Pass the token from
`ui_context`/`ui_observe` as `expected_ui_token`; if the layout, workspace, mode,
shading or view changed, the action returns `STALE_OBSERVATION` and does nothing.
A `workspace.set` receipt is `partial` with `deferred: true`; confirm the new
workspace with a fresh `ui_context` before relying on it.

A mutation can change the scene revision without changing the rendered image.
Re-observe after every accepted edit. If an edit went wrong, use the client's undo
or ask the user; do not "fix" it by resetting unrelated transforms, poses, shape
keys or selection. The bridge pushes at most one checkpoint per script call unless
`read_only` or `no_undo` is set. These flags only skip undo; they do not block
mutations. If a timed-out call reports `running`, query `bridge_call_status`
before retrying the mutation.
