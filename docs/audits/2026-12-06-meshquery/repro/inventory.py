"""Инвентарь реестра инструментов (repro из аудита 2026-12-06, §2).

As-received версия — `repro/registry_inventory_run/inventory.py` (sha256 `d92a174ac1aa…`);
здесь путь к репозиторию берётся из `BAB_REPO`.

    BLENDER_USER_EXTENSIONS="$(mktemp -d)" blender --background --disable-autoexec \
      --python-exit-code 1 --python docs/audits/2026-12-06-meshquery/repro/inventory.py

Замер аудита на `b27bf0b`: 167 add-on + 6 proxy = 173 инструмента,
`schema_json_characters` = 161 440. Символы — не метрика контекста модели:
пересчёт в токены открыт как BAB-60.
"""
import json
import os
import sys
from pathlib import Path

REPO = Path(os.environ.get("BAB_REPO", Path(__file__).resolve().parents[4]))
OUT = Path(os.environ.get("BAB_OUT", str(Path(__file__).resolve().parent / "registry_inventory.json")))
sys.path.insert(0, str(REPO / "addon"))

import bpy

from blender_ai_bridge.mcp_server import PROXY_TOOLS
from blender_ai_bridge.tools import list_tools

addon = list_tools()
proxy = PROXY_TOOLS
data = {"blender": bpy.app.version_string, "addon_count": len(addon), "proxy_count": len(proxy),
        "all_names": sorted({item["name"] for item in addon + proxy}),
        "schema_json_characters": len(json.dumps(addon + proxy))}
OUT.write_text(json.dumps(data, indent=2), encoding="utf-8")
print(json.dumps(data))
