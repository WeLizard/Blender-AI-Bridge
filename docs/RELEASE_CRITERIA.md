# Release criteria

## Status and decision boundary

These are proposed engineering gates for a 0.5 preview and a 1.0 stable candidate.
They do not set an owner-approved product scope, compatibility promise, performance
budget, release date or publication decision. Freeze those choices before treating
a gate as a release commitment. Passing the gates establishes review readiness;
public publication and normal-profile activation remain separate owner actions.

The 0.4.100 candidate declares 156 add-on tools and six proxy tools, with 102 runtime
package entries. [Retained recovery](RECOVERY.md) is implemented. Qualification
is recorded per exact source/archive/run; implementation does not substitute for
portable or native evidence. Counts come from the authoritative source/evidence freeze.

## Evidence states

Keep source implementation, portable coverage, native coverage, package identity
and owner activation separate. For each claim record the command, exact source or
ZIP identity, fixture, result, limits and owned-process cleanup. An unsupported or
unexercised route stays explicitly unsupported or unqualified.

Historical Phase C (0.4.87) provides 271 tests run: 269 passed and two skipped;
15 separate harness tests run and passed; 17 owned main scenarios passed; and a
separate conformance run with 12 schema declarations, seven live contract tool
names and 16 checks. This is not live acceptance of all 12 Agent Eyes tools or all
145 tools advertised by that archive. Later source/archive changes require a new
binding. Preserve historical Phase B statistics as evidence for their own archive.

## Proposed 0.5 preview gates

- Freeze a supported-route matrix, including positive behavior, expected refusals
  and explicit exclusions. Keep versions, schema names, tool counts, effect policy,
  agent instructions and current documentation consistent.
- Pass the relevant explicit portable suite through `tests/run_portable.py`. Report
  actual tests run, passed, skipped, failure/error cases and events, expected failures
  and unexpected successes separately; a skip or expected failure is not a pass.
- Build and validate the exact archive; prove source/ZIP/isolated-install runtime
  byte equality and run supported owned native scenarios on that artifact through
  `tests/run_native.py`, respecting its serial stage and cleanup barriers. See the
  [exact CLI and scope](DEVELOPMENT.md#current-candidate-and-separate-qualification-commands).
- Verify principal and lease denial, stale queued calls, draining, restoration and
  scoped child authority. Keep unknown outcomes blocked until technical evidence
  supports recovery; never substitute human attestation for completion proof.
- For Phase D's supported recovery scope, verify preview identity, stale/tampered
  refusal, authorized apply, replay and preservation of records/artifacts. Do not
  claim this gate passed before the implementation's authoritative evidence freeze.
- Keep native/GPU tests serial, use private profiles and retain only owned process
  handles. Collect cleanup evidence without PID adoption or foreign signals.
- Publish the tested matrix and remaining gaps with install/rollback instructions.
  Document a docs-only repack through explicit runtime-byte equivalence, rather than
  claiming the new archive itself ran an earlier native test.

These gates can qualify a bounded preview without pretending that untested Neiri
performance, a live Comfy workflow, or real grant/revoke button interaction passed.

## Proposed 1.0 stable-candidate gates

- First freeze the intended stable support matrix and compatibility policy. Then
  cover each advertised stable contract with positive, negative, lifecycle and
  failure/restart evidence. If all 12 Agent Eyes tools are in that matrix, exercise
  all 12 live; seven live tools plus 12 schema checks is not sufficient.
- Exercise every supported Blender/OS combination actually claimed by the release.
  Test upgrade, restart, credential/lease invalidation and isolated rollback paths.
- Test durability under interrupted writes, stale evidence, coordinator loss and
  unknown ownership. Recovery must retain evidence and must not invent completion,
  cancellation, successful restoration or artifact quality.
- Agree representative scene fixtures and performance budgets before measurement.
  Measure authorized copies, including Neiri only if it is an agreed target; do not
  derive production latency from small synthetic fixtures or invent a budget.
- If live Comfy workflows or UI credential actions are promised as stable behavior,
  obtain their own bounded native evidence under an authorized window. Use only
  owned prompts/artifacts; never interrupt the owner's global queue.
- Review the full release diff and supported workflow paths independently, then bind
  final package, tests and documentation. Any remaining gap must change the support
  claim or block that claim's stable gate.

## Limits that remain explicit

Shared admission coordinates participating Bridge calls. Signed ledger observations
are logical admission evidence, not physical GPU telemetry or exclusion of foreign
applications/manual Blender UI. Busy-render revocation through a trusted CPU fixture
is component evidence, not proof that a person used the revoke button. PNG header,
dimensions and SHA checks are not full pixel decoding or visual/artistic acceptance.

Per-launch authorization and the arbitrary-bpy accident guard are not an OS sandbox.
Admin code has Blender's process access; `read_only=true` does not constrain Python.
Normal-profile activation, live owner Comfy use and production-scene performance
must not be inferred from disposable factory fixtures.

See [known gaps](KNOWN_GAPS.md), [development](DEVELOPMENT.md), and the
[working guide](GUIDE.md). Historical acceptance remains tied to its tested archive.
