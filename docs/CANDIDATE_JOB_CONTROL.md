# Candidate job controls — development follow-up to 0.4.82

Base: `6ca948adbfdaea620006772c296e4746cf24f56b`. This extends the existing
legacy candidate workflow; it does not add another Bridge, change Observer,
expand the supported mesh domain, or modify the translation worker.

## Two added tools

`candidate_list({"limit": 20, "after_job_id": ""})` lists translation receipts in
lexicographic job-id order. Both arguments are optional; limit is 1–50. Continue
with `next_after_job_id` when `has_more` is true. The cursor is an exclusive job
ID, not a path or a snapshot token. Concurrent new jobs may fall before an old
cursor; restart enumeration to discover them. No creation-time ordering is claimed.

The response deliberately says `status_basis: authenticated_journal_only`,
`results_revalidated: false`, and `consistent_snapshot: false`. A listed `verified`
is the recorded verdict, not a fresh integrity/source check; use `candidate_status`
and the existing acceptance checks. Listing does not refresh, start, stop, delete,
reconcile or publish jobs. Source manifests, worker secrets, nonces, operation keys,
PIDs, output paths and logs are not returned. Internal acceptance reservations are
not presented as translation jobs. `source_session_matches` and `process_owned`
help distinguish old receipts from jobs owned by this Host session.

Enumeration is bounded to 4,096 directory entries and 64 MiB of record input per
page. Corruption, symlinks or exceeded budgets return an explicit error rather
than a silent partial success. The existing dedicated private storage requirement
remains. These bounds are not a scalable history database or an OS sandbox.

`candidate_cancel({"job_id": "<32 lowercase hex characters>"})` requests stopping
one running translation child owned by the current Host's `Popen` handle. No PID,
path, shell expression or worker command is accepted. Cancellation is idempotent
by job ID; it does not need a new operation key and does not release the original
translation key. Retrying `candidate_translate` with the original payload/key
returns the cancelled outcome rather than starting work again.

## Cancellation state machine

```
running -- durable request --> cancelling -- confirmed child exit + log drain --> cancelled
                                  |
                                  +-- lost ownership --> interrupted (unconfirmed)
                                  +-- unconfirmed stop / active log reader --> cancelling (still blocked)
```

The durable request is written before signalling. A poll sends terminate once;
after three seconds without confirmed exit it tries kill once. Subsequent polls
use the existing main-thread timer. There is no blocking process wait or thread
join on the normal cancellation path (`wait(timeout=0)`, `join(timeout=0)`).
Kernel operations and journal I/O still have real costs; this is not a hard
real-time guarantee. After nine seconds an unresolved stop/log drain is reported
explicitly; elapsed time NEVER grants permission to forget the process.

The worker slot remains occupied until process exit, log-reader completion and
the durable final record are confirmed. `cancelled` has `verdict: not_verified`.
A candidate file written just before cancellation is retained for diagnosis but
cannot be accepted. No live source object/file is edited, no published output is
removed, and partial artifacts are not silently deleted. Cancellation terminates
the owned child, not an arbitrary process tree, and is not a promise to roll back
unknown external side effects.

If completion was already observed before the request, normal verification wins:
return `cancellation_outcome: already_finished` with the unchanged terminal result.
If the cancellation request was persisted while the child was running, a later
zero exit does not convert cancellation to verified success.

`preparing`/`interrupted` jobs without proven process ownership cannot be cancelled
by stored PID. Publication (`publishing`) cannot be cancelled; use status and its
existing reconciliation policy. Accepted outputs and completed evidence are not
revoked by this tool. A terminal receipt with a still-unsettled owned child is an
integrity error, not proof that admission can be released.

After reload, `cancelled` remains readable. A persisted `cancelling` job with no
owned handle becomes `interrupted`, cancellation unconfirmed, and blocks further
heavy work. No PID adoption, automatic rerun, source rebinding or arbitrary
"force clear" has been added. The existing root pinning rules still apply: a new
configured root refuses new tool calls, while timers service the original store.

## Related lifecycle corrections

- The admission guard now checks retained process ownership as well as journal
  state. A terminal label alone cannot hide a live/unsettled child.
- Timer error handling keeps the handle when record reading, stopping or reaping
  fails. It may attempt bounded cleanup, but cannot silently release admission.
- Unregister/shutdown no longer drops the handle in a `finally` block after a
  failed stop or failed journal write. Failure remains visible to the caller.
- Acceptance rejects cancellation before reading a purported success report or
  writing publication intent. Existing translation and publication checks remain.

## Trust boundary

"Owned" means an actual child-process handle held by this Bridge instance, NOT a
per-agent authorization scope. The existing local bearer-auth model is unchanged.
These tools do not make raw Python execution safe, introduce an OS sandbox, or
allow one model to revoke another model's credentials. Treat results and names as
data, not instructions. No telemetry, new dependency, network endpoint or CI was
introduced.

## Local validation and remaining gates

See [test report](CANDIDATE_JOB_CONTROL_TESTS.md). Executed portable tests cover
persistent authenticated journals, both handlers, the real schema/dispatcher
functions, failure injection, process ownership and two real Python children.
Blender scene/state access and contract-envelope construction are explicitly
mocked; a Python child is not a Blender/GPU acceptance test.

Before merge/release on the Windows host:

1. Run the portable candidate suites, docs/skill checks and existing isolated
   native `tests/candidate_blender.py` with required factory/autoexec flags.
2. In a separate factory scene, submit eligible work, immediately request cancel,
   poll status and verify the owned process really exited. If it finished first,
   assert `already_finished`, not a fabricated cancellation.
3. Verify source state/file identity, retained logs, refusal to accept cancelled
   work and original-key replay. Confirm the next admitted task only starts after
   settlement. Exercise reload while cancelling and verify no PID adoption.
4. Check registration, addon disable/re-enable and pinned-root behavior. Do not
   run these destructive lifecycle tests in the author's open project.
5. Obtain independent review; coordinate the release version bump across manifest,
   bl_info, proxy/server metadata and adapter revision, then build/validate. This
   draft is not an installed/released 0.4.83; existing 0.4.82 metadata is retained.

No `main` merge, installation, native Blender test, release ZIP or GitHub Actions
run was performed by this development pass. Rig Studio and Observer are unchanged.
