# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the real local save operation on an isolated document, then read the result."""

import sys
import tempfile
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lease_coedit_blender import (
    acquire,
    blender_ai_bridge,
    call,
    principal_auth,
    release,
    server,
    tools,
)


def main(folder):
    assert bpy.app.background and not bpy.data.filepath
    name = folder / "Проба сохранения.blend"
    assert bpy.ops.wm.save_as_mainfile(filepath=str(name)) == {"FINISHED"}
    blender_ai_bridge.register()
    server.start()
    try:
        admin = principal_auth.AUTHORITY.authenticate(server.STATE["token"])
        assert "save_current_blend" in {x["name"] for x in tools.list_tools()}
        bpy.context.scene["save_probe"] = "checked in second read"
        bpy.context.view_layer.update()
        observe = lambda: call(admin, "observe_write_context")["structuredContent"]
        state = observe()
        assert state["filepath"] == str(name) and len(state["file_token"]) == 64
        args = dict(
            expected_filepath=state["filepath"],
            expected_revision=state["revision"],
            file_token=state["file_token"],
            confirm=True,
        )
        run = lambda **changes: call(admin, "save_current_blend", {**args, **changes})
        assert "LEASE_REQUIRED" in str(run())
        acquire(admin)
        try:
            for case in [
                dict(confirm=False),
                dict(confirm="true"),
                dict(confirm=None),
                dict(extra="extra"),
                dict(expected_filepath=str(folder / "other.blend")),
                dict(expected_revision="wrong"),
                dict(file_token="1" * 64),
            ]:
                result = run(**case)
                assert result.get("isError"), result
                assert observe()["file_token"] == args["file_token"]
            result = run()
            assert not result.get("isError"), result
            data = result["structuredContent"]["data"]
            assert data["scope"] == "entire_document" and data["filepath"] == str(name)
            assert data["byte_size"] == name.stat().st_size > 0
            assert (
                data["file_token_after"]
                == observe()["file_token"]
                != args["file_token"]
            )
            assert run().get("isError")
            assert not (folder / "other.blend").exists()
        finally:
            release(admin)
    finally:
        server.stop()
        blender_ai_bridge.unregister()
    del bpy.context.scene["save_probe"]
    assert bpy.ops.wm.open_mainfile(filepath=str(name), load_ui=False) == {"FINISHED"}
    assert bpy.context.scene["save_probe"] == "checked in second read"
    print(
        "PASS save_current_blend: lease, refusal cases, full document, replay, reopen"
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="bridge-save-") as tmp:
        main(Path(tmp))
