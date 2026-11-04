# Typed candidate translation — legacy Bridge 0.4.82

Four extension tools run one bounded operation in a separate copy. They belong to
the legacy addon, independently of Observer. No new server, remote backend, user
Python argument, live merge or source-file overwrite is introduced.

## Configure persistent storage

Choose **Candidate storage directory** in the addon's preferences. It must be a
persistent absolute directory on the current OS; there is no preset path, drive
restriction or inferred filesystem default. For this owner's Windows installation
an example is `F:\Blender-AI-Bridge-Data\candidates`; other users choose their own.

The setting saves immediately in the addon-owned `blender_ai_bridge_candidates.json`
inside Blender's `bpy.utils.user_resource("CONFIG")` directory. This small versioned
JSON is independent of `userpref.blend`: no read/save of Blender user preferences
or activation of unrelated addons is needed. Corrupt/unknown JSON is reported as
`CONFIG_INVALID` and never silently overwritten; preserve and repair the named file.

For automation, `BLENDER_AI_BRIDGE_CANDIDATE_ROOT` in the **Blender host** environment
overrides the saved setting. An explicitly empty/relative override refuses with
`CONFIG_REQUIRED` instead of falling back. A variable in the stdio MCP process does
not propagate into an already-running Blender. Without either configuration,
translation/status/accept return `CONFIG_REQUIRED`.

The first successful store opening pins its directory for the Blender session.
Finish all jobs before changing folders, then restart Blender. New calls refuse
`CONFIG_CHANGED_RESTART_REQUIRED` after a change while timers, shutdown and admission
continue servicing the original journal. The preference setter refuses changes
while workers or unresolved records exist in the pinned or previous configured
folder, including before any store opens in the session. No jobs, history or keys
are migrated. Explicit environment overrides are trusted automation configuration,
not a global registry of every historical root; do not use them to hide old work.

Use a dedicated directory with no unrelated subdirectories. Snapshots, logs and
child `TEMP`/`TMP`/`TMPDIR` live under each job (including its `tmp` subdirectory).
The addon changes no global environment variables. Tests use separate ignored roots.
Do not use temporary system storage for production candidate records.

Records, operation reservations, snapshots, bounded logs and result files survive
addon reload. Local `.journal-key` and per-job signing keys detect record/report
changes within this workflow; keep that directory private. This is not an OS
sandbox against trusted local Python or someone able to read and rewrite keys.

## Workflow and exact tool IDs

1. `candidate_inspect({})` checks eligibility and returns an opaque `source_token`,
   `supported_state_version`, exact measured-state hash and eligible target names.
2. `candidate_translate({source_token, target, delta_xyz, operation_key})` copies
   even an unsaved document, reserves a durable operation key, and starts a fixed
   child worker. `delta_xyz` contains three finite numbers, each within ±1,000,000.
   No tool accepts a command, script, expression, path to a worker or unknown field.
3. `candidate_status({job_id})` reports execution `state` separately from the
   verification `verdict`, numeric before/after measurements, exact hashes and
   owned artifact directory. Poll the same job; do not start another mutation to
   guess whether an earlier request completed.
4. `candidate_accept({job_id, expected_result_sha256, output_path, operation_key})`
   publishes a NEW verified `.blend` at an absolute owner-selected path. The output
   parent must exist. Source, snapshot and job-root paths are refused. Existing
   destinations are never overwritten. Acceptance does not open, save or merge
   anything into the live document.

The operation key is part of each typed request, independently of the proxy's
short-lived request `_meta` retry cache. Same key and same payload return the
recorded job/outcome; a different payload returns `CONFLICT`, including after
reload. Do not change keys to evade a refusal or unknown outcome.

## Supported state v1

This is an explicit domain, not a hash of every RNA property: one scene, one view
layer, Object mode, 1–16 local native mesh objects, one mesh user per object,
nonempty meshes, at most 20,000 vertices per mesh, at most 80,000 measured geometry
elements overall, and at most 16 MiB of canonical measured state. Snapshot and
candidate files are bounded to 512 MiB. All allowed geometry/topology values are
read; there is no sampling or decimal rounding in the source fingerprint.

Parents/children, modifiers, constraints, actions/drivers, shape keys, shared mesh,
linked/override/asset data, vertex groups, instancing, rigid bodies, materials, UV
maps, colors, custom normals, custom properties, unsupported attributes and external
assets are refused with `UNSUPPORTED`. The first slice is intentionally for plain
native meshes. Builtin position/topology/selection/sharp/normal arrays are explicitly
measured, including native UV-selection flags that can remain after UV-map removal.
Collections and their membership/hide flags, local geometry, topology/loop indices,
object transforms/flags/selection, units, frame and active view-layer state are
protected. Non-target objects must match exactly. This is numeric translation
evidence, not render/material or artistic acceptance.

An absent sequencer and Blender 5.2's allocated but empty sequencer are explicitly
normalized to `sequencer: empty`. The allocated form must have no strips/active
strip/meta editing/custom properties and either no channels or the proven native
129 default channels (`Channel 0` through `Channel 128`, unmuted/unlocked). Nonempty
or nondefault channel state is unsupported. This semantic normalization is not a
claim to preserve allocation pointers or hash all Blender memory.

The two native empty runtime image buffers (`Render Result`/`RENDER_RESULT` and
`Viewer Node`/`COMPOSITING`, source `VIEWER`) are likewise normalized as empty.
They must have no data, external filepath, packed payload, library/override or
custom properties. Pixel access is never used to materialize them. Any real image
asset, unknown buffer or nonempty buffer is unsupported.

Only target location changes. Each component's operation is defined as
`float32(source_location[i] + delta_xyz[i])`, matching assignment to Blender's
native float32 property. The verifier derives that expected quantization itself;
observed stored values remain exact. Reports include requested and actual delta,
before/after location and world AABB, counts and full world-vertex hash. Fractional
requested displacement may differ slightly from the actual representable delta.

## Verification and publication boundaries

The main thread refuses custom save handlers before creating a copy, requires
`FINISHED` and a newly written snapshot, and rechecks exact live state, filepath,
dirty flag and document epoch afterward. A failed copy never starts a worker.
The fixed worker opens only its authenticated snapshot with autoexec disabled,
checks the original manifest, performs the typed operation, saves its candidate,
reopens it, and measures the persisted state. The pure independent verifier derives
the expected result from the pinned original manifest and typed delta; it does
not trust the worker's success flag. The host verifies result authentication,
nonce/config/snapshot identity, candidate bytes and measurement again.

Load/register/unregister invalidate source identity. Same filename is not document
identity. After restart a job remains readable, but acceptance returns
`RESTART_REQUIRES_REVALIDATION`; there is no automatic rebind or rerun. A changed
source returns `STALE_SOURCE`, including changes to another protected mesh.

Candidate and legacy render/export use mutual host admission, including persistent
unattached/unresolved jobs. This is a local host admission guard, not a distributed
coordinator or Blender-wide OS lock. Only an owned `Popen` can be stopped; timeouts
terminate/wait/kill/reap it and drain a log capped at 1 MiB. Lost ownership produces
an explicit interrupted/unresolved job and blocks new heavy work.
Legacy render/export receipts alone do not prove child exit: an unattached job
remains `running_unattached` and cannot be cancelled through a lost handle. An
owned live child holds admission even if its stored status is terminal. Admission
is released only after confirmed exit; a failed bounded stop keeps it blocked.

Execution states are `preparing`, `running`, `verified`, `rejected`, `failed`,
`interrupted`, `publishing`, `accepted`; verification verdict is separate. A worker
exit code alone, absent result, mismatched hash or forged JSON cannot produce
verified status. Invalid evidence and stale/colliding outputs leave the job
inspectable.

Acceptance revalidates result and file hashes, copies bytes to an adjacent owned
stage, verifies them, writes durable publication intent and checks the source
immediately before exclusive `os.link(stage, destination)`. Unsupported filesystems
fail; there is no overwrite fallback. After an interrupted publication, an existing
intent and matching output bytes can be reconciled without republishing.
An intent already marked `accepted` also completes a still-`publishing` translation
record after an interrupted final journal write, without creating another link.
Missing or different bytes remain explicit unknown/refused outcomes. This is not a universal
exactly-once or crash-proof filesystem transaction guarantee.

## Validation commands

```powershell
python -m unittest discover -s tests -p test_candidate_tasks.py -v
python tests/docs_check.py
python tests/skill_check.py
# Isolated factory fixture only, with explicit ignored F: candidate/discovery/log roots:
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/candidate_blender.py
```

Native fixtures create their own meshes and children. They never use an existing
authoring Blender, install/reload the owner's addon, or open a production file.
The twelve Agent Eyes schemas stay unchanged. Observer's version and read-only
runtime are unchanged. See [development checks](DEVELOPMENT.md) and the truthful
[qualification board](KNOWN_GAPS.md) for completed checks and remaining limits.
