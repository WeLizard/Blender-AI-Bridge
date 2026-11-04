# Client identity and observed activity (S1, 0.4.83)

Each stdio proxy generates a random client key. To restore the same namespace after restarting that proxy, configure `--client-key <stable-key>` or `BLENDER_AI_BRIDGE_CLIENT_KEY`. Two proxies deliberately configured with the same key share a namespace. `clientInfo.name/version` supplies descriptive labels only; neither identity nor a metadata lease grants permissions. Local bearer authentication and Host/Origin checks remain required.

## Scene pins

`bridge_pin_scene` changes only this proxy's scene context. Random-key proxies keep pins in memory. A stable key saves a pin under discovery `pins-v2/<hash(instance_id,client_key)>.json`, with independent files and atomic replacement. `persisted: true` means the write succeeded; failures return false. Releasing A never deletes B's pin. `backend_observed` reports whether the immediate backend update succeeded. Scene pinning never switches the Blender window. Missing scenes still fail explicitly.

The old shared `pins.json` is left untouched and is never inherited by a new client. Re-pin explicitly after upgrading. Pins belong to a bridge instance, so a new Blender instance does not automatically inherit an old pin.

## Lease labels and history

`set_operation_lease` changes only future operations for the caller's client key. It is an audit tag, not a writer lock. Direct legacy HTTP requests without identity use a separate anonymous scope and never inherit identified leases. Audit rows include `client_key`, `agent_name`, `agent_version`, `agent_label`, `lease_id` and `lease_label`. Existing rows are readable without rewriting; absent client fields mean legacy/unknown.

`list_operations(client_key=...)` and `operation_history_summary(client_key=...)` filter history. Summary `by_client` and nested `by_client_lease` distinguish clients even when lease IDs match; `by_lease` remains the historical aggregate. `active_lease` belongs to the current caller. The queue captures request identity; a lease snapshot is frozen when the tool starts. Later label changes and other clients' status/cancellation calls do not relabel existing operations or job creators.

Candidate, render and export receipts include immutable `creator` metadata. This release does not claim a complete transition audit. All bearer holders retain the existing ability to inspect/cancel host-owned jobs; descriptive identity adds no per-agent authorization.

## Idempotency and activity

HTTP `_meta["blender_ai_bridge/operation_key"]` is scoped by bridge session and client key. Candidate argument `operation_key` is additionally scoped in the durable journal by kind and client key. The same key and semantic payload replays the original result within that namespace; changed payload conflicts. Changing a descriptive client name/version does not change the namespace or relabel the original receipt. Legacy unscoped candidate keys remain anonymous and are not adopted by identified clients.

`bridge_clients({})` is a strict read-only server tool. It returns bounded observed identities, Unix `last_seen`, declared `pinned_scene`, lease and `observed_recently` (120 seconds). This is request activity, not proof of an open connection. The 256-client cap returns `CLIENT_REGISTRY_FULL` rather than evicting another client's lease; restarting the bridge add-on clears this in-memory registry. Proxy scene pin/release sends an immediate observation update. Identity supplied over HTTP is descriptive and may be asserted by any trusted bearer holder.

S1 serializes bpy calls on the existing main thread. It adds no separate Blender slots (S2), writer lease enforcement (S3), object isolation or Python sandbox. The one-heavy-child admission guard remains unchanged.

## Large-coordinate revision correction

0.4.83 also fixes scene revision and script mesh/UV/pose/edit-bone fingerprint numeric packing overflow for large finite mesh coordinates. Quantization remains 1e-5; canonical unbounded integer batches replace fixed-width int32 packing. Opaque revisions change once after upgrading, so acquire fresh observations. No coordinate is clamped or omitted to hide an error.

Script diffs now report object data-block replacement (`data_identity`) and current-view-layer `hide_set` visibility (`view_layer_visibility`), with explicit unavailable status for objects outside the current layer. Data identity detects replacement even when vertex coordinates match; it does not claim complete in-place custom-normal coverage.
