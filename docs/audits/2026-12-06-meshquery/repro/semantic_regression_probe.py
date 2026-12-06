"""Воспроизведение дефектов MeshQuery из аудита 2026-12-06 (BAB-53, BAB-54).

Оригинал — `MeshQuery_Audit_Evidence_2026-12-06.json` -> `artifacts[]`,
`semantic_regression_probe.py` (sha256 `0464956b3308…`); адаптированы только пути.
Скрипт создаёт одноразовую синтетическую сцену, пользовательские данные не трогает.

Запуск (флаги AGENTS.md, изолированные расширения):

    BLENDER_USER_EXTENSIONS="$(mktemp -d)" blender --background \
      --disable-autoexec --python-exit-code 1 --python \
      docs/audits/2026-12-06-meshquery/repro/semantic_regression_probe.py

Ожидание на `b27bf0b`: `all_targeted_bugs_reproduced: true`. После BAB-53/BAB-54
ожидания меняются на обратные в `tests/mesh_query_blender.py`, а этот скрипт остаётся
свидетельством того, что именно было сломано.
"""
import json
import os
import sys
from pathlib import Path

REPO = Path(os.environ.get("BAB_REPO", Path(__file__).resolve().parents[4]))
OUT = Path(os.environ.get("BAB_OUT", str(Path(__file__).resolve().parent / "semantic_regression_probe.json")))
sys.path.insert(0, str(REPO / "addon"))

import bpy

import blender_ai_bridge
from blender_ai_bridge import principal_auth, server
from blender_ai_bridge.tools import call_tool

bpy.ops.wm.read_factory_settings(use_empty=True)
me = bpy.data.meshes.new("AuditTwoFaces")
me.from_pydata([(0, 0, 0), (1, 0, 0), (2, 0, 0), (0, 1, 0), (1, 1, 0), (2, 1, 0)], [], [(0, 1, 4, 3), (1, 2, 5, 4)])
me.update()
ob = bpy.data.objects.new("AuditTwoFaces", me)
bpy.context.scene.collection.objects.link(ob)
skin = bpy.data.materials.new("AuditSkin")
me.materials.append(skin)

blender_ai_bridge.register()
server.start()
reader = principal_auth.AUTHORITY.authenticate(principal_auth.AUTHORITY.grant("reader")["credential"])


def call(name, args):
    with principal_auth.scope(reader):
        result = call_tool(name, args)
    payload = result.get("structuredContent", {})
    data = payload.get("data", payload)
    if result.get("isError"):
        raise RuntimeError(json.dumps(result, default=str))
    return data


def snap():
    return call("mesh_snapshot", {"object_id": ob.name})


def query(s, target, filters):
    data = call("mesh_query", {"snapshot_id": s["snapshot_id"], "target": target, "filters": filters})
    return {k: data.get(k) for k in ("total_matched", "ids", "warnings")}


report = {"head": "b27bf0b9521b23536f2163b01e90138fdf77b33d", "blender": bpy.app.version_string,
          "scene": "synthetic two adjacent quads; no user scene opened or saved"}
try:
    s0 = snap()
    edge_absent = query(s0, "edges", {"material_name": "DefinitelyAbsent"})
    face_absent = query(s0, "faces", {"material_name": "DefinitelyAbsent"})
    report["edge_material_filter"] = {"edges_absent_material": edge_absent, "faces_control": face_absent,
                                      "bug_reproduced": edge_absent["total_matched"] == len(me.edges) and face_absent["total_matched"] == 0}

    skin.name = "AuditRenamedSkin"
    s1 = snap()
    old_label = query(s0, "faces", {"part_label": "mat:AuditSkin"})
    current_name_old_snapshot = query(s0, "faces", {"material_name": "AuditRenamedSkin"})
    current_name_fresh = query(s1, "faces", {"material_name": "AuditRenamedSkin"})
    report["material_rename_stale"] = {"old_label_query": old_label,
        "new_name_old_snapshot": current_name_old_snapshot, "new_name_fresh_snapshot": current_name_fresh,
        "all_snapshot_hashes_equal": s0["hashes"] == s1["hashes"],
        "bug_reproduced": old_label["total_matched"] == 2 and not old_label["warnings"] and current_name_old_snapshot["total_matched"] == 0 and current_name_fresh["total_matched"] == 2}

    nail = bpy.data.materials.new("AuditNail")
    me.materials.append(nail)
    me.polygons[0].material_index = 1
    me.update()
    s2 = snap()
    before_slot = query(s1, "faces", {"material_slot": 1})
    after_slot = query(s2, "faces", {"material_slot": 1})
    before_boundary = query(s1, "edges", {"is_part_boundary": True})
    after_boundary = query(s2, "edges", {"is_part_boundary": True})
    report["material_reassignment_stale"] = {"slot_old_snapshot": before_slot, "slot_fresh_snapshot": after_slot,
        "boundary_old_snapshot": before_boundary, "boundary_fresh_snapshot": after_boundary,
        "all_snapshot_hashes_equal": s1["hashes"] == s2["hashes"],
        "bug_reproduced": before_slot["total_matched"] == 0 and after_slot["total_matched"] == 1 and not before_slot["warnings"] and before_boundary["total_matched"] == 0 and after_boundary["total_matched"] == 1}

    fs = me.attributes.new(".sculpt_face_set", "INT", "FACE")
    fs.data[1].value = 7
    me.update()
    s3 = snap()
    before_set = query(s2, "faces", {"face_set": 7})
    after_set = query(s3, "faces", {"face_set": 7})
    report["face_set_stale"] = {"old_snapshot": before_set, "fresh_snapshot": after_set,
        "all_snapshot_hashes_equal": s2["hashes"] == s3["hashes"],
        "bug_reproduced": before_set["total_matched"] == 0 and after_set["total_matched"] == 1 and not before_set["warnings"]}

    report["all_targeted_bugs_reproduced"] = all(v["bug_reproduced"] for v in report.values() if isinstance(v, dict) and "bug_reproduced" in v)
    OUT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
finally:
    blender_ai_bridge.unregister()
