# Post-S2 implementation sequence (2026-11-04)

Status: authorized by owner; independent architecture gate completed against 3bb1ec8.
The owner handles normal-profile activation separately. Preserve all active foreign
Blender/MCP/Comfy sessions and the untracked agent-slots proposal.

## Boundaries and gates

- Work only on the canonical Blender-AI-Bridge runtime. Observer, RigStudio,
  research snapshots and experimental runtimes remain separate.
- Implement and independently review one runtime phase at a time. Update schemas,
  skill, canonical docs and version metadata with each behavior/API change.
- All temporary native tests use isolated profiles, factory startup, background,
  disabled autoexec, Python exit code 1, and owned Popen/drainer cleanup.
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

## C. S3 live write leases and trusted principals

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

## D. Evidence-based recovery

- Preview exact signed record/artifact IDs, hashes, dependencies and evidence.
  Apply requires owner capability plus unchanged preview digest; replay is stable.
- Keep original records/artifacts and a signed resolution receipt. Resolution
  does not claim successful completion, cancellation or result quality.
- Accept only verified completion/retained exit/new lifecycle protocol or another
  independently validated evidence type. Legacy unknown without evidence stays
  blocked. No force-confirm route, journal hand-editing or automatic artifact loss.

## E. Publication preparation

- Correct stale release/tool-count statements and supported-scope documentation.
- Add explicit portable and sequential native check runners; exclude research and
  Blender-only modules from accidental ordinary unittest discovery.
- Validate schema/skill/docs/version consistency, build and isolated installation.
- Define 0.5/1.0 release criteria against recorded evidence; distinguish prepared,
  native-verified and activated. Public publishing requires a separate owner task.