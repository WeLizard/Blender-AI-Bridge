# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate the Blender AI Bridge agent skill package."""

from __future__ import annotations

import re
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
SKILL = PROJECT / "skills" / "blender-ai-bridge"
NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")


def parse_frontmatter(text):
    if not text.startswith("---\n"):
        raise ValueError("SKILL.md must start with YAML frontmatter")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError("SKILL.md frontmatter is not closed")
    fields = {}
    for line in text[4:end].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            raise ValueError(f"Invalid frontmatter line: {line!r}")
        key, value = line.split(":", 1)
        fields[key.strip()] = value.strip().strip('"').strip("'")
    return fields, text[end + 5:]


def main():
    errors = []
    if not SKILL.is_dir():
        print(f"Missing skill directory: {SKILL}")
        return 1
    skill_file = SKILL / "SKILL.md"
    if not skill_file.is_file():
        print(f"Missing {skill_file}")
        return 1
    text = skill_file.read_text(encoding="utf-8")
    try:
        fields, body = parse_frontmatter(text)
    except ValueError as exc:
        print(f"SKILL_FAIL: {exc}")
        return 1

    name = fields.get("name", "")
    description = fields.get("description", "")
    if name != SKILL.name:
        errors.append(f"name {name!r} does not match folder {SKILL.name!r}")
    if not NAME_RE.match(name) or not (1 <= len(name) <= 64):
        errors.append(f"invalid skill name: {name!r}")
    if not description:
        errors.append("description is required")
    if len(description) > 1024:
        errors.append(f"description is {len(description)} chars (max 1024)")

    body_lines = len(body.splitlines())
    if body_lines > 500:
        errors.append(f"SKILL.md body is {body_lines} lines (max 500)")

    links = []
    for target in LINK_RE.findall(text):
        if target.startswith(("http://", "https://", "#", "mailto:")):
            continue
        path = (SKILL / target.split("#", 1)[0]).resolve()
        links.append(str(path))
        if not path.is_file():
            errors.append(f"broken local link: {target}")

    references = sorted((SKILL / "references").glob("*.md")) if (SKILL / "references").is_dir() else []
    if not references:
        errors.append("references/*.md is empty")
    for path in references:
        if path.stat().st_size < 100:
            errors.append(f"reference is too small: {path.name}")
        if "TODO" in path.read_text(encoding="utf-8"):
            errors.append(f"TODO left in {path.name}")

    for required in ("get_capabilities", "observe_scene", "execute_bpy_script", "segment_reference"):
        if required not in text:
            errors.append(f"SKILL.md does not mention {required}")

    print(
        {
            "skill": name,
            "description_chars": len(description),
            "body_lines": body_lines,
            "local_links": len(links),
            "references": [path.name for path in references],
        }
    )
    if errors:
        for error in errors:
            print("ERROR:", error)
        print("SKILL_FAIL")
        return 1
    print("SKILL_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
