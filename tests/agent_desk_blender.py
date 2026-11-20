"""Headless acceptance for agent_desk: workspace ``ws``, overlay layers, Edit Mode journal.

Run: BLENDER_USER_CONFIG=<tmp> blender -b --disable-autoexec --python-exit-code 1 \
     --python tests/agent_desk_blender.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

import bmesh
import bpy

ADDON = Path(__file__).resolve().parents[1] / "addon"
sys.path.insert(0, str(ADDON))


def main():
    from blender_ai_bridge import revision_context
    from blender_ai_bridge.tools import agent_desk, script
    revision_context.initialize("agent-desk-test-epoch")
    checks = {}

    # ---- workspace disabled by default: no `ws` in scripts
    out = script.execute_bpy_script(code="try:\n    ws\n    result = True\nexcept Exception:\n    result = False", no_undo=True)
    checks["ws_absent_without_folder"] = out["success"] and out["result"] is False
    if not checks["ws_absent_without_folder"]:
        print("AGENT_DESK_DEBUG", out["success"], out["result"], out["steps"][0]["error"])

    tmp = tempfile.mkdtemp(prefix="bab_ws_")
    Path(tmp, "helper.py").write_text("import os\nCOUNT = 0\ndef double(x):\n    return 2 * x\n"
                                      "def where():\n    return os.path.basename(ws.root())\n", encoding="utf-8")
    agent_desk.workspace_dir = lambda: os.path.realpath(tmp)

    out = script.execute_bpy_script(code="m = ws.load('helper'); result = [m.double(21), m.where()]", no_undo=True)
    checks["module_loads_with_full_python"] = out["success"] and out["result"] == [42, os.path.basename(tmp)]
    out = script.execute_bpy_script(code="ws.write_json('d/x.json', {'a': [1, 2]}); result = ws.read_json('d/x.json')",
                                    no_undo=True)
    checks["json_roundtrip_inside"] = out["success"] and out["result"] == {"a": [1, 2]}
    out = script.execute_bpy_script(code="ws.read_text('../outside.txt')", no_undo=True)
    checks["path_escape_refused"] = (not out["success"]) and "AGENT_WORKSPACE_PATH" in (out["steps"][0]["error"] or "")
    out = script.execute_bpy_script(code="ws.read_text('C:/Windows/win.ini')", no_undo=True)
    checks["absolute_path_refused"] = not out["success"]
    out = script.execute_bpy_script(code="open('x.txt')", no_undo=True)
    checks["sandbox_still_blocks_open"] = (not out["success"]) and "SandboxError" in (out["steps"][0]["error"] or "")
    script.execute_bpy_script(code="ws.state['n'] = ws.state.get('n', 0) + 1", no_undo=True)
    out = script.execute_bpy_script(code="ws.state['n'] += 1; result = ws.state['n']", no_undo=True)
    checks["state_persists_between_calls"] = out["success"] and out["result"] == 2
    mod1 = agent_desk.WORKSPACE.load("helper")
    Path(tmp, "helper.py").write_text("def double(x):\n    return 3 * x\n", encoding="utf-8")
    os.utime(Path(tmp, "helper.py"), (1, 1))
    mod2 = agent_desk.WORKSPACE.load("helper")
    checks["module_reloads_on_change"] = mod1 is not mod2 and mod2.double(2) == 6

    # ---- overlay: edges resolve to lifted world segments, no scene change
    bpy.ops.mesh.primitive_cube_add(size=2, location=(5, 0, 0))
    cube = bpy.context.active_object
    cube.name = "DeskCube"
    before = (len(bpy.data.objects), tuple(cube.location), cube.data.vertices[0].co.copy())
    res = agent_desk.overlay_draw(layer="seams", object="DeskCube", edges=[0, 1, 2], labels=[{"at": [5, 0, 1], "text": "A"}])
    checks["overlay_counts"] = res["segments"] == 3 and res["labels"] == 1
    seg = agent_desk._LAYERS["seams"]["segments"]
    checks["overlay_world_space"] = all(abs(p[0] - 5) <= 1.01 for p in seg)
    agent_desk.overlay_draw(layer="seams", segments=[[[0, 0, 0], [1, 1, 1]]], replace=False)
    checks["overlay_append"] = agent_desk.overlay_list()["layers"][0]["segments"] == 4
    try:
        agent_desk.overlay_draw(layer="bad", object="DeskCube", edges=[999])
        checks["overlay_bad_index_refused"] = False
    except Exception:
        checks["overlay_bad_index_refused"] = True
    # faces: quads fan-triangulated with one color per face, count mismatch refused
    res = agent_desk.overlay_draw(layer="heat", object="DeskCube", faces=[0, 1],
                                  face_colors=[[1, 0, 0, 0.5], [0, 0, 1]])
    heat = agent_desk._LAYERS["heat"]
    checks["overlay_faces_triangles"] = res["triangles"] == 4 and len(heat["tri_colors"]) == 12
    checks["overlay_face_colors"] = heat["tri_colors"][0] == (1.0, 0.0, 0.0, 0.5) and heat["tri_colors"][-1] == (0.0, 0.0, 1.0, 1.0)
    try:
        agent_desk.overlay_draw(layer="bad", object="DeskCube", faces=[0, 1], face_colors=[[1, 0, 0]])
        checks["overlay_face_color_count_refused"] = False
    except Exception:
        checks["overlay_face_color_count_refused"] = True
    checks["overlay_untouched_scene"] =(len(bpy.data.objects), tuple(cube.location), cube.data.vertices[0].co.copy()) == before
    agent_desk.overlay_clear()
    checks["overlay_cleared"] = agent_desk.overlay_list()["layers"] == []

    # ---- journal: selection and seam diffs in Edit Mode
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(cube.data)
    for e in bm.edges:
        e.select = False
        e.seam = False
    agent_desk.journal_tick()  # baseline
    bm.edges.ensure_lookup_table()
    bm.edges[3].select = True
    bm.edges[4].select = True
    bm.edges[5].seam = True
    agent_desk.journal_tick()
    log = agent_desk.edit_journal()
    edit = [e for e in log["entries"] if e["kind"] == "edit"]
    checks["journal_edit_entry"] = len(edit) == 1
    checks["journal_sel_added"] = bool(edit) and edit[0]["sel"]["added"] == [3, 4] and edit[0]["sel"]["total"] == 2
    checks["journal_seam_added"] = bool(edit) and edit[0]["seam"]["added"] == [5]
    checks["journal_bbox"] = bool(edit) and edit[0]["sel"]["added_bbox"]["min"][0] >= 3.99
    agent_desk.journal_tick()
    checks["journal_quiet_without_change"] = agent_desk.edit_journal(since=log["last_seq"])["entries"] == []
    bm.edges[3].select = False
    agent_desk.journal_tick()
    nxt = agent_desk.edit_journal(since=log["last_seq"])["entries"]
    checks["journal_removed"] = len(nxt) == 1 and nxt[0]["sel"]["removed"] == [3]
    bpy.ops.object.mode_set(mode="OBJECT")
    agent_desk.journal_tick()
    checks["journal_idle_outside_edit"] = agent_desk.edit_journal()["watching"] is None

    # ---- built-in ws_lib: seams module (islands, symmetry, trial unwrap, heatmap)
    ws = agent_desk.WORKSPACE
    checks["ws_lib_listed"] = "seams" in ws.modules()["builtin"]
    s = ws.load("seams")
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=4, y_subdivisions=4, size=2, location=(0, 0, 0))
    grid = bpy.context.active_object
    grid.name = "SeamGrid"
    checks["seams_plane_is_disk"] = [(r["faces"], r["disk"]) for r in s.islands("SeamGrid")] == [(16, True)]
    me = grid.data
    across = [e.index for e in me.edges
              if all(abs(me.vertices[v].co.y) < 1e-6 for v in e.vertices)]
    rows = s.islands("SeamGrid", cut=across)
    checks["seams_cut_splits_in_two_disks"] = [(r["faces"], r["disk"]) for r in rows] == [(8, True), (8, True)]
    one = next(e for e in me.edges if all(me.vertices[v].co.y < -0.1 for v in e.vertices))
    one.use_seam = True
    asym = s.asymmetric("SeamGrid")
    checks["seams_asymmetric_found"] = asym["minus"] == [one.index] and asym["plus"] == [] and asym["no_partner"] == 0
    marked = s.mark_mirror("SeamGrid")
    after = s.asymmetric("SeamGrid")
    checks["seams_mark_mirror"] = marked["count"] == 1 and after["minus"] == [] and after["plus"] == []
    bpy.ops.mesh.primitive_cylinder_add(vertices=8, end_fill_type="NOTHING", location=(0, 4, 0))
    bpy.context.active_object.name = "SeamTube"
    tube = s.islands("SeamTube")
    checks["seams_tube_not_disk"] = len(tube) == 1 and tube[0]["borders"] == 2 and not tube[0]["disk"]
    job = s.trial("SeamGrid", cut=across)["job"]
    import time as _time
    deadline = _time.time() + 240
    res = s.trial_result(job)
    while res.get("running") and _time.time() < deadline:
        _time.sleep(1)
        res = s.trial_result(job)
    checks["seams_trial_unwraps"] = (res.get("islands") == 2 and res.get("failed") == []
                                     and all(r.get("area", 9) < 1.05 for r in res.get("rows", [])))
    if not checks["seams_trial_unwraps"]:
        print("AGENT_DESK_DEBUG trial", json.dumps(res)[:1500])
    heat = s.heatmap(job, "SeamGrid")
    checks["seams_heatmap_faces"] = heat["triangles"] == 32
    agent_desk.overlay_clear()

    print("AGENT_DESK_CHECKS " + json.dumps(checks, sort_keys=True))
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        print("AGENT_DESK_FAIL " + json.dumps(failed))
        sys.exit(1)
    print("AGENT_DESK_OK")


main()
