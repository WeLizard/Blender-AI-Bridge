# SPDX-License-Identifier: GPL-3.0-or-later
"""Install the Blender AI Bridge agent skill into a client skill directory."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
SOURCE = PROJECT / "skills" / "blender-ai-bridge"


def default_destination(target):
    home = Path.home()
    if target == "qoder":
        return home / ".qoder" / "skills" / "blender-ai-bridge"
    if target == "claude":
        return home / ".claude" / "skills" / "blender-ai-bridge"
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=("qoder", "claude", "custom"), required=True)
    parser.add_argument("--dest", default="", help="Destination folder for --target custom")
    parser.add_argument("--dry-run", action="store_true")
    options = parser.parse_args()

    if not (SOURCE / "SKILL.md").is_file():
        print(f"Missing skill source: {SOURCE / 'SKILL.md'}", file=sys.stderr)
        return 1
    destination = Path(options.dest).expanduser() if options.dest else default_destination(options.target)
    if destination is None:
        print("--dest is required for --target custom", file=sys.stderr)
        return 1
    destination = destination.resolve()
    print(f"Source:      {SOURCE}")
    print(f"Destination: {destination}")
    if options.dry_run:
        print("Dry run: nothing written")
        return 0
    if destination == SOURCE.resolve():
        print("Destination is the source folder; nothing to do")
        return 0

    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        backup_root = destination.parent.parent / "skill-backups"
        backup_root.mkdir(parents=True, exist_ok=True)
        backup = backup_root / (destination.name + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
        destination.rename(backup)
        print(f"Previous install moved to {backup}")
    shutil.copytree(SOURCE, destination, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    print("Installed. Start a new chat/session so the client reloads its skills.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
