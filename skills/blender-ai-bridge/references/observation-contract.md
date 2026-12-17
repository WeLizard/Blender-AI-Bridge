# Observation contract

## Identity

- `observation_id`: opaque id for one image + camera + scene revision.
- `scene_revision`: hash of the scene state at capture time. It changes after
  transforms, pose, camera, frame, material, visibility and many edits.
- `artifact-<id>-source`: the source raster.
- `artifact-<id>-delivered`: the raster delivered to the agent after crop/resize.
- `transform-<id>`: mapping between source and delivered rasters.

Every artifact and transform id is listed in `data.registry`. Resolve
`resource_pointer` against the same response; never synthesize an id from a path.

## Revision and access modes

- `live_revision_guarded` is the current default. Exact queries (`pick_surface`,
  `inspect_object`, `inspect_rig`, `measure_geometry`, `capture_views`,
  `plan_next_view`, `compare_observations`) refuse after a revision change with
  `STALE_OBSERVATION`.
- `immutable_snapshot` freezes the camera and visible evaluated mesh geometry,
  instance metadata, materials and UV sets. `pick_surface` uses that sidecar after
  scene edits and reports `stale: true`; other geometry tools still require live
  mode. Oversized captures report `snapshot_geometry=false`, and exact queries then
  return `SNAPSHOT_GEOMETRY_UNAVAILABLE`.
  Use `live_if_unchanged` and do not claim byte-identical snapshots.
- `access_mode` in an observation argument is required by the strict schema; use
  `live_if_unchanged` unless the user explicitly asks for immutable access.

## Images and channels

- `rgb` and `object_id` are produced natively.
- `depth`, `geometric_normal`, `shading_normal` and `uv` are conditional or
  metadata-only; they are not silently substituted.
- Requested channels that are not produced appear in `missing_channels`; with
  `allow_partial=false` the call returns `CHANNEL_UNAVAILABLE`.
- `object_id` is a categorical Workbench render, not a lit RGB image.
- Image content is the proof of delivery. A registry path is not.

## Pixels

- Convention: `top_left_pixel_edges_xy`.
- `source_pixels` address the source raster; valid pick range is
  `0 <= x < width`, `0 <= y < height`.
- `display_pixels` is supported for recorded translation-only transforms; crop and
  pick require the matching transform id. Resize, padding, rotation and non-`none`
  resampling are not implemented.
- Crops must stay inside the valid raster; padding and out-of-bounds points return
  `OUT_OF_BOUNDS`, never a clamped result.
- Never convert OS/UI coordinates silently; convert to source pixels explicitly.

## Camera and geometry

- Perspective intrinsics use `fx = width * lens / sensor_width` (and the
  sensor-fit variant); orthographic uses the fit-specific frame.
- `world_to_camera`, `camera_to_world` and `projection_matrix` are stored per
  observation.
- `pick_surface` uses the saved camera and evaluated depsgraph instances. It returns
  the object and instance/persistent id, polygon/triangle index, the triangle's vertices and
  corner loops (`triangle_loops`), barycentrics, source-face mapping status, material, UV sets
  and UV/UDIM when available. The UV is the corner UVs of that triangle at those barycentrics
  (the renderer's tessellation), so it is correct across UV seams and on n-gons.
  `selected_objects_only` still reports what hides the target in `occluders`.
- Source-face mapping is `exact` only when the evaluated mesh has no modifiers or
  shape keys; otherwise it is explicitly `unavailable`. Seams and UV-overlap impact
  are not implemented.

## Registry rules

- Every returned observation/artifact/transform id must resolve inside the same
  response.
- Artifacts cover source/delivered images and channel raw/preview assets. Transforms
  bind a source artifact to a delivered artifact for the same observation/image.
- `image_artifact_id` must belong to the observation in the request; otherwise the
  call is `INVALID_INPUT`.
- If an id is unknown or its file is missing, the tool returns
  `ARTIFACT_UNAVAILABLE`; re-observe instead of guessing.

## Known limits

- `current_viewport` and `direction_world` are not implemented.
- Display-pixel crop/pick, resampling other than `none`, and inverse display
  transforms are pending.
- `inspect_object` returns authored and evaluated data together; component ids are
  echoed, not resolved.
- `measure_geometry` implements distance and intersection only.
- `validate_task_result` checks evidence presence, not artistic quality.
- Node-tree, animation/action and deformation-quality inspection are not native
  tools yet; use read-only scripts and label the result as script-inspected.
