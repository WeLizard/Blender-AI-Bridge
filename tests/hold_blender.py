# SPDX-License-Identifier: GPL-3.0-or-later
"""Keep a headless Blender bridge alive for the MCP end-to-end test."""

import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import blender_ai_bridge  # noqa: E402
from blender_ai_bridge import execution, server  # noqa: E402


def main():
    blender_ai_bridge.register()
    started = server.start()
    print("BRIDGE_READY", started["instance_id"], started["port"], flush=True)
    try:
        while True:
            execution.pump_once()
            time.sleep(0.01)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
        blender_ai_bridge.unregister()


if __name__ == "__main__":
    main()
