"""Снимок `mesh_snapshot` по всем мешам GLB (repro из аудита 2026-12-06, §3).

As-received версия — `repro/integration_test_run/neyri_probe.py` (sha256 `05bff086cb9b…`);
здесь только пути вынесены в окружение. Требуется `BAB_GLB` — путь к модели без разметки.

    BAB_GLB=/path/to/model.glb BLENDER_USER_EXTENSIONS="$(mktemp -d)" blender --background \
      --disable-autoexec --python-exit-code 1 --python \
      docs/audits/2026-12-06-meshquery/repro/neyri_probe.py

На исходной Нейри (16 meshes, 38 186 tris) аудит получил 17 частей и
`part_confidence` = 0.5 у всех: единственное происхождение — `material_slot`.
"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(os.environ.get("BAB_REPO", Path(__file__).resolve().parents[4]))
ASSET = os.environ.get("BAB_GLB", "")
OUT = Path(os.environ.get("BAB_OUT", str(Path(__file__).resolve().parent / "neyri_snapshot_probe.json")))
SKIP = os.environ.get("BAB_SKIP_MESH", "Neiri_Body")
if not ASSET or not Path(ASSET).is_file():
    raise SystemExit("set BAB_GLB to a readable .glb path (model without annotations)")

sys.path.insert(0, str(REPO / "addon"))

import bpy

import blender_ai_bridge
from blender_ai_bridge import principal_auth, server
from blender_ai_bridge.tools import call_tool

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=str(ASSET))
blender_ai_bridge.register()
server.start()
reader = principal_auth.AUTHORITY.authenticate(principal_auth.AUTHORITY.grant("reader")["credential"])
rows = []
try:
    for ob in bpy.context.scene.objects:
        if ob.type != "MESH" or ob.name == SKIP:
            continue
        started = time.perf_counter()
        with principal_auth.scope(reader):
            res = call_tool("mesh_snapshot", {"object_id": ob.name})
        payload = res.get("structuredContent", {})
        d = payload.get("data", payload)
        rows.append({"name": ob.name, "seconds": round(time.perf_counter() - started, 4), "error": bool(res.get("isError")),
                     "counts": d.get("counts"), "parts": d.get("parts"), "bounds_world": d.get("bounds_world"),
                     "errors": payload.get("errors", [])})
    report = {"blender": bpy.app.version_string, "source": str(ASSET),
              "sha256": hashlib.sha256(Path(ASSET).read_bytes()).hexdigest(),
              "annotations_supplied": False, "scene_saved": False, "objects": rows}
    OUT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
finally:
    blender_ai_bridge.unregister()
