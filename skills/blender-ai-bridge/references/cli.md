# `bab`: the bridge without MCP (0.4.104)

Every tool below is also reachable from a terminal; tool names and argument JSON are
the same. Check with `bab --version`; without the launcher run
`python <addon>/blender_ai_bridge/bab_cli.py`.

- Set `BLENDER_AI_BRIDGE_CLIENT_KEY` to a name of your own (`codex-rig-1`) before the
  first call and keep it: the scene pin and the write lease belong to that key and
  survive between `bab` processes. Agents sharing a key share one lease.
- Discover instead of guessing: `bab find <words>`, then `bab help <tool> --brief`
  (call shape) or `bab help <tool>` (full schema). `bab tools` lists all in one line each.
- `bab call <tool> '<json>'`, or `--args-file file.json` / `--args-file -` for long
  code. Read `result`; the exit code is the verdict: 0 ok, 1 tool error (JSON still on
  stdout), 2 usage, 3 bridge or transport, 4 lease needed. Images are omitted unless
  you pass `--images <folder>`; then open the saved files (`images[].index` is the
  `content_index` a tool's result refers to).
- Writes: `bab lease acquire` (does `observe_write_context` + `write_lease_acquire`),
  the calls, then `bab lease release`. Reads (`execute_bpy_script` with
  `read_only=true`, inspection) need no lease.
- Several Blender windows: `bab instances`, then `--instance <id>` per call or
  `bab select <id>` once. `bab pin <scene>` / `bab unpin` replace `bridge_pin_scene`.
  `bab session` shows key, target, pin and whether a lease is held.
- `bab batch calls.jsonl` runs `{"tool": ..., "arguments": {...}}` lines in one
  session and stops at the first failure (`--keep-going` to continue).
