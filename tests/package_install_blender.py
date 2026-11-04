# SPDX-License-Identifier: GPL-3.0-or-later
"""Install a built Bridge ZIP into an isolated extension repository on F:."""

import argparse
import importlib
import json
from pathlib import Path
import sys

import bpy


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--zip", type=Path, required=True)
    parser.add_argument("--outdir", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    output = args.outdir.resolve()
    if output.drive.upper() != "F:":
        raise AssertionError("Isolated install output must be on F:")
    repository = output / "extensions"
    repository.mkdir(parents=True, exist_ok=False)
    repo = bpy.context.preferences.extensions.repos.new(
        name="Bridge isolated validation",
        module="bridge_package_test",
        custom_directory=str(repository),
        remote_url="",
        source="USER",
    )
    result = bpy.ops.extensions.package_install_files(
        repo=repo.module, filepath=str(args.zip.resolve()), enable_on_install=True
    )
    assert result == {"FINISHED"}, result
    module = importlib.import_module("bl_ext." + repo.module + ".blender_ai_bridge")
    assert Path(module.__file__).resolve().is_relative_to(repository)
    tools = importlib.import_module(module.__name__ + ".tools")
    count = len(tools.list_tools())
    assert count == 110, count
    print("BRIDGE_PACKAGE_INSTALL_OK", json.dumps({
        "blender": bpy.app.version_string,
        "module": module.__name__,
        "tool_count": count,
        "source": module.__file__,
    }))


if __name__ == "__main__":
    main()
