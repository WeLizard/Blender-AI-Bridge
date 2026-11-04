# SPDX-License-Identifier: GPL-3.0-or-later
"""Install the addon into a Blender user scripts folder."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

SOURCE = Path(__file__).resolve().parent / "addon" / "blender_ai_bridge"
PROJECT = Path(__file__).resolve().parent


def default_addons_dir(version):
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home())) / "Blender Foundation" / "Blender"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Blender"
    else:
        base = Path.home() / ".config" / "blender"
    return base / version / "scripts" / "addons"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blender-version", default="5.2")
    parser.add_argument("--addons-dir", default="")
    parser.add_argument("--dry-run", action="store_true")
    options = parser.parse_args()

    addons = Path(options.addons_dir) if options.addons_dir else default_addons_dir(options.blender_version)
    destination = addons / "blender_ai_bridge"
    print(f"Source:      {SOURCE}")
    print(f"Destination: {destination}")
    if options.dry_run:
        print("Dry run: nothing written")
        return 0

    addons.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        backup = destination.with_name(destination.name + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
        destination.rename(backup)
        print(f"Previous install moved to {backup.name}")
    shutil.copytree(SOURCE, destination, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    bundled_docs = destination / "docs"
    bundled_docs.mkdir(parents=True, exist_ok=True)
    for path in sorted((PROJECT / "docs").glob("*.md")):
        shutil.copy2(path, bundled_docs / path.name)
    shutil.copy2(PROJECT / "README.md", bundled_docs / "PROJECT_README.md")

    shim = destination / "mcp_server.py"
    config = {
        "mcpServers": {
            "blender_bridge": {
                "command": sys.executable,
                "args": [str(shim)],
            }
        }
    }
    print("Installed. Next:")
    print("  1. Blender > Edit > Preferences > Add-ons > enable 'Blender AI Bridge'")
    print("  2. 3D Viewport > Sidebar (N) > AI > Start Bridge")
    print("  3. Add this to your MCP client (the addon can also copy it):")
    print(json.dumps(config, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
