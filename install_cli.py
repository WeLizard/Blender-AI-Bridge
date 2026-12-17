# SPDX-License-Identifier: GPL-3.0-or-later
"""Install the `bab` command: small launchers that run bab_cli.py with this Python.

Writes `bab` (POSIX shell, also Git Bash), `bab.ps1` (PowerShell) and, on Windows,
`bab.cmd` (cmd.exe) into a folder on PATH. Default folder: this Python's Scripts
directory. The launchers point at an existing bab_cli.py; nothing else is copied.
"""

from __future__ import annotations

import argparse
import os
import sys
import sysconfig
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
DEFAULT_SOURCE = PROJECT / "addon" / "blender_ai_bridge" / "bab_cli.py"
MARKER = "Blender AI Bridge bab launcher"


def launchers(python, cli):
    posix_python = python.replace("\\", "/")
    posix_cli = cli.replace("\\", "/")
    return {
        "bab": f'#!/bin/sh\n# {MARKER}\nexec "{posix_python}" "{posix_cli}" "$@"\n',
        "bab.ps1": f"# {MARKER}\n& '{python}' '{cli}' @args\nexit $LASTEXITCODE\n",
        "bab.cmd": f'@echo off\r\nrem {MARKER}\r\n"{python}" "{cli}" %*\r\n',
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", default=sysconfig.get_path("scripts"), help="folder on PATH (default: this Python's Scripts)")
    parser.add_argument("--source", default=str(DEFAULT_SOURCE),
                        help="bab_cli.py to run: the repository copy (default) or an installed add-on's copy")
    parser.add_argument("--dry-run", action="store_true")
    options = parser.parse_args()
    source = Path(options.source).resolve()
    if not (source.is_file() and source.with_name("bridge_client.py").is_file()):
        parser.error(f"{source} needs bridge_client.py next to it")
    destination = Path(options.dest)
    files = launchers(str(Path(sys.executable).resolve()), str(source))
    if os.name != "nt":
        files.pop("bab.cmd")
    for name, text in files.items():
        path = destination / name
        if path.exists() and MARKER not in path.read_text(encoding="utf-8", errors="replace"):
            parser.error(f"{path} exists and is not a bab launcher; choose another --dest")
        print(("would write " if options.dry_run else "write ") + str(path))
        if not options.dry_run:
            destination.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="")
            if name == "bab":
                path.chmod(0o755)
    on_path = any(Path(item).resolve() == destination.resolve() for item in os.environ.get("PATH", "").split(os.pathsep) if item)
    print(f"bab -> {source}")
    if not on_path:
        print(f"note: {destination} is not on PATH; add it or pass --dest")
    return 0


if __name__ == "__main__":
    sys.exit(main())
