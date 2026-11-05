# Post-S2 implementation sequence (2026-11-04)

Status: phases A / 0.4.85, B / 0.4.86, C / 0.4.87 and D/E / 0.4.88 qualified.
Independent architecture gate completed against 3bb1ec8.
The owner handles normal-profile activation separately. Preserve all active foreign
Blender/MCP/Comfy sessions and the untracked agent-slots proposal.

## Boundaries and gates

- Work only on the canonical Blender-AI-Bridge runtime. Observer, RigStudio,
  research snapshots and experimental runtimes remain separate.
- Implement and independently review one runtime phase at a time. Update schemas,
  skill, canonical docs and version metadata with each behavior/API change.
- All temporary native tests use isolated profiles, factory startup, disabled
  autoexec, Python exit code 1, and owned Popen/drainer cleanup. Headless commands
  include --background. A separate minimized GUI host may be used when real app
  timers, undo/redo or viewport operators require its event loop; it uses only a
  private synthetic test scene and never controls a foreign window/session.
- Run heavy native GPU tests sequentially under coordinator-issued test windows.
- Publish no public release and change no loaded normal-profile addon/session.
- Owner decision: recovery requires verifiable technical evidence of completion.
  Human attestation alone is insufficient; agents cannot manufacture confirmation.

## A. Legacy correctness and measured latency

1. Reject cancelled/non-FINISHED legacy final/OpenGL renders with useful errors;
   never accept a prior output or remove an unowned colliding file.
2. Optimize selected/default discovery while preserving fresh-record recovery,
   auth/instance checks, ambiguity semantics and bounded cache lifecycle.
3. Profile revision hashing on two reproducible 85k-vertex fixtures. Promote at
   most two measured candidates only with exact baseline hash parity and bounded
   memory/sampling. Saved/live Neiri scene timing remains a separate owner gate.
4. Review complete phase diff; portable, native CPU parity and isolated proxy gates.

## B. Shared GPU admission across participating projects

- Keep family FIFO. Its head competes for a common explicitly configured persistent
  scheduler root outside candidate/slot roots; no personal path in defaults.
- Use a short transaction OS lock and bounded durable ledger, not a new daemon.
- Persist running before grant. Timeout/disconnect/coordinator loss never frees an
  active ticket. Release needs authenticated worker completion after restoration,
  retained Popen exit, or verified recovery evidence.
- Establish worker lifecycle proof before ready/grant. No PID adoption/signals.
- Do not hold family/transaction mutex during render, network wait or whole-file IO.
- Cover each known render/capture/background/Comfy route explicitly; reject an
  unsupported route in shared mode instead of allowing a hidden GPU bypass.
- Test two independent coordinator processes and two isolated native hosts,
  FIFO/cancel/timeout/crash/restart/corrupt ledger and true non-overlap.

Qualification on 2026-11-05: 218 portable tests ran: 216 passed and 2 were skipped;
independent runtime and integrated reviews passed. The isolated two-host native MCP
run completed 24 + 8 views and a queued peer after coordinator loss, with queued
cancellation, 45 orphan contention samples and no overlapping blocking tickets.
All owned processes/lifetimes and test threads closed. Native ZIP SHA-256:
30a71048e425361cdd39f92bbc2dc673e8ea7f607c88af1efa48525c98da888d.
Final documentation-only packaging may reuse this evidence only by exact equality
of all 83 runtime files. Synthetic fixtures and signed ledger observations do not
prove exclusion of foreign applications or live-scene performance. Normal-profile
activation remains an owner action.

## C. S3 live write leases and trusted principals

Owner decision: live write leases are mandatory by default. Legacy clients without
lease support receive LEASE_REQUIRED; do not silently preserve unguarded writes.

- Separate cooperative S1 client labels from server-validated capabilities/roles.
  Owner grants credentials through trusted local control; readonly clients cannot
  gain write rights through a supplied name, key, flag or readOnlyHint.
- Use an explicit trusted effect descriptor, default deny for unknown tools.
  Include transient scene writes, external writes, raw Python and async effects.
- Guard the actual main-thread execution and the HTTP fast paths. Reader raw
  Python is always denied. Existing fully trusted admin transport is documented.
- One host-wide lease bound to scene identity/epoch, principal, secret token,
  generation, monotonic deadline and in-flight operations. Expiry/release blocks
  new writes but does not hand off while prior work is still running.
- Renewal works without bpy on the control path. Recheck queued calls at start.
- Revisions and load/undo/redo epochs detect tested conflicts; retain honest
  limitations of bounded hashes, shared datablocks and arbitrary Python scope.
- Native acceptance covers reader/writer/cross-principal denial, stale queued
  leases, expiry during work, manual bone edits, undo/load and shared datablocks.

Qualification on 2026-11-05: 271 core portable tests ran: 269 passed and 2
were skipped; 15 additional conformance-harness tests passed. Independent runtime reviews passed.
The private synthetic GUI/MCP acceptance passed 17/17 cases, including real
undo/redo/load, revision conflicts, lease draining and fast renewal during render.
Both OpenGL captures produced 256x256 PNGs and restored viewport state exactly.
The separate contract gate passed 16/16 checks with 12 schemas matching and
7 of 12 contract tools exercised live; the remaining 5 were not exercised live.
All owned test processes and lifetimes closed. ZIP SHA-256:
1e16d2a82800d8bace4430c90fe55cc8dfe3d474640b417a0a26e95d3df85be4.
All 90 runtime files match source and the isolated installed addon. Known-secret
scans passed for captured output; this is not a claim of universal secret detection.
Normal-profile activation and genuine owner acceptance remain separate.

## D. Evidence-based recovery

- Preview exact signed record/artifact IDs, hashes, dependencies and evidence.
  Apply requires owner capability plus unchanged preview digest; replay is stable.
- Keep original records/artifacts and a signed resolution receipt. Resolution
  does not claim successful completion, cancellation or result quality.
- Accept only verified completion/retained exit/new lifecycle protocol or another
  independently validated evidence type. Legacy unknown without evidence stays
  blocked. No force-confirm route, journal hand-editing or automatic artifact loss.

Qualification on 2026-11-05: the explicit 28-module portable gate ran 353 tests:
351 passed, 2 were skipped, with no failures or errors; all 12 contract schemas
matched. The private synthetic native recovery gate passed 4/4 cases, including
authenticated task completion while its worker remained alive, original owner exit
with retained wait/EOF and same-file lifetime evidence, stale dependency CAS
rejection, signed retained receipts and exact replay. Positive native coverage is
only gpu_task/gpu_owner; all seven missing-record previews were nonmutating.
Other positive adapter chains have portable coverage, not all-seven native proof.
The actual delegated child was fully waited/drained/retired before the independent
legacy preview footprint; unsupported old legacy evidence remained refused.
Original journals/artifacts were retained. Known live control-lock bytes were
excluded from hashing with explicit identity/metadata checks; this is not byte
immutability evidence for those locks. Independent runtime, wire-format and
integrated reviews passed.

## E. Publication preparation

- Correct stale release/tool-count statements and supported-scope documentation.
- Add explicit portable and sequential native check runners; exclude research and
  Blender-only modules from accidental ordinary unittest discovery.
- Validate schema/skill/docs/version consistency, build and isolated installation.
- Define 0.5/1.0 release criteria against recorded evidence; distinguish prepared,
  native-verified and activated. Public publishing requires a separate owner task.

Qualification on 2026-11-05: the final 0.4.88 ZIP was built, officially validated
and installed into an isolated profile; all 91 runtime files and 17 bundled
documents matched source, ZIP and installed copy. The actual serial public runner
passed S3 (17/17), recovery (4/4), and conformance (12 schemas, exact 7 live contract
tools, 16/16 checks). Viewport PNG headers/dimensions/CRC/SHA and exact state
restoration were checked; this does not establish artistic quality. All original
owned processes, readers, lifetimes, monitors and fixtures closed. Source/package
guards were unchanged; known-secret checks were scoped to captured own credentials.
Skill and documentation checks passed. Final ZIP SHA-256:
aec0e07963ff14dff59de274bc6425fd78913b0bf5bafc027566a2128acc803b.
The unbundled status in this plan was updated only after the closed native run.
Failed/superseded evidence remains retained and is not reclassified as successful.
Canonical local evidence: .studio-cache/recovery-088-qualification/release.json;
retained artifacts: .studio-cache/post-s2-artifacts.json. Normal-profile activation,
production-scene performance, live Comfy workflows, physical exclusion of foreign
GPU work and public publication remain separate owner gates.
