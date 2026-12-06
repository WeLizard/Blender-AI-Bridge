# Blender AI Bridge documentation

This is the entry point for the documentation system. It connects the quick start,
the full user/agent guide, the canonical agent skill, the architecture, development
and release rules, and the known gaps.

**Development candidate:** 0.4.99 · 170 declared tools (164 add-on + 6 proxy) · Blender 5.2.x LTS. Retained recovery is implemented; qualification is recorded per exact source/archive/run; implementation alone is not qualification. Normal-profile activation remains separate. Historical Phase C qualification belongs to 0.4.87.

Current public portable runner: 31 explicit modules (25 core + 6 extra); see [DEVELOPMENT](DEVELOPMENT.md) for scope and invocation.

0.4.87 adds per-launch principals and mandatory host write leases. The [S3 authority guide](S3_AUTHORITY.md) documents grant/revoke, credentials, the five lease APIs, policy boundaries and lifecycle. The shared GPU admission added in 0.4.86 remains a separate subsystem. See [S1 client identity, pins and history](CLIENT_CONTEXT.md) and [candidate job control](CANDIDATE_JOB_CONTROL.md) for the 0.4.83 changes.

## Start here by role

| I want to… | Read | Then |
|---|---|---|
| Install and connect Blender | [README](../README.md) | [GUIDE](GUIDE.md) |
| Use an agent to work in Blender | [GUIDE](GUIDE.md) | [Agent skill](../skills/blender-ai-bridge/SKILL.md) |
| Operate the bridge as an agent | [SKILL.md](../skills/blender-ai-bridge/SKILL.md) | [tools](../skills/blender-ai-bridge/references/tools.md), [errors](../skills/blender-ai-bridge/references/errors.md), [workflows](../skills/blender-ai-bridge/references/workflows.md) |
| Change the add-on | [AGENTS.md](../AGENTS.md) | [DEVELOPMENT](DEVELOPMENT.md), [ARCHITECTURE](ARCHITECTURE.md) |
| Verify the contract | `tools/contract_schemas.py` + `tools_contract.json` | [conformance test](../tests/contract_conformance.py) |
| Decide what to build next | [TASKS](TASKS.md) | [KNOWN_GAPS](KNOWN_GAPS.md), [PARITY](PARITY.md), `docs/agent_eyes_package/` |
| Compare with Mixar/Loopcut | [PARITY](PARITY.md) | [KNOWN_GAPS](KNOWN_GAPS.md) |

## One system, four layers

| Layer | Canonical source | Verified by |
|---|---|---|
| Runtime contract | `addon/blender_ai_bridge/tools/contract_schemas.py`, `docs/agent_eyes_package/Agent_Eyes_Blender_2026-10-21/specs/tools_contract.json` | `tests/contract_conformance.py` |
| Agent behavior | `skills/blender-ai-bridge/SKILL.md` + `references/` | `tests/skill_check.py` |
| Human usage | [README](../README.md) + [GUIDE](GUIDE.md) | `tests/docs_check.py` |
| Architecture and development | [ARCHITECTURE](ARCHITECTURE.md), [DEVELOPMENT](DEVELOPMENT.md), [AGENTS.md](../AGENTS.md) | code + tests |

Research inputs and evaluation cases live in
`docs/agent_eyes_package/Agent_Eyes_Blender_2026-10-21/`. They are the proposal
baseline, not a claim that every proposal item is implemented.

## How the pieces fit

```mermaid
flowchart LR
    U[User] --> C[MCP client + agent skill]
    C --> P[stdio proxy]
    P -->|localhost HTTP + bearer token| B[Blender AI Bridge add-on]
    B --> E[Main-thread execution queue]
    E --> T[164 add-on tools]
    T --> O[Observation contract + registry]
    T --> S[Blender scene]
    T --> F[Local ComfyUI]
    O --> I[PNG observations + snapshots]
    SK[SKILL.md + references] --> C
    D[docs: GUIDE / ARCHITECTURE / DEVELOPMENT / GAPS] --> U
    W[wiki_plan.yaml] --> R[Repo Wiki generation]
```

The bridge never calls a hosted model. The client supplies the agent; the add-on
supplies tools, observation truth and local CV.

## Source-of-truth rules

1. **Runtime schema wins over prose.** If `tools_contract.json`/`contract_schemas.py`
   and any document disagree, the schema and conformance test are correct.
2. **The skill is the agent-facing canonical layer.** Docs summarize and link to it;
   do not duplicate long argument tables in multiple places.
3. **Contract changes are atomic.** Change the schema, validator, conformance test,
   skill, and docs in one change.
4. **Do not claim unimplemented behavior.** See [KNOWN_GAPS](KNOWN_GAPS.md) before
   describing a capability as complete.
5. **Language:** documentation is English; the final chat summary can be Russian.

## Maintenance

After changing tools or behavior:

```bash
python -m compileall -q addon tests
python tests/contract_conformance.py --portable-only
python tests/skill_check.py
python tests/docs_check.py
```

Update the skill when agent behavior changes; update the guide and gaps when user
behavior or status changes. Bump the version and release with
[DEVELOPMENT](DEVELOPMENT.md#release-checklist).

## Document index

- [README](../README.md) — install, MCP config, quick tool table, test commands.
- [GUIDE](GUIDE.md) — working with the bridge, first session, workflows, safety.
- [ARCHITECTURE](ARCHITECTURE.md) — components, request/observation lifecycle, trust.
- [DEVELOPMENT](DEVELOPMENT.md) — build, test, live reload, release, contract changes.
- [KNOWN_GAPS](KNOWN_GAPS.md) — current limits and the R0–R7 roadmap.
- [TASKS](TASKS.md) — the work queue with statuses; KNOWN_GAPS stays the status board.
- [MeshQuery audit (2026-12-06)](audits/2026-12-06-meshquery/README.md) — independent review of part recognition on an unlabeled model: reproduced filter-loss and stale-semantic defects, measured baselines and the BAB-53…BAB-64 queue it produced.
- [RELEASE_CRITERIA](RELEASE_CRITERIA.md) — proposed 0.5/1.0 engineering gates and evidence limits.
- [RECOVERY](RECOVERY.md) — authenticated retained preview/apply, technical evidence and compatibility limits.
- [Qualification commands](DEVELOPMENT.md#current-candidate-and-separate-qualification-commands) — explicit portable allowlist and serial S3/recovery/conformance native runner.
- [PARITY](PARITY.md) — audited Mixar/Loopcut capability matrix and parity order.
- [Agent skill](../skills/blender-ai-bridge/SKILL.md) — what an agent loads.
- [Skills README](../skills/README.md) — installing the skill in Qoder/Claude/custom.
- [Repo Wiki plan](../.qoder/repowiki/wiki_plan.yaml) — page whitelist for Knowledge Center.

## Consolidated implementations

[Migration and provenance](MIGRATION_2026-11-04.md) maps the independent legacy addon,
Observer, inactive historical snapshots, test commands and qualification limits.

## Typed candidate tasks

[Candidate translation](CANDIDATE_TRANSLATION.md) documents the four legacy extension
tools, exact supported state, persistent storage, result verification and exclusive
publication. It is independent of the twelve Agent Eyes contract schemas.

- [Shared GPU admission (0.4.86)](SHARED_GPU.md) — opt-in shared family scheduling and lifecycle limits.
- [S3 authority and write leases (0.4.87)](S3_AUTHORITY.md) — credentials, effect policy and lease lifecycle.
- [Managed agent slots (S2)](AGENT_SLOTS.md): copy bundles, typed tools, FIFO renders, ownership and recovery.
