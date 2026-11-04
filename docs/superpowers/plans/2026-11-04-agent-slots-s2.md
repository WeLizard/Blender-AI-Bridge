# S2 managed scene-copy execution plan

Architecture was independently gated before source writes. Final owner scope:
full scene/image copy bundles; persistent owned Blender slots; typed pose/shape/
visibility edits and evaluated measures; FIFO multi-view GPU tasks with contact
sheets, fast status/cancel; explicit cleanup and new-file publication. Full raw
Python, S3 authoring leases, live merges and OS sandboxing remain separate work.

1. RED/GREEN durable storage, deny-default policy and actual threaded control auth.
2. Native four-slot source/peer isolation and exclusive publication.
3. Parent-authoritative FIFO render journal, one task per child, status/cancel
   outside bpy queue; current view finishes before cancellation releases GPU.
4. Frozen bounded FILE-image bundles; child-only remap/reload/pack.
5. Owned TTL during blocked parent main thread; crash/foreign-process isolation,
   self-watchdog, retained lost-ownership receipts and explicit cleanup.
6. Typed/render independent native regressions, broad existing portable regression,
   canonical docs/skill/version. Source freeze before final independent full review.
7. Coordinator separately packages/validates and tests the installed isolated ZIP
   through real MCP stdio before any commit/push. User profiles/foreign sessions
   and the foreign untracked proposal are untouched.

Authoritative semantics and actual validation entry points are maintained in
[the S2 handbook](../../AGENT_SLOTS.md). Evidence logs live under the ignored
`.studio-cache/s2-20261104/`; they are test artifacts, not production assets.
