# Typed candidate translation

Use the four legacy extension tools, discovered through tools/list. This workflow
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
