# S3 authority and write leases (0.4.87)

Phase C separates descriptive client labels from authority. Each running Blender Bridge creates a per-launch authority with a host epoch and roles `reader`, `writer`, and `admin`. Client name, version, client key, tool annotations and `read_only` arguments do not grant permissions.

## Grant and configure a credential

While the Bridge is running, use the Blender sidebar actions **Grant Reader**, **Grant Writer**, or **Grant Admin**. **Revoke Principal Credential** revokes an issued principal. These actions are local UI operations on Blender's main thread; they are not MCP tools. A grant creates a new credential file exclusively at the chosen path. The JSON includes principal metadata and the fields the proxy requires:

```json
{
  "instance_id": "<bridge-instance-id>",
  "host_epoch": "<launch-epoch>",
  "credential": "<principal-id>.<secret>",
  "port": 8188
}
```

Set `BLENDER_AI_BRIDGE_CREDENTIAL_FILE` in the MCP proxy process to that file. The proxy binds the credential to the stated instance, host epoch and port. Without this variable, local discovery authenticates as the launch's admin principal; live mutations still require a lease. Explicit credential mode never falls back to admin discovery or another instance if that target is unavailable, stale, revoked or mismatched. Keep the file private and do not put its contents in prompts, logs or ordinary tool results. The per-launch credential is distinct from the Bridge's local discovery token.

The admin role can run opaque `execute_bpy_script`, `call_addon_operator`, and `rig_studio_command` operations, but each still needs the host write lease. This is application authorization, not an OS sandbox: admin code executes with Blender's process access. Grant admin only to trusted operators. `execute_bpy_script` with `read_only=true` is an inspection: it stays admin-only but needs no lease, so reading never waits on or loses a lease. The argument does not constrain the code; a change seen by the script's bounded diff fails the call with `READ_ONLY_SCRIPT_CHANGED_SCENE`. Some observation/UI tools have transient live effects and also require writer/admin authorization plus a lease.

## Public lease tools

The add-on exposes five S3 tools:

| Tool | Purpose |
|---|---|
| `observe_write_context` | Read current host, document, scene and revision identifiers. |
| `write_lease_acquire` | Acquire a lease for an explicit scene and expected revision. |
| `write_lease_renew` | Extend the caller's active lease. |
| `write_lease_release` | Close the caller's lease; in-flight work may still be draining. |
| `write_lease_status` | Read whether the host lease is free, active or draining. |

A host admits one live write lease at a time. Acquire checks the authenticated principal, role, host epoch, target scene and expected revision. The proxy generates the acquire nonce and holds the returned lease context privately; the HTTP handler delivers it over the private proxy channel, and the proxy consumes it instead of exposing it as normal MCP tool content. Caller-supplied reserved authority metadata is rejected.

Every declared live mutation is checked against the trusted effect manifest at HTTP admission and again immediately before the main-thread effect. Unknown tools are denied. The lease is bound to host, document, scene and revision; a stale revision or changed target fails before the effect. After an own write, successful or failed, revision tracking advances the lease's expected revision to the state the guard observed after the call (never to a revision the tool reports); the proxy receives the refreshed context after every leased call.

### Owner activity under a lease (0.4.96)

Depsgraph events outside an agent call are the owner's. Each event is classified: selection (a shading-only update of an object and its mesh), view, mode, frame, annotations and UI datablocks are benign; so are the geometry/transform tags Blender emits for the objects that enter or leave Edit Mode in that event. Other updates are content edits and enter a bounded owner change log keyed by datablock (`Object:Suit`, `Material:Carbon`); an undo/redo with co-editing on is an edit of unknown scope. At the next write the drift since the lease revision resolves as:

- only benign activity: the lease is rebased (`coedit_rebases`), with or without `live_coedit`;
- the owner edited a datablock this lease wrote, and its content digest (transform, mesh coordinates and material indices, read from the edit mesh in Edit Mode; material nodes and values; image evidence) differs from the one recorded after the agent's write: `LEASE_CONFLICT` naming the datablocks, also with `live_coedit`; release and acquire again after re-reading;
- other content edits or unknown scope: rebased with `live_coedit`, otherwise `STALE_OBSERVATION`.

Undo/redo without `live_coedit` and file loads still close the lease. `write_lease_status` reports `coedit_rebases`, `live_coedit` and `written_ids`.

## Conservative lifecycle and scope

Release, expiry, revocation and failed restoration close the current lease. They do not cancel or hand off an in-flight Blender call. Status stays `draining` until the trusted main-thread `finally` path records completion; uncertain cleanup closes the lease without claiming a successful revision. A conflicting acquire nonce or changed request is rejected rather than silently reinterpreted.

`open_recent_project` and `restore_checkpoint` are denied because these deferred document-replacement effects are not admitted by the current guard. S2 managed children use separate scoped credentials and typed allowlists; their private master/worker authority remains independent of the live host lease. A child credential cannot be used for raw Python or to inherit a parent host lease.

The authority controls only participating calls to this Bridge host. It is not an OS sandbox, a machine-wide write lock, or proof that an operator clicked through the Blender UI. Portable Phase C coverage passed 271 tests with 2 existing skips. Native evidence is recorded separately per archive and run; portable tests alone do not establish GUI interaction, normal-profile activation or external-client acceptance.

See [architecture](ARCHITECTURE.md), [development and release](DEVELOPMENT.md), and [known gaps](KNOWN_GAPS.md).


## Stage 5 P1 corrections (0.4.89 candidate)

For `observe_scene`, `capture_views`, `render_viewport` and `render_scene_image`, trusted-scene
no-effect preflights run after authentication, schema validation and managed/GPU admission, but
before full lease/revision-conflict admission. A known early rejection preserves the current lease
ID, deadline and expected revision; session/cache metadata may still be touched. These checks make
managed/GPU admission rejections precede the full lease-revision conflict for these four tools.
Authentication, schema validation and trusted effect guards remain in force.

With normal fallback enabled, the handler records and checks staleness before effects; a stale
failure after begin still closes/drains the lease. With fallback disabled, the early prefix
preserves `STALE_OBSERVATION` precedence over `CAPABILITY_UNAVAILABLE` and retains the lease on a
known no-effect rejection. Unknown runtime failures, partial effects and failed restoration
close/drain; expired or revoked leases are never renewed. Do not infer safe no-effect behavior
from a generic error code or equal bounded hashes.

For final rendering via `render_viewport`, this preflight applies only to `camera` or `current`
views without direction or framing presets. For `render_scene_image`, it applies to explicit
`CYCLES` or `auto` when the current engine is `CYCLES`. In either path, an enabled compositor with
an empty node group returns a clear preflight error. Fast viewport renders, a disabled compositor,
a compositor set to `None`, and unknown engines are not preempted.

On successful completion only, revision logging may reuse the exact standard post-revision receipt
when the current context is the canonical first view layer and its matching revision header is
present. Otherwise it uses the legacy hash fallback. Full pre/post fingerprints and update
notifications remain; there is no TTL or dirty-only cache, and scene sampling bounds are
unchanged.

These are 0.4.89 candidate behaviors with focused regressions in `tests/test_s3_preflight.py` and
`tests/test_revision_receipt.py`. Broad package/native qualification remains tied to the exact
final source, archive and run.

## Evidence-based recovery controls

`recovery_preview` and `recovery_apply` require the current validated **unscoped admin** principal and refuse managed-child local admin. They need no live-scene lease because their trusted effect target is recovery storage. This narrow exception does not extend raw/admin scripts or private child capabilities. The preview token carries an opaque canonical JSON string inside its signed envelope; copy it verbatim rather than rebuilding it from the public display snapshot. The preview performs existing-only reads and skips manager bootstrap and operation-audit writes; apply rechecks authority immediately before a type-specific metadata commit. A signed `resolved_retained` receipt preserves originals and never grants deletion, publication, process adoption or a force override. See [recovery evidence, compatibility and limits](RECOVERY.md).

Candidate source CAS relies on current-producer main-thread serialization and S3 principal ownership checks before refresh/cancel/accept. Independent host Authorities produce distinct principal IDs even with the same admin secret; shared journal access does not authorize foreign record mutation. This is not an exclusive filesystem-root lease or protection from nonparticipating/pre-S3 writers or trusted raw/OS edits.
