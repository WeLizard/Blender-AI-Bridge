# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate the unified documentation system and Repo Wiki plan."""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
DOCS = (
    "README.md",
    "AGENTS.md",
    "docs/README.md",
    "docs/GUIDE.md",
    "docs/ARCHITECTURE.md",
    "docs/DEVELOPMENT.md",
    "docs/KNOWN_GAPS.md",
    "skills/README.md",
)
EXPECTED_PAGES = (
    "Overview and Installation",
    "Working with the Bridge",
    "Architecture and Runtime Lifecycle",
    "Observation Contract and Tool Surface",
    "Agent Skills and Documentation System",
    "Development, Testing and Release",
    "Known Gaps and Roadmap",
)


def local_links(path):
    text = path.read_text(encoding="utf-8")
    for target in LINK.findall(text):
        target = target.strip()
        if target.startswith(("http://", "https://", "#", "mailto:", "<")):
            continue
        if target.startswith("file://"):
            continue
        yield text, target.split("#", 1)[0]


def main():
    errors = []
    link_count = 0
    for relative in DOCS:
        path = PROJECT / relative
        if not path.is_file():
            errors.append(f"missing documentation file: {relative}")
            continue
        text = path.read_text(encoding="utf-8")
        if not text.startswith("# "):
            errors.append(f"{relative} does not start with a top-level heading")
        for _, target in local_links(path):
            link_count += 1
            resolved = (path.parent / target).resolve()
            if not resolved.exists():
                errors.append(f"broken link in {relative}: {target}")

    hub = (PROJECT / "docs/README.md").read_text(encoding="utf-8") if (PROJECT / "docs/README.md").is_file() else ""
    manifest = tomllib.loads((PROJECT / "addon/blender_ai_bridge/blender_manifest.toml").read_text(encoding="utf-8"))
    release = str(manifest.get("version") or "")
    for relative in ("docs/GUIDE.md", "docs/ARCHITECTURE.md", "docs/DEVELOPMENT.md", "docs/KNOWN_GAPS.md"):
        if Path(relative).name not in hub:
            errors.append(f"docs/README.md does not link to {relative}")
    if release and release not in (PROJECT / "docs/KNOWN_GAPS.md").read_text(encoding="utf-8"):
        errors.append("docs/KNOWN_GAPS.md does not state the current release")
    for relative in ("docs/README.md", "docs/GUIDE.md", "docs/ARCHITECTURE.md", "docs/DEVELOPMENT.md", "docs/KNOWN_GAPS.md"):
        if relative not in (PROJECT / "README.md").read_text(encoding="utf-8"):
            errors.append(f"README.md does not link to {relative}")
    if "../docs/README.md" not in (PROJECT / "skills/README.md").read_text(encoding="utf-8"):
        errors.append("skills/README.md does not point back to the docs hub")

    plan = PROJECT / ".qoder/repowiki/wiki_plan.yaml"
    if not plan.is_file():
        errors.append("missing .qoder/repowiki/wiki_plan.yaml")
    else:
        text = plan.read_text(encoding="utf-8")
        if len(text.encode("utf-8")) > 2 * 1024 * 1024:
            errors.append("wiki_plan.yaml exceeds 2 MB")
        if not re.search(r"^version:\s*1\s*$", text, re.MULTILINE):
            errors.append("wiki_plan.yaml must declare version: 1")
        for key in ("repowiki:", "knowledgecard:", "documents:", "notes:"):
            if key not in text:
                errors.append(f"wiki_plan.yaml is missing {key}")
        if re.search(r"^scope:", text, re.MULTILINE):
            errors.append("wiki_plan.yaml must not declare unsupported scope")
        for title in EXPECTED_PAGES:
            if f'title: "{title}"' not in text:
                errors.append(f"wiki_plan.yaml is missing page: {title}")

    print(
        {
            "documents": len(DOCS),
            "local_links": link_count,
            "wiki_pages": len(EXPECTED_PAGES),
            "wiki_plan": str(plan),
        }
    )
    if errors:
        for error in errors:
            print("ERROR:", error)
        print("DOCS_FAIL")
        return 1
    print("DOCS_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
