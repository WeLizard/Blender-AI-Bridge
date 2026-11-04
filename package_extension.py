# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a Blender extension zip from the addon package."""

from __future__ import annotations

import argparse
import sys
import tomllib
import zipfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent / "addon" / "blender_ai_bridge"
PROJECT = Path(__file__).resolve().parent
OUTPUT = Path(__file__).resolve().parent / "dist"
SKIP = {"__pycache__", ".DS_Store"}
SKIP_SUFFIXES = {".pyc", ".pyo"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(OUTPUT))
    options = parser.parse_args()

    manifest_path = SOURCE / "blender_manifest.toml"
    if not manifest_path.is_file():
        print(f"Missing manifest: {manifest_path}", file=sys.stderr)
        return 1
    manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    for key in ("schema_version", "id", "version", "name", "type", "blender_version_min", "license"):
        if key not in manifest:
            print(f"Manifest is missing '{key}'", file=sys.stderr)
            return 1

    output_dir = Path(options.out)
    output_dir.mkdir(parents=True, exist_ok=True)
    archive = output_dir / f"{manifest['id']}-{manifest['version']}.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(SOURCE.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(SOURCE)
            if any(part in SKIP for part in relative.parts) or path.suffix in SKIP_SUFFIXES:
                continue
            bundle.write(path, relative.as_posix())
        for path in sorted((PROJECT / "docs").glob("*.md")):
            bundle.write(path, f"docs/{path.name}")
        bundle.write(PROJECT / "README.md", "docs/PROJECT_README.md")
    print(f"Built {archive}")
    print(f"Size: {archive.stat().st_size} bytes")
    print("Install in Blender: Edit > Preferences > Get Extensions > Install from Disk…")
    return 0


if __name__ == "__main__":
    sys.exit(main())
