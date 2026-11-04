# Agent skills for Blender AI Bridge

`blender-ai-bridge/` is an [Agent Skill](https://agentskills.io/specification):
a short `SKILL.md` that is loaded when the task matches, plus references loaded on
demand. It teaches an agent the bridge-specific rules that tool descriptions cannot
carry: session setup, units, strict arguments, observation/stale handling, safe
editing and recovery.

The skill is **client-side**. It is not installed into Blender and is not part of
the extension ZIP. In the repository, the full documentation system is indexed at
[`docs/README.md`](../docs/README.md); this skill is the canonical agent-facing layer,
while the guide and architecture cover the human and runtime views.

## Install

### Qoder

```bash
python install_skill.py --target qoder
```

Copies to `%USERPROFILE%\.qoder\skills\blender-ai-bridge` (or
`~/.qoder/skills/blender-ai-bridge`). Start a new chat after installing.

### Claude Code

```bash
python install_skill.py --target claude
```

Copies to `~/.claude/skills/blender-ai-bridge`.

### Any other client / custom path

```bash
python install_skill.py --target custom --dest "D:\path\to\skills\blender-ai-bridge"
```

Codex and other clients have different skill discovery paths; use `--dest` with
the path your client documents. A plain copy of the folder also works.

### Project-local

Keep `skills/blender-ai-bridge/` in the repository and point your client at it if
it supports project skills, or copy it manually into the user skills directory.

## What is inside

- `SKILL.md` — trigger, start checklist, core loop, units, tool map, safety,
  recovery and anti-patterns.
- `references/tools.md` — strict call shapes and examples.
- `references/errors.md` — error code to next action.
- `references/workflows.md` — observation/edit/verify, rig, FaceIt, ComfyUI,
  export, RigStudio.
- `references/observation-contract.md` — ids, registry, revisions, channels and
  known limits.

## Update

Re-run the installer. An existing install is moved to a timestamped folder under
the sibling `skill-backups/` directory (outside the client's scanned skills folder)
before copying, so the previous version is not lost and does not appear as a
second skill.

## Check

```bash
python tests/skill_check.py
```
