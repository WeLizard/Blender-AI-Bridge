# Client context

Each proxy uses a random client key unless `--client-key` / `BLENDER_AI_BRIDGE_CLIENT_KEY` is configured. Only stable keys persist scene pins, independently per Blender instance and client. Old shared `pins.json` is ignored and retained. `persisted` and `backend_observed` are separate evidence fields.

`bridge_clients` has strict empty arguments and read-only metadata. `observed_recently` is request age, not proof a process is connected. Keys and `clientInfo` labels grant no authority. Lease labels are per client and affect only future audit rows; they are not locks. `list_operations` and `operation_history_summary` accept `client_key`; summary `by_client_lease` keeps identical lease IDs separate. Missing historical keys mean legacy/unknown, never another identified actor.

Operation keys are scoped by client, including durable candidate keys. Restart with the same stable key replays its own receipt; a changed descriptive version does not relabel the creator. Candidate/render/export status and cancellation retain creator metadata. Trusted bearer holders retain existing host job control rights. Separate Blender slots and exclusive writer leases remain future stages.

0.4.83 script audit also detects object data-block replacement and current-view-layer hide changes. Objects outside that layer report visibility unavailable. In-place custom normals and other documented unsampled fields still require dedicated evidence; changes_detected:false is never proof that nothing changed.
