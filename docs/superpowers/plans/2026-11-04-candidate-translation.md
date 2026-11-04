# Candidate translation first slice — 2026-11-04

Approved scope: four typed legacy Bridge extensions (`candidate_inspect`,
`candidate_translate`, `candidate_status`, `candidate_accept`). An eligible unsaved
document is copied, a fixed installed worker translates one unparented mesh in a
child Blender, and an independent comparison verifies the reopened saved candidate.
Acceptance publishes a NEW `.blend` exclusively. It never opens/merges that file in
the live document. Observer, research and Rig Studio remain independent.

The supported-state v1 contract explicitly measures bounded native mesh geometry,
topology, transforms, collection membership/flags, units and frame. Unsupported
influencing data is refused, not sampled or silently ignored. Source tokens pin a
document epoch and exact supported state. Save handlers are refused before copying;
save return codes and source state are checked afterward. Load/register/unregister
invalidate source identity. Restarted jobs remain readable but cannot be accepted
or automatically rerun under a new document identity.

Durable operation reservations precede launch. Identical keys replay the recorded
operation; conflicts refuse. Fixed child commands disable autoexec, log to owned
files, and use bounded terminate/wait/kill/reap. Shared admission blocks candidate
and legacy render/export in both directions, including unresolved ownership.
Worker receipts, artifact bytes and identities are validated before verification
and again before acceptance. Independent expected-state comparison does not trust
the worker's success flag. Adjacent staging plus exclusive hard-link publication
has no overwrite fallback. Durable publication intent permits hash-based crash
reconciliation; ambiguous outcomes are explicit, never blindly retried.

Implementation order: meaningful failing pure tests; exact state/verifier and
durable journal; child lifecycle and four tools; shared admission/lifecycle;
isolated factory-startup native regression; docs/skill/version 0.4.81; independent
review before commit/push. Tests cover unsupported states, corruption, wrong delta,
stale source, save failures, idempotency/restart, mutual admission, timeout reaping,
exclusive collision and publication reconciliation. Numeric evidence qualifies
only this operation and supported subset, not artistic quality or an OS sandbox.
