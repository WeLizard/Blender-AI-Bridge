# Consolidation — 2026-11-04

Canonical roots: `F:\Projects\RigStudio` — [WeLizard/Rig-Studio](https://github.com/WeLizard/Rig-Studio);
`F:\Projects\Blender-AI-Bridge` — [WeLizard/Blender-AI-Bridge](https://github.com/WeLizard/Blender-AI-Bridge).

On 2026-11-04, both complete project directories were physically moved to these canonical roots. The existing `F:\Rig-Studio` compatibility junction now targets `F:\Projects\RigStudio`; the linked worktree at `F:\Temp\rs-sol-review` was repaired and retained.

## Runtime and preservation contract

Rig Studio keeps its accumulated local rigging implementation on `main`. The bridge
project starts with an independent legacy-source snapshot (commit `c3d5535`). All 177
original allowlisted files were checked byte-for-byte against that commit. The only
included `.qoder` file is the project-owned canonical Repo Wiki plan; machine settings,
credentials, caches, generated ZIPs, `.codex` and installed Blender state are excluded.
`.gitattributes` disables newline conversion so preserved source bytes survive checkout.

Legacy addon (`addon/blender_ai_bridge/`) and Observer (`observer/`) are separate
entrypoints and builders. No runtime implementation was merged into the other.
Legacy `package_extension.py` explicitly packages `addon/blender_ai_bridge/`, top-level
docs and README; it never traverses `observer/`, `research/` or `experiments/`.
Observer's builder runs from `observer/`. This consolidation does not install addons or start a Bridge server. Validation starts a separate factory-startup Blender only for legacy conformance; the optional legacy Rig Studio adapter is preserved.

## Original tips and relocated content

| Rig-Studio PR | Original tip | Original path | Destination and meaning |
|---|---|---|---|
| #2 | `f26e71cb4f37fb1a9c0a3f56f5f072ae4892b4b5` | complete repository tree | `research/rig-studio-pr02/` — inactive camera-era snapshot |
| #3 | `652b1914b345d7a70d81336fcfc84f0cdedd7a57` | complete repository tree | `research/rig-studio-pr03/` — inactive inspector-era snapshot |
| #4 | `b425df018522c477d9413e528cbc1453fa5d5d87` | `experiments/bridge_skill_lab/`; `tests/test_bridge_skill_lab.py` | same experiment source; test relocated to `experiments/tests/test_bridge_skill_lab.py` with the sole fixture-cleanup exception documented below |
| #6 | `cd31a5e4d2693fd74794f52b2b8577e7f7e5fe0a` | `docs/blender-ai-bridge/` | `docs/blender-ai-bridge/` — architecture and research documents |
| #14 | `a353de514d725351f1d4f49177b5ce54ea771c92` | `bridge/` | `observer/` — independent read-only host, gateway and camera source |

PR5 and PR13 are already ancestors of the corresponding preserved later tips.
[Machine-readable transfer manifest](MIGRATION_SOURCE_MANIFEST.json) records every
source blob's SHA256, final file SHA256, original full commit and destination.
All 250 transferred files are materialized directly from binary `git show commit:path`
output; archive/check-out newline conversion is not used. Source bytes remain unchanged except for two documented
corrections below: the Skill Lab test-fixture cleanup (its `experiments` import works from root) and the
Observer host manifest permission text.
Historical documents retain original branch links and status/path wording; this map defines current
locations and supersedes any old claim that `Rig-Studio/bridge/` is canonical.

The five original tips are imported using **explicit provenance-only `ours` merges**
after the actual content transfers. These merges preserve ancestry without applying
the old repository layouts or overriding the legacy runtime. They do not claim that
PR2/3 features were integrated or qualified in Rig Studio. Original code is available
both in Git history and the inactive full-tree research snapshots. Snapshots are not
packages or test roots; do not run root-recursive pytest against research.

## Portable checks

Run with TEMP/TMP/TMPDIR on `F:\Temp`. No new dependencies are required for these:

```powershell
# Legacy from repository root
python tests/docs_check.py
python tests/skill_check.py
python -m unittest discover -s tests -p test_execution.py -v
python -m unittest discover -s tests -p test_rig_studio_bridge.py -v
# Isolated experiment from repository root
python -m unittest discover -s experiments/tests -v
# Observer, after changing cwd to observer/
python -m unittest discover -s tests -v
# Rig Studio, from its own repository root
python -m unittest discover -s tests -v
```

`tests/contract_conformance.py` starts a separate factory-startup background Blender;
it was run with isolated discovery and returned `CONFORMANCE_OK`. Legacy MCP e2e
and other native smoke scripts remain separate gates and were not run here.
Observer portable tests include real local TCP/gateway fixture processes and package
checks, not native Blender/GPU execution. The preserved `observer/TEST_RESULTS.md`
is upstream evidence, not a claim that those native tests were rerun here.
Unit/package success does not establish native Blender installation/registration,
GPU capture, production scenes, visual deformation/export acceptance or external
MCP-client certification. No release/version bump accompanies this source migration.

## Historical prototypes

PR2/PR3 remain inactive review material. Their inspector/camera adapters were not
selected for the current Rig Studio adapter. Preservation is not feature activation
or certification. Observer itself is the later independent implementation and still
requires native qualification according to its preserved scope and test documents.

## Windows test-fixture correction

The initial Skill Lab run had 4 passing tests and a Windows cleanup error in
`test_sqlite_persistence_and_unique_versions`: `WinError 32` on `skills.sqlite`.
The fixture captured the first store's bound `close` method, then the persistence
test replaced `self.db` with a reopened store. Cleanup closed the old connection
twice and left the new connection open. `addCleanup(lambda: self.db.close())` now
resolves the current owned store at cleanup time, before the temporary directory
is removed. This is a test-fixture lifecycle fix; SkillStore runtime and SQLite
transaction context managers are unchanged. The exception record in the transfer
manifest includes original/final SHA256; the original remains in PR4 history.

## Observer host manifest correction (2026-11-15)

Blender 5.3 `extension validate` rejected `observer/host_extension/blender_manifest.toml`:
`permissions.files` was 66 characters long, and the manifest schema allows at most 64.
Blender does not build or install a package whose manifest fails validation. The text is now
"Write and remove the local connection credential in config" (58 characters); the declared
permission and every other byte are unchanged. The transfer manifest records the new final
SHA256; the original remains in PR14 history.

## Consolidation validation results

- Rig Studio full suite after the preserved-development commit: **534 tests, OK**.
- Observer portable suite: **79 tests, OK**; independent host ZIP built successfully.
- Legacy documentation and agent skill checks: **PASS**; execution unit tests **5 OK**,
  optional Rig Studio adapter unit tests **4 OK**; legacy ZIP built and checked to
  exclude Observer, research and experiments.
- Skill Lab: **5 tests, OK** after the fixture-only Windows cleanup correction.
- Legacy contract conformance: **CONFORMANCE_OK**, no missing tools, schema mismatches
  or failed conformance checks in its report. A separate factory-startup Blender was
  started/stopped; no production scene was opened or saved.

Logs, original-source hash manifests and generated test ZIPs are intentionally kept
outside publication in Rig Studio's `.studio-cache/consolidation-20261104/`.
A sandboxed baseline stalled in `tempfile.mkstemp` under `F:\Temp`; the authorized
unsandboxed repeat passed. This environment limitation was not hidden by a source fix.
Observer Blender/GPU runtime, addon installation and external-client acceptance are
still unperformed. Generated ZIPs are verification artifacts, not a released build.

## Working-tree preservation versus Git line endings

The Rig Studio baseline manifest records original **working-file** SHA256 values;
those working bytes were preserved when committing the accumulated development.
The later README migration navigation is an explicit documentation change.
Rig Studio already used Git newline conversion: 48 of the 132 dirty baseline files
also matched their committed blob bytes exactly; 84 were canonically normalized by
Git (81 CRLF files and 3 mixed-line-ending files). This is not a claim that all 132
original working files were stored as byte-identical Git blobs. The ignored original
working-file manifest remains available for comparison. Bridge legacy's 177 original
allowlisted files were separately verified against their initial committed blobs.

The first cloud transfer used `git archive` under Rig Studio's newline conversion;
review found that its hashes described archive CRLF bytes rather than source blobs.
The follow-up restoration reads each original blob directly and stores exact bytes,
with only the explicit one-line Skill Lab fixture exception and the later one-line Observer
manifest correction. The transfer manifest's
`original_blob_sha256` and `final_sha256` state this distinction unambiguously.
