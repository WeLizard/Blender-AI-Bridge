"""Factory-only native runner. Every owned Blender launch is asserted before Popen."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("script")
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()
    script = (ROOT / args.script).resolve()
    if ROOT / "tests" not in script.parents:
        raise ValueError("Only project test scripts are allowed")
    binary = shutil.which("blender")
    if not binary:
        raise RuntimeError("Blender binary unavailable")
    directory = (
        ROOT / ".studio-cache" / "s2-20261104" / (script.stem + "-" + uuid.uuid4().hex)
    )
    directory.mkdir(parents=True)
    env = dict(
        os.environ,
        TEMP="F:/Temp",
        TMP="F:/Temp",
        S2_TEST_ROOT=str(directory),
        S2_TEST_PYTHON=sys.executable,
    )
    for key, folder in (
        ("BLENDER_USER_CONFIG", "config"),
        ("BLENDER_USER_SCRIPTS", "scripts"),
        ("BLENDER_USER_DATAFILES", "datafiles"),
        ("BLENDER_AI_BRIDGE_DISCOVERY_DIR", "discovery"),
        ("BLENDER_AI_BRIDGE_CANDIDATE_ROOT", "candidates"),
        ("BLENDER_AI_BRIDGE_SLOT_ROOT", "slots"),
    ):
        env[key] = str(directory / folder)
    env["BLENDER_BRIDGE_COMFY_URL"] = "http://127.0.0.1:9"
    command = [
        binary,
        "--background",
        "--factory-startup",
        "--disable-autoexec",
        "--python-exit-code",
        "1",
        "--python",
        str(script),
    ]
    for flag in (
        "--background",
        "--factory-startup",
        "--disable-autoexec",
        "--python-exit-code",
    ):
        assert flag in command
    assert command[command.index("--python-exit-code") + 1] == "1"
    with (directory / "native.log").open("wb") as stream:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        try:
            code = process.wait(timeout=args.timeout)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            raise
    result = {
        "directory": str(directory),
        "pid": process.pid,
        "exit_code": code,
        "flags_verified": True,
    }
    (directory / "runner.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result))
    print((directory / "native.log").read_text(errors="replace")[-18000:])
    return code


if __name__ == "__main__":
    raise SystemExit(main())
