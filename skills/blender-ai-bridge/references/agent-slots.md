# Managed scene-copy slots

Use [the S2 handbook](../../../docs/AGENT_SLOTS.md) for the full contract. Runtime
`tools/list` schemas remain authoritative.

Use a stable client key. Configure a separate persistent slot root, call
`save_scene_copy` with an operation key, open `source: "copy:<id>"`, poll
`slot_list` for ready, and select the returned instance with
`bridge_select_instance`. Work only through the advertised managed subset.

`slot_set_pose`, `slot_set_shape_keys`, `slot_set_visibility`, and `slot_transform`
edit the child. `slot_measure` measures evaluated world-space bbox, ray profiles,
or vertex-to-surface distances. Animated/constraint-influenced channels may refuse.
Use typed generated cameras or existing cameras with `render_views`; one task per
slot enters the shared family FIFO. Poll `slot_job_status`. Cancel queued tasks
immediately or running tasks between views; `cancelling` means the current view
still runs. Do not infer release from a timeout or cancellation acknowledgement.
Use the contact-sheet cell manifest to match images to frozen views.

No raw Python, nested slots, async descendant jobs, Comfy submission, deferred
open/restore, or add-on activation is allowed while family mode is active. Unknown
tools are refused. This policy is cooperative admission, not OS isolation. It does
not control foreign GPU applications or the owner's manual UI.

`slot_publish` writes selected datablocks/dependencies to a NEW appendable `.blend`;
it never merges into the source. Reuse an operation key only for an identical
payload and verify the returned hash. The full source bundle and appendable
publication are different artifact kinds. Opening a copy reevaluates animation;
no exact frozen dependency-graph state is promised.

Close on the coordinator, poll terminal state, then explicitly clean terminal
jobs/copies if no consumer remains. `cleanup=false` retains private artifacts.
Never adopt a PID or delete ownership_unknown work after a restart. Preserve the
receipts and ask the coordinator for recovery review.
