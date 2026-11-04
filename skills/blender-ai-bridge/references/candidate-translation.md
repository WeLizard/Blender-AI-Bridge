# Typed candidate translation

Use the four legacy translation tools, discovered through tools/list. This workflow
does not grant new execution authority to Observer or require a new MCP server.

1. `candidate_inspect` returns eligibility, exact supported-state hash and an opaque
   source token. Respect `UNSUPPORTED`; do not repair the author's scene to bypass
   the domain check. Choose a dedicated persistent absolute directory in the addon's
   Candidate storage directory preference (saved separately from userpref.blend).
   There is no preset path or drive requirement. Host environment variable
   `BLENDER_AI_BRIDGE_CANDIDATE_ROOT` explicitly overrides it, including invalid
   empty/relative values which refuse. A stdio-process variable does not configure
   an already-running Blender. Finish jobs before changing storage, then restart;
   `CONFIG_CHANGED_RESTART_REQUIRED` means the session retains the previous journal.
   Never switch roots to evade unresolved work; there is no automatic migration.
2. `candidate_translate` takes that token, one eligible target name, finite
   `delta_xyz`, and a stable `operation_key`. It changes only a child snapshot.
   Never submit raw Python, shell text, worker paths or a new key to evade refusal.
3. Poll `candidate_status(job_id)`. Execution state and verification verdict differ.
   Report numeric before/after location, AABB, geometry/protected-state criteria and
   hashes. A success boolean or process exit alone is not verified evidence.
4. Use `candidate_accept` only for the intended NEW absolute `.blend` destination,
   passing the exact `expected_result_sha256` and stable acceptance operation key.
   Existing output/source/job paths are refused. Acceptance never opens/merges the
   file or saves the live source. Explain the resulting path and hash to the owner.

Stale source and source-epoch changes are refusals; do not silently inspect again
and rebind an old job. After reload/restart old outcomes remain inspectable, but
`RESTART_REQUIRES_REVALIDATION` forbids acceptance. Unknown process/publication
ownership is not permission to retry, kill a PID or overwrite an output. Durable
same-key replay is separate from the proxy's bounded call-status cache.

Only plain local single-user unparented meshes are supported; material/UV/rig/
modifier/driver/shape-key/linked/custom data is rejected. Translation arithmetic is
defined at Blender float32 storage precision; requested and actual deltas can
differ slightly. Numeric proof does not certify visual quality or complex assets.
The worker is a separate process with autoexec disabled, not an OS sandbox against
trusted local Python. Full measured-domain and publication boundaries are in the
bundled `docs/CANDIDATE_TRANSLATION.md`.

## Discovering and cancelling jobs (when listed by tools/list)

`candidate_list` accepts optional `limit` (1–50, default 20) and `after_job_id`
(default empty). Continue with `next_after_job_id`; results are ordered by ID,
not creation time. They are authenticated historical receipts, not reverified
results or a consistent snapshot. Use `candidate_status` before making a claim
about completion. Listing does not recover, stop or restart work.

`candidate_cancel(job_id)` requests stop of this Host's owned running child.
Poll `candidate_status` until settled. `cancelling` is not `cancelled`; a timeout
or sent signal is not proof of exit. Never issue OS kill commands against the
stored PID or switch storage to hide an unresolved job. No path/script/PID
arguments and no new operation key are needed for cancellation.

Cancellation is idempotent by job ID. If work already completed, the result is
`already_finished`, not a rollback. If cancel wins, the final state is `cancelled`
and verdict `not_verified`; retained files are diagnostic artifacts, not approved
assets. Do not try `candidate_accept` or a new translation key to bypass it.
An old `cancelling` receipt without process ownership becomes `interrupted` and
blocks heavy work. This is unresolved, not successful cancellation. Publication
cannot be cancelled and existing outputs are never removed.

These controls are extension capabilities: do not assume an older 0.4.82 server
has them without discovery. Detailed state/limit/native qualification rules are
in the bundled `docs/CANDIDATE_JOB_CONTROL.md`.
