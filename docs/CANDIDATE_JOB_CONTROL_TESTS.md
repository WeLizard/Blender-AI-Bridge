# Candidate job controls — test evidence

Date: 2026-11-04. Base commit: `6ca948adbfdaea620006772c296e4746cf24f56b`.
Runtime: Linux container, Python 3.13.5, standard library only. This is a
partial source working set fetched through the GitHub connection, not a full
repository checkout or a Blender installation.

## Executed

```sh
python -m unittest discover -s tests -p test_candidate_tasks.py -v
python -m unittest discover -s tests -p test_candidate_control.py -v
python -m unittest discover -s tests -p 'test_candidate_*.py' -v
python -m compileall -q addon tests
```

The final combined run recorded **62 tests, 62 PASS, 0 skipped, 1.578s**:
23 unchanged candidate workflow tests and 39 added control tests. Compileall
passed. The two patterns in this partial working set select only these two
candidate test modules; this is NOT a claim that every test in the full repo ran.

## Coverage

- Actual authenticated file journal, durable cancel request before signalling,
  final write before releasing process ownership, same-key translation replay.
- Cancellation races, repeated requests, terminate/kill grace, unconfirmed exit,
  active log reader, lost ownership/reload, retained artifacts and refusal to
  publish cancelled work.
- Initial/final journal write failures, corrupt records, signal failure,
  shutdown/timer stop failure, terminal receipt with an unsettled owned child.
- Root changes cannot hide pinned work; timers keep servicing the old store.
- Bounded lexicographic listing, translation-only receipts, sensitive fields
  omitted, malformed cursors, symlinks, directory/record budgets and corruption.
- Exact existing registry dispatcher functions extracted from the source AST:
  new tools are discoverable, closed input schemas reject PID/path/script fields
  before execution and return the contract INVALID_INPUT shape.
- Two real owned Python subprocesses: normal termination and a POSIX process
  ignoring SIGTERM, which is killed after the shortened test grace. Both are
  reaped, log readers finish and the final signed receipt survives reopening.

The tests mock bpy scene access and contract-envelope helpers explicitly. They
run the real candidate handlers, control module, journal and schema code. AST
registry testing does not import the entire Blender-dependent tool catalogue.
A sleeping Python child is not a Blender child, native GUI, GPU or MCP client.
The POSIX signal test is intentionally skipped on non-POSIX hosts; Windows needs
its own process/native qualification rather than claiming the Linux result.

## Source integrity

Before editing, the baseline files were matched to connector-returned Git blob
IDs, including unchanged supporting modules and the 23-test suite. Uploaded
code blobs are compared against locally tested bytes. Existing registry CRLF
line endings are retained; no whole-file newline conversion is intended.

| File | Locally tested Git blob SHA1 |
|---|---|
| candidate_control.py | 768e8cd69d8ff71db468057e2204f439a1d928c5 |
| candidate_tasks.py | 8ec8a9cc641750ac09e99b9a18a837f5e7cd23c0 |
| tools/__init__.py | 8101649a78a4113cb2bd92c32394417de6337bf6 |
| test_candidate_control.py | b51e67b7e2eff2423ac8851ad5e3aef5a0ed893c |
| unchanged test_candidate_tasks.py | 7fee680271ccd4122ed773ab02afe57dbb9e7c8d |

## Not executed / release gates

No native Blender, Windows, GPU, actual HTTP/MCP client, full repository suite,
`tests/docs_check.py`, `tests/skill_check.py`, extension build/validation/install,
or independent-agent review ran here. The working set does not contain their
complete dependencies; they remain explicit host/review gates.

Run the existing native candidate fixture with
`--background --factory-startup --disable-autoexec --python-exit-code 1`, then
exercise cancel/status/list in an isolated factory scene as described in
[CANDIDATE_JOB_CONTROL.md](CANDIDATE_JOB_CONTROL.md). Preserve authoring data.

This is an unreleased draft atop 0.4.82, not a certified 0.4.83 build. Coordinate
all release metadata only after qualification. No GitHub Actions, main merge,
installation or user-file modification is part of this pass.
