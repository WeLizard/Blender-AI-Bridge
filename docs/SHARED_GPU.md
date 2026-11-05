# Shared GPU admission (0.4.86)

## Scope and configuration

This is opt-in coordination for eligible synchronous GPU work submitted by participating Blender AI Bridge runtimes that use the same explicit persistent root. It is not an OS GPU lock and does not coordinate manual Blender UI activity, foreign applications, or nonparticipating Bridge processes.

The preference label is **Shared GPU storage directory**. Its persisted JSON file is blender_ai_bridge_gpu.json with exactly version and shared_gpu_root; the explicit environment override is BLENDER_AI_BRIDGE_SHARED_GPU_ROOT. The default root is empty, preserving existing family-only behavior. An explicitly present but empty environment override, malformed config, changed/unreachable/invalid root, or overlap with candidate/slot storage fails closed. There is no fallback to uncoordinated execution. Restart the Bridge process after changing the root; an armed process lifetime pins its root.

For overlapping coordination, every participating runtime must use the same persistent root and compatible Bridge code. A configured runtime installs a worker_admission guard: raw or unintegrated asynchronous, legacy timer, ComfyUI, and CV submission routes are refused before handler effects. No foreign queue is interrupted.

## Admission and execution

The family FIFO publishes a head offer after reconciling epoch, generation, nonce and registered active owner. Duplicate publication returns the pending ticket. An offer is not permission to execute. The actual worker must first win durable activation under its own already-armed process lifetime owner, then synchronously enter the trusted GPU function. Duplicate activation, already-running work, or a lost activation response must not call the function again. The worker records completion directly after the function and restoration finish; a parent HTTP response or artifact validation is not the completion proof. Cancellation and grant can interleave: cancellation advances the slot job generation and withdraws its durable queued/offered ticket; a delayed grant must re-read and compare the generation, owner and state before reconciling, so a cancelled job cannot be revived into running. Cancellation of already running work only records a request; it does not release shared admission before the worker returns.

Terminal task transitions write a signed archive receipt before removing the live ledger entry. If the receipt write commits but the later ledger commit is lost, exact read-only identity lookup honors the matching receipt and reports the terminal state without repairing or writing the ledger; stale ledger state cannot revive the task. Focused tests inject this failure window for cancel and finish.

The process owner retains its exact lifetime handle through add-on disable/re-enable. Recovery does not adopt a PID, send signals, or infer exit from PID checks. An exact armed lifetime-file identity plus technical proof is required where that retirement path applies. Reconfiguration requires process restart.

## Prior work and recovery

Before shared readiness/offer/activation, bounded inventories identify original owned legacy render, candidate, and Comfy work and publish concrete blockers. Known blockers persist across coordinator death, empty/missing journals and lifetime exit until their original retained wait/drainer, verified terminal candidate receipt, or exact owned Comfy terminal history proves completion. Existing live original handles override terminal text. Unknown prompt IDs or unattached legacy work without technical evidence remain blocked.

If inventory is incomplete or malformed, that participant receives GPU_PRIOR_INVENTORY_INCOMPLETE and remains locally join_failed; it must not invent a synthetic global task or claim a machine-wide scan. Other participating runtimes remain governed by actually published identified blockers. Terminal evidence is retained; no PID-based deletion or automatic history garbage collection exists.

## Limits and status

- Pending records: 128; owners: 128; signed ledger: 1 MiB; individual record: 4 KiB; archive: 10,000 records.
- Archive capacity exhaustion reports SCHEDULER_ARCHIVE_FULL; queue and owner capacity use GPU_QUEUE_FULL and GPU_OWNER_CAPACITY. Records are not automatically pruned. No automatic GC or force override.
- Global coordination is separate from each family's existing FIFO mutex. Local ping/status/cancel and TTL-family handling remain available during global I/O.
- Shared mode is implemented for the reviewed synchronous routes. Raw Python, unintegrated async descendants, Comfy/CV submits and foreign queues are not admitted into the shared scheduler.
- Portable Phase B coverage: 218 tests, 0 failures/errors, 2 existing skips, including deterministic cancel/grant interleaving and archive-first receipt recovery. This is not sufficient by itself for native acceptance.
- The shared GPU scheduler remains independent of per-launch principal authentication and host write leases; see [S3 authority](S3_AUTHORITY.md).

## Scoped native acceptance (2026-11-05)

The isolated two-host Blender/MCP acceptance passed using runtime ZIP SHA-256 30a71048e425361cdd39f92bbc2dc673e8ea7f607c88af1efa48525c98da888d. In the synthetic fixture, two hosts completed 24 and 8 views; a queued peer completed one view after coordinator loss, and one queued render was cancelled. The run recorded 45 orphan-contention samples, 2,120 ledger samples with at most one blocking GPU record, and 1,014 MCP tool calls across 140 advertised tools. Owned processes exited and lifetime proofs were collected; this does not claim every host exited with code zero.

The harness checked returned PNG signatures, 256×256 dimensions, byte sizes and SHA-256 digests. That proves file integrity only, not visual quality across all images. The fixture used no owner profile or live Comfy workflow. It does not prove machine-wide exclusion of foreign applications or manual Blender UI work, or production-scene performance. See the [tracked Phase B plan](superpowers/plans/2026-11-04-post-s2-sequence.md) for the qualification summary.

The final 0.4.86 package is documentation-only relative to this native-tested ZIP. It qualifies by exact byte equality of all 83 runtime entries with the native-tested archive and current addon source; the final archive still receives its own extension-validation gate.

The shared-root JSON is version 1. Its closed schema is {"version": 1, "shared_gpu_root": "absolute path"}. An empty string is permitted only as the unconfigured default. See [architecture](ARCHITECTURE.md), [known gaps](KNOWN_GAPS.md), and [development](DEVELOPMENT.md).
