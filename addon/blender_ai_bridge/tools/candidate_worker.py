# SPDX-License-Identifier: GPL-3.0-or-later
"""Fixed child entrypoint. Never accepts Python, commands or expressions."""
import json
from pathlib import Path
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
import candidate_state as state
import candidate_store as journal


def main():
    import bpy
    args = sys.argv[sys.argv.index("--") + 1:]
    if len(args) != 1:
        raise ValueError("Expected exactly one owned config path")
    config_path = Path(args[0]).resolve()
    config = journal.read_json(config_path)
    directory = config_path.parent
    key = bytes.fromhex(config["job_secret"])
    result = {"job_id": config["job_id"], "nonce": config["nonce"],
              "config_sha256": journal.sha(config_path), "ok": False}
    try:
        snapshot = directory / "source.blend"
        if journal.sha(snapshot) != config["snapshot_sha256"]:
            raise ValueError("Snapshot hash mismatch")
        if bpy.ops.wm.open_mainfile(filepath=str(snapshot), load_ui=False, use_scripts=False) != {"FINISHED"}:
            raise ValueError("Snapshot open was cancelled")
        before = state.collect(bpy)
        if state.digest(before) != state.digest(config["before"]):
            raise ValueError("Snapshot state differs from source manifest")
        obj = bpy.data.objects[config["target"]]
        obj.location = tuple(float(a) + float(b) for a, b in zip(obj.location, config["delta_xyz"]))
        bpy.context.view_layer.update()
        candidate = directory / "candidate.blend"
        if candidate.exists():
            raise ValueError("Candidate already exists")
        if bpy.ops.wm.save_as_mainfile(filepath=str(candidate), copy=True) != {"FINISHED"}:
            raise ValueError("Candidate save was cancelled")
        if bpy.ops.wm.open_mainfile(filepath=str(candidate), load_ui=False, use_scripts=False) != {"FINISHED"}:
            raise ValueError("Candidate reopen was cancelled")
        # Re-fetch all IDs after opening; independent pure verifier derives the
        # allowed state from the authenticated before state and typed delta.
        after = state.collect(bpy)
        report = state.verify_translation(config["before"], after, config["target"], config["delta_xyz"])
        result.update({"ok": report["verified"], "after": after, "measurement": report,
                       "candidate_sha256": journal.sha(candidate), "candidate_size": candidate.stat().st_size})
        if not report["verified"]:
            raise ValueError("Saved candidate did not match the independently derived state")
    except Exception as exc:
        result.update({"ok": False, "error": f"{type(exc).__name__}: {exc}",
                       "traceback": traceback.format_exc(limit=8)})
        raise
    finally:
        journal.atomic(directory / "result.json", journal.signed(result, key))
    print("CANDIDATE_VERIFIED", json.dumps({"job_id": result["job_id"], "sha256": result["candidate_sha256"]}), flush=True)


if __name__ == "__main__":
    main()
