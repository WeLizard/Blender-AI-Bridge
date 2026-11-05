# Managed agent slots (S2, 0.4.84)

S2 creates independent background Blender processes from a full scene copy. The
coordinator, source document, and foreign Blender sessions are never replaced or
reloaded. `gui` currently accepts only `false`. This is a managed tool subset,
not arbitrary Python execution or an OS filesystem sandbox.

## Configuration and first workflow

Choose **Slot storage directory** in add-on preferences, or set
`BLENDER_AI_BRIDGE_SLOT_ROOT` to a native absolute persistent directory. Presence
of the environment variable wins, including an empty value (which refuses with
`CONFIG_REQUIRED`). Slot storage and candidate storage must not overlap in either
direction. The separate `blender_ai_bridge_slots.json` stores portable settings;
it does not edit userpref.blend. A retained non-inherited OS lock permits one live coordinator per storage root.
A second host refuses before changing journals; process exit releases only that
OS lock, never proof that old children stopped. Storage is pinned until restart and unresolved
slots, tasks, and retained copy bundles prevent a configuration switch.

Use a stable proxy `--client-key` for cooperative owner identity and durable retry
namespaces. Client keys and labels are descriptive within shared bearer trust;
they are not independent authentication or a replacement for the internal random
child control capability.

1. `save_scene_copy({operation_key, ttl_minutes: 30})` returns an opaque `copy_id`
   and `source: "copy:<id>"`. The artifact is a **full_scene_bundle**: a `.blend`
   plus hashed frozen image files, rather than a promised standalone portable file.
2. `slot_open({source: "copy:<id>", label, ttl_minutes: 30, gui: false,
   operation_key})` returns a `starting` slot. `source: "live"` creates an implicit
   bundle; a trusted absolute `.blend` can also be copied without loading it into
   the coordinator. Poll `slot_list({limit, cursor})` until `ready`.
3. `bridge_select_instance({instance_id})` selects the child through the existing
   MCP proxy. `bridge_list_instances` includes `slot_of`,
   `slot_owner_client_key`, and `expires_at`.
4. Edit the copy with `slot_transform`, `slot_set_pose`, `slot_set_shape_keys`,
   and `slot_set_visibility`; inspect it with `slot_measure` or the explicit
   supported inspection tools. Schemas returned by `tools/list` are authoritative.
5. Submit `render_views`, poll `slot_job_status`, and retrieve returned private
   image paths and hashes. `slot_job_cancel` and `slot_job_cleanup` are explicit.
6. `slot_publish({objects: [name], output_path: absolute_new_blend,
   operation_key})`, or `collection` instead of `objects`, publishes an appendable
   datablock library with dependencies. It is not a complete scene document or a
   merge into the live document. Existing destinations and the original source
   path are refused. Repeating the same key checks the existing receipt and hash.
7. Select the coordinator and use `slot_close({slot_id, cleanup: false,
   operation_key})`. Poll closure before changing storage. `cleanup: true` removes
   only that private workspace after process exit, log drainage, and publication
   completion. Published outputs are retained. `cleanup_scene_copy({copy_id})`
   removes a bundle only after all referencing slots have settled; its receipt
   remains. Copy references are reserved before preparation IO; concurrent cleanup
   cannot erase a preparing source. Filesystem cleanup runs outside the shared
   control lock, and workspace cleanup uses a bounded retained worker. Admission
   and root ownership remain held until those consumers finish. Expired copies cannot open new slots and are retained until cleanup.

Open/close/publish operation keys are scoped by client and kind. Reusing a key
with a different canonical payload returns `OPERATION_CONFLICT`; a failed
admission also has a durable failure receipt. Never retry a changed operation
under its original key. `slot_heartbeat({slot_id, ttl_minutes})` extends a live
slot's TTL; heartbeat and close require the cooperative creator key.

## Supported scene data and image ownership

Native local meshes, armatures, shape keys, material nodes, and animation datablocks are
preserved. Opening a copy reevaluates animation and drivers at its saved frame.

`slot_set_pose` and `slot_set_shape_keys` validate the complete requested write set against RNA
paths and component indices before writing. A driver or assigned Action/NLA curve on a requested
channel blocks the whole batch regardless of mute state or frame; unrelated channels and drivers
or constraints on other bones do not. Ambiguous action slots/channelbags, unknown NLA layouts and
tweak mode fail closed. Active pose constraints on an edited bone remain blocked.

Quaternion mode conversion checks all affected rotation channels. Rollback is limited to requested
channels: pose tracks attempted writes, while shape-key writes restore the saved requested values;
the tools do not mute animation, disable constraints, or add a raw-Python route. Visibility writes
and render visibility separately refuse relevant animated or driven channels.

Ordinary local FILE images are copied into bounded private resources with
before/after size, timestamp, and SHA-256 checks. The child remaps only its own
image datablocks, reloads the frozen files, packs them, validates dependencies,
and saves its own `working.blend` before becoming ready. Live image paths and
packing remain unchanged. Packed/generated images are supported when their pixel buffers are clean. Any
unsaved dirty asset image buffer (FILE, packed, or generated) refuses with
`UNSUPPORTED_DIRTY_IMAGE` before snapshot writes; the bridge never autosaves or
packs the live image to hide that refusal. Linked
libraries, tiled/sequence/movie images, missing images, external fonts, movie
clips, sounds, volumes, sequencers, and external/simulation caches are refused
with a dependency explanation. Custom provider/add-on evaluation is not promised.
Custom save handlers are refused before a live copy is made.

The default limit is four reserved/starting/ready/closing processes. Available
RAM must be measurable and exceed the configured per-slot reservation plus a
safety margin. This is a soft admission heuristic, not an operating-system RAM
limit. Image count/byte limits and reservations are configurable in the owned JSON;
no machine drive letters or GPU model are runtime requirements.

## Rendering and cancellation

`render_views` accepts 1–24 views. A view selects an existing `camera` or a typed
`generated_camera` with projection, target, direction, and exactly its orthographic
scale or focal length. Direction is the displacement from camera to target; its
length selects camera distance. Per-view `hide_render` is an object-name/boolean
map. Common fields select dimensions, samples, engine (`BLENDER_EEVEE` or `CYCLES`),
and lighting (`scene` or temporary `studio`). Dimensions are 16–2048, samples 1–128,
and the batch is bounded by total pixels. Validation freezes cameras/visibility
before admission. The authenticated control transport is bounded at 4 MiB; an
oversized frozen specification refuses with `RENDER_SPEC_TOO_LARGE` before task
reservation or rendering, including Unicode escaping in the byte estimate.
Existing settings, visibility, frame, camera, compositor and
sequencer flags restore in `finally`; temporary lights/cameras/images are removed.

There is one pending/running task per slot. The parent owns the signed task
journal and a single FIFO GPU authority for its whole managed family. Direct
legacy synchronous render/capture calls use the same queue. CPU edits and publish
are refused while that slot has a frozen task; direct GPU calls cannot overtake
its own pending batch. This does not control foreign applications, manual UI
operations, or work submitted by older unrelated runtimes.

`slot_job_status` and `slot_job_cancel` use an authenticated HTTP fast path and do
not wait for Blender's main-thread execution queue. Cancelling queued work removes
its ticket. Cancelling running work reports `cancelling`; the current synchronous
view finishes, then the batch restores state and settles before releasing GPU
admission. No global Comfy interrupt is sent. Partial cancelled output is not
reported as a completed batch. A contact-sheet manifest maps cells to the frozen
camera descriptors and view images, with dimensions and hashes. Cleanup requires
a terminal task and retains its journal receipt.

## Managed-family boundary and failure handling

From the first reserved slot until the last confirmed reap and GPU release, both
coordinator and children use an explicit audited tool whitelist. Unknown tools
are denied before their function runs. Raw Python (including `read_only=true`),
Comfy/CV submissions, asynchronous render/export/candidate children, add-on
activation, deferred document opens/restores, unverified asset loads, and nested
slots are unavailable. Health reports the managed capability subset. Entering
managed mode refuses known pending/queued/uncertain prior bridge jobs. Known own
uncertain Comfy submissions remain blockers even when the endpoint becomes
unreachable; an unavailable endpoint with no known own unresolved work is only
reported as external/not-managed, never as proof that the whole GPU is idle.

TTL/reaping runs on a parent control thread that never accesses bpy, including
while the parent's main thread is rendering. It stops only retained owned Popen
handles, confirms exit, drains their logs, and then releases admission. Lost
control makes each child watchdog exit only itself. A crash affects its own slot;
other slots and the source remain available. An HTTP timeout or cancellation
request is not evidence that work stopped. Lost Popen ownership after restart
becomes `ownership_unknown`; stored PIDs are never adopted, killed, or used as
proof of safe cleanup. An unattached prior slot/task blocks new GPU tickets and
render grants. Its status remains inspectable; cancellation cannot relabel it as
stopped and cleanup cannot remove its artifacts without retained ownership. The restarted host restores this fail-closed policy before
serving GPU/raw calls. Artifacts and signed receipts remain available for review.

## Validation

`python tests/test_agent_slots.py` covers real threaded GPU control/authentication,
FIFO/idempotency, signed journals, configuration in both directions, interprocess root ownership, slow-cleanup TTL
progress, pre-IO copy references, restart policy, publication
crash-gap integrity, and the HTTP-thread configuration boundary.
`python tests/run_agent_slots_native.py tests/agent_slots_blender.py` verifies four
actual children, source/peer isolation, publication, two-slot FIFO render tasks,
fast cancellation/status, 18-view sheets, and confirmed cleanup.
`tests/slot_lifecycle_blender.py` covers frozen FILE images, TTL during an actual
parent render, crash isolation, watchdog self-exit, and copy-consumer cleanup.
The typed/render native scripts cover evaluated measures, animated-channel
refusals, pose rollback, mixed-camera pixels, and restoration after failure/cancel.
Every owned Blender command uses factory startup, background mode, disabled
autoexec, and Python exit code 1; the native runner asserts these flags.
