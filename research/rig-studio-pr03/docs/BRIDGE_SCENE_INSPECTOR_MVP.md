# Scene Inspector — read-only MVP for Blender AI Bridge

This is an initial *host-side provider* in Rig Studio, not a replacement for the standalone Blender AI Bridge. Its goal is to let agents **inspect existing, already rigged Blender scenes without calling Rig Studio \`model.register\`**, and without touching user data.

## Typed commands (via \`rig_studio.execute\`)

### Inventory

\`\`\`json
{"command":"scene.inspect","limit":30}
\`\`\`

The response includes \`scene\`, \`frame\`, \`units\`, \`camera\`, \`objects\`, and an \`inventory_hash\`. Objects are sorted by type and name, and \`objects\` includes pagination metadata. Continue with:

\`\`\`json
{"command":"scene.inspect","offset":30,"limit":30,"expected_inventory_hash":"<hash from previous response>"}
\`\`\`

**Important:** \`inventory_hash\` only covers scene/object names, types and data names. It detects changes that could invalidate pagination; **it does not prove geometry/rigs are unchanged and must never authorize a write**.

### Detail

\`\`\`json
{"command":"scene.object.inspect","object_name":"Neiri Body","limit":30}
\`\`\`

Returns static mesh counts and world-space bounds, parent and rig references, animation summary, and bounded pages of modifiers, constraints, materials, UV layers, shape keys, vertex groups, bones, and children.

\`offset\` and \`limit\` apply to all detail sections; each section returns its own \`total\`, \`has_more\` and \`items\`.

## Deliberate limitations

- Read-only authoring view: **does not evaluate modifier stacks, pose deformations, GN, simulations or render geometry**.
- Current scene only; no global list of loaded Blender scenes.
- Object names are transient scene-local lookup keys, not persistent GUIDs.
- No fetching of entire vertex buffers, skin weights, texture pixels, drivers, files or private local paths.
- No addon execution or generic \`exec\`; this provider is a typed inspection surface, not an agent sandbox.
- The existing MCP socket separately supports raw Python. Its lack of strong authentication and isolation is **not** solved by this PR.

## Validation and rollout

Pure Python tests: \`python -m unittest tests.test_scene_inspector -v\`.

On the actual Blender 5.2.3 host, smoke test with a **copy** of the character scene:

1. Run both commands without registering a Rig Studio profile.
2. Verify that existing armature and shape keys are present in the response.
3. Compare values from \`scene.object.inspect\` to Blender UI / Python API.
4. Repeat \`scene.inspect\` after renaming an object and verify that pagination rejects the stale inventory hash.
5. Record hashes/data block counts before and after both commands to confirm no change to mesh, skin weights, shape keys, materials, actions or user camera.

Do not auto-merge until host tests are done; use a single Blender instance for host checks.
