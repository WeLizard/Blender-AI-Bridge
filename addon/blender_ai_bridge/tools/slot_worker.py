# SPDX-License-Identifier: GPL-3.0-or-later
"""Factory-only persistent slot bootstrap. Its sole descendant is itself."""
import json
import os
from pathlib import Path
import sys
import threading
import time


def main():
    import bpy

    config = json.loads(
        Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8")
    )
    if not bpy.app.background:
        raise ValueError("BACKGROUND_REQUIRED")
    directory = Path(config["directory"])
    sys.path.insert(0, config["addon_root"])
    from blender_ai_bridge.tools import slots, slot_jobs, slot_snapshot, heavy_admission
    from blender_ai_bridge.tools.candidate_store import sha

    snapshot = directory / "source.blend"
    if sha(snapshot) != config["snapshot_sha256"]:
        raise ValueError("SNAPSHOT_INTEGRITY_ERROR")
    if bpy.ops.wm.open_mainfile(
        filepath=str(snapshot), load_ui=False, use_scripts=False
    ) != {"FINISHED"}:
        raise ValueError("SNAPSHOT_OPEN_CANCELLED")
    manifest = config.get("bundle_manifest")
    if manifest is None:
        original = Path(config["source_origin"])
        manifest = slot_snapshot.freeze_images(
            directory, config["limits"], original.parent
        )
    slot_snapshot.pack_bundle(directory, manifest)
    if bpy.ops.wm.save_as_mainfile(
        filepath=str(directory / "working.blend"), check_existing=False
    ) != {"FINISHED"}:
        raise ValueError("SLOT_FINALIZATION_FAILED")
    slots.child_config(config)
    from blender_ai_bridge import server, execution

    # No owner preferences or registered third-party addons. Registry imported from this package only.
    server.start()
    metadata = {
        "pid": os.getpid(),
        "instance_id": server.STATE["instance_id"],
        "port": server.STATE["port"],
    }
    heavy_admission.request(config["control"], "ready", metadata)
    stop = threading.Event()

    def watchdog():
        last = time.monotonic()
        while not stop.wait(0.5):
            try:
                response = heavy_admission.request(config["control"], "ping")
                if not response.get("alive"):
                    os._exit(0)
                config["expires_at"] = response["expires_at"]
                last = time.monotonic()
            except Exception:
                if time.monotonic() - last > config["watchdog_seconds"]:
                    os._exit(74)

    watchdog_thread = threading.Thread(
        target=watchdog, name="bridge-slot-watchdog", daemon=True
    )
    watchdog_thread.start()
    try:
        while True:
            execution.pump_once()
            slot_jobs.tick()
            time.sleep(0.01)
    finally:
        stop.set()
        watchdog_thread.join(timeout=4)
        server.stop()


if __name__ == "__main__":
    main()
