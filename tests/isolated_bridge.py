# SPDX-License-Identifier: GPL-3.0-or-later
"""An isolated background Blender bridge plus a `bab` runner, for end-to-end scripts.

Starts tests/hold_blender.py in `--background --factory-startup --disable-autoexec`
Blender with private discovery, slot, candidate, operations-log and temp folders, so
the owner's running Blender and its discovery records are never touched.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
BLENDER = Path(os.environ.get("BLENDER_EXE") or r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe")
HOLD = PROJECT / "tests" / "hold_blender.py"
CLI = PROJECT / "addon" / "blender_ai_bridge" / "bab_cli.py"
TEMP_ROOT = os.environ.get("BLENDER_AI_BRIDGE_TEST_TEMP") or ("F:\\Temp" if Path("F:\\Temp").is_dir() else None)


class Bridge:
    def __init__(self, root, env, instance):
        self.root, self.env, self.instance = root, env, instance
        self.seconds = []

    def bab(self, *args, key="isolated", stdin=None, timeout=300):
        """Run one `bab` process; returns (exit code, parsed stdout or text, stderr)."""
        started = time.monotonic()
        process = subprocess.run([sys.executable, str(CLI), *args], input=stdin, capture_output=True, text=True,
                                 encoding="utf-8", env={**self.env, "BLENDER_AI_BRIDGE_CLIENT_KEY": key}, timeout=timeout)
        self.seconds.append(round(time.monotonic() - started, 2))
        try:
            payload = json.loads(process.stdout) if process.stdout.strip() else None
        except ValueError:
            payload = process.stdout
        return process.returncode, payload, process.stderr.strip()

    def call(self, tool, arguments=None, *extra, key="isolated"):
        return self.bab("call", tool, "--args-file", "-", *extra, key=key, stdin=json.dumps(arguments or {}))


@contextlib.contextmanager
def isolated_bridge(prefix="bab-isolated-"):
    root = Path(tempfile.mkdtemp(prefix=prefix, dir=TEMP_ROOT))
    env = {key: value for key, value in os.environ.items() if not key.startswith("BLENDER_AI_BRIDGE_")}
    for name, folder in (("DISCOVERY_DIR", "discovery"), ("SLOT_ROOT", "slots"), ("CANDIDATE_ROOT", "candidates")):
        (root / folder).mkdir()
        env["BLENDER_AI_BRIDGE_" + name] = str(root / folder)
    env["BLENDER_AI_BRIDGE_OPERATIONS_LOG"] = str(root / "operations.jsonl")
    (root / "tmp").mkdir()
    env["TEMP"] = env["TMP"] = str(root / "tmp")
    env["PYTHONIOENCODING"] = "utf-8"
    blender = subprocess.Popen(
        [str(BLENDER), "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1", "--python", str(HOLD)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1, env=env)
    try:
        instance = None
        deadline = time.time() + 120
        while time.time() < deadline:
            line = blender.stdout.readline()
            if "BRIDGE_READY" in line:
                instance = line.split()[1]
                break
            if not line and blender.poll() is not None:
                break
        if not instance:
            raise RuntimeError("Blender bridge did not start")
        yield Bridge(root, env, instance)
    finally:
        blender.terminate()
        try:
            blender.wait(timeout=15)
        except subprocess.TimeoutExpired:
            blender.kill()
            blender.wait(timeout=15)
        shutil.rmtree(root, ignore_errors=True)
