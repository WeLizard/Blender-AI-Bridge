# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance: owner co-editing under a write lease (BAB-45).

The owner is simulated by real operators and data edits run between agent calls, outside the
bridge's own-write window, so depsgraph handlers attribute them to the owner exactly as in the
live GUI. Agent calls go through the actual registry (tools.call_tool) and authority guard.

Run: blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python tests/lease_coedit_blender.py
"""
import json
import sys
from pathlib import Path

import bpy

ADDON = Path(__file__).resolve().parents[1] / "addon"
sys.path.insert(0, str(ADDON))

import blender_ai_bridge  # noqa: E402
from blender_ai_bridge import principal_auth, server, write_leases  # noqa: E402
from blender_ai_bridge import tools  # noqa: E402

CHECKS = {}
STATE = {"context": None, "nonce": 0}


def check(name, ok, detail=None):
    CHECKS[name] = bool(ok)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f": {detail}"), flush=True)


def call(admin, name, arguments=None):
    with principal_auth.scope(admin), write_leases.scope(STATE["context"]):
        result = tools.call_tool(name, arguments or {})
    # The HTTP handler refreshes the holder's private context after every leased call.
    if STATE["context"]:
        refreshed = write_leases.MANAGER.private_after_write(admin, STATE["context"])
        if refreshed:
            STATE["context"] = refreshed
    return result


def code_of(result):
    if not result.get("isError"):
        return None
    payload = result.get("structuredContent") or {}
    text = json.dumps(result)
    for code in ("LEASE_CONFLICT", "STALE_OBSERVATION", "LEASE_EXPIRED", "LEASE_REQUIRED", "READ_ONLY_SCRIPT_CHANGED_SCENE"):
        if code in text:
            return code
    return payload.get("code") or text[:300]


def acquire(admin):
    observed = call(admin, "observe_write_context", {})["structuredContent"]
    STATE["nonce"] += 1
    nonce = f"coedit-{STATE['nonce']}"
    with principal_auth.scope(admin), write_leases.scope(None, nonce):
        result = tools.call_tool("write_lease_acquire", {"scene_id": observed["scene_id"], "expected_revision": observed["revision"]})
    assert not result.get("isError"), result
    STATE["context"] = write_leases.MANAGER.private_delivery(admin, nonce)


def release(admin):
    call(admin, "write_lease_release", {})
    STATE["context"] = None


def owner(fn):
    """Owner action between agent calls; the UI would evaluate the depsgraph afterwards."""
    fn()
    bpy.context.view_layer.update()


READ_SELECTION = (
    "import bpy, bmesh\n"
    "obj = bpy.data.objects['Suit']\n"
    "if obj.mode == 'EDIT':\n"
    "    bm = bmesh.from_edit_mesh(obj.data)\n"
    "    result = sum(1 for f in bm.faces if f.select)\n"
    "else:\n"
    "    result = sum(1 for p in obj.data.polygons if p.select)\n"
)
WRITE_MATERIAL = (
    "import bpy\n"
    "mat = bpy.data.materials['Carbon']\n"
    "mat.node_tree.nodes['Principled BSDF'].inputs['Roughness'].default_value = {value}\n"
    "bpy.data.objects['Suit'].data.polygons[0].material_index = 1\n"
)


def scene():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj)
    bpy.ops.mesh.primitive_cube_add(size=1)
    suit = bpy.context.active_object
    suit.name = "Suit"
    for name in ("Base", "Carbon"):
        material = bpy.data.materials.new(name)
        material.use_nodes = True
        suit.data.materials.append(material)
    bpy.ops.mesh.primitive_cube_add(size=1, location=(3, 0, 0))
    bpy.context.active_object.name = "Chair"
    bpy.context.view_layer.objects.active = suit
    bpy.context.view_layer.update()
    return suit


def face_handoff(admin, suit):
    import bmesh
    from unittest.mock import patch
    from blender_ai_bridge.tools import script
    bpy.ops.object.select_all(action="DESELECT")
    suit.select_set(True)
    bpy.context.view_layer.objects.active = suit
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_mode(type="FACE")
    bpy.ops.mesh.select_all(action="DESELECT")
    mesh = suit.data
    bm = bmesh.from_edit_mesh(mesh)
    bm.faces.ensure_lookup_table()
    f, g = bm.faces[1], bm.faces[2]
    f.select_set(True)
    edge = f.edges[0]
    edge.smooth = False
    bmesh.update_edit_mesh(mesh)
    bpy.context.view_layer.update()

    def read():
        result = call(admin, "edit_journal", {"live_faces": True, "max_ids": 0})
        assert not result.get("isError"), result
        data = result["structuredContent"]["live_faces"]
        assert data["selected_faces"] == 1 and data["truncated"] and not data["face_ids"]
        return {"object_name": suit.name, "selection_token": data["selection_token"],
                "slot": 1, "material_name": "Carbon"}

    def apply(args):
        return call(admin, "assign_edit_material", args)

    args = read()
    check("material_requires_lease", code_of(apply(args)) == "LEASE_REQUIRED")
    acquire(admin)
    f.select_set(False)
    g.select_set(True)
    check("same_count_reselection_refused", "EDIT_SELECTION_CHANGED" in str(apply(args)) and g.material_index == 0)
    args = read()
    g.material_index = 1
    check("owner_material_refused", "EDIT_SELECTION_CHANGED" in str(apply(args)))
    g.material_index = 0
    args = read()
    g.verts[0].co.z += .05
    check("owner_vertex_refused", "EDIT_SELECTION_CHANGED" in str(apply(args)))
    args = read()
    check("wrong_slot_name_refused", "EDIT_MATERIAL_CHANGED" in str(apply(dict(args, material_name="Base"))))
    from blender_ai_bridge.tools import edit_material
    extra = bpy.data.scenes.new("Shared")
    extra.collection.objects.link(suit)
    try:
        check("shared_scene_refused", "EDIT_SHARED_SCENE" in str(apply(args)))
    finally:
        bpy.data.scenes.remove(extra)
    with patch.object(edit_material, "_checkpoint", side_effect=[None, RuntimeError("undo failure")]):
        check("rollback_on_undo_failure", apply(args).get("isError") and g.material_index == 0)
    owner(lambda: setattr(bpy.data.objects["Chair"].location, "x", 5))
    before = [(face.select, face.hide, face.material_index) for face in bm.faces]
    with patch.object(script, "_snapshot", side_effect=AssertionError("script diff not allowed")):
        result = apply(args)
        check("one_face_changed", result.get("structuredContent", {}).get("changed_faces") == 1, result)
        check("no_selection_or_sharp_change", not edge.smooth and
              [(face.select, face.hide, face.material_index if face != g else 0) for face in bm.faces] == before)
        check("noop_no_undo", apply(read())["structuredContent"]["undo_pushed"] is False)
    args = read()
    release(admin)
    position = tuple(g.verts[0].co)

    def verify_undo(slot):
        current = bmesh.from_edit_mesh(bpy.context.edit_object.data)
        chosen = [face for face in current.faces if face.select]
        return (len(chosen) == 1 and chosen[0].material_index == slot
                and tuple(chosen[0].verts[0].co) == position)

    check("undo_keeps_owner_edit", bpy.ops.ed.undo() == {"FINISHED"} and verify_undo(0))
    check("redo_material", bpy.ops.ed.redo() == {"FINISHED"} and verify_undo(1))
    bpy.ops.object.mode_set(mode="OBJECT")
    acquire(admin)
    check("mode_change_refused", "EDIT_SINGLE_MESH_REQUIRED" in str(apply(args)))
    release(admin)


def main():
    blender_ai_bridge.register()
    server.start()
    try:
        admin = principal_auth.AUTHORITY.authenticate(server.STATE["token"])
        write_leases.set_coedit(False)
        suit = scene()

        # 1. Reads need no lease, even a dead lease context does not fail them.
        result = call(admin, "execute_bpy_script", {"code": READ_SELECTION, "read_only": True})
        check("read_only_without_lease", not result.get("isError"), result)
        mutate = call(admin, "execute_bpy_script", {"code": "import bpy\nbpy.data.objects['Chair'].location.z += 1", "read_only": True})
        check("read_only_mutation_is_reported", code_of(mutate) == "READ_ONLY_SCRIPT_CHANGED_SCENE", mutate)
        bpy.data.objects["Chair"].location.z = 0
        bpy.context.view_layer.update()

        acquire(admin)
        result = call(admin, "execute_bpy_script", {"code": WRITE_MATERIAL.format(value=0.3)})
        check("first_write", not result.get("isError"), result)

        # 2. Owner selects faces in Edit Mode, draws an annotation, scrubs frames while the agent
        #    reads the selection in a loop; then the agent writes the same object again.
        failures = []
        def enter_edit():
            bpy.context.view_layer.objects.active = suit
            bpy.ops.object.mode_set(mode="EDIT")
        owner(enter_edit)
        annotation = bpy.data.annotations.new("OwnerNotes")
        bpy.context.scene.annotation = annotation
        layer = annotation.layers.new("Note")
        frame = layer.frames.new(1)
        for index in range(6):
            owner(lambda: bpy.ops.mesh.select_all(action="SELECT" if index % 2 else "DESELECT"))
            def stroke():
                created = frame.strokes.new()
                created.points.add(3)
            owner(stroke)
            owner(lambda: bpy.context.scene.frame_set(1 + index))
            read = call(admin, "execute_bpy_script", {"code": READ_SELECTION, "read_only": True})
            if read.get("isError"):
                failures.append(code_of(read))
            status = call(admin, "write_lease_status", {})
            if status.get("isError") or status["structuredContent"].get("state") != "active":
                failures.append(("status", status))
        check("read_loop_during_owner_selection", not failures, failures)
        owner(lambda: bpy.ops.object.mode_set(mode="OBJECT"))
        owner(lambda: setattr(bpy.context.view_layer.objects, "active", bpy.data.objects["Chair"]))
        result = call(admin, "execute_bpy_script", {"code": WRITE_MATERIAL.format(value=0.4)})
        check("write_after_owner_selection_rebases", not result.get("isError"), code_of(result))
        status = write_leases.MANAGER.status()
        check("coedit_rebases_counted", status.get("coedit_rebases", 0) >= 1, status)

        # 3. A failed agent call keeps the lease.
        broken = call(admin, "execute_bpy_script", {"code": "raise RuntimeError('agent bug')"})
        check("failed_script_reports_error", broken.get("isError"), broken)
        result = call(admin, "execute_bpy_script", {"code": WRITE_MATERIAL.format(value=0.5)})
        check("lease_survives_failed_call", not result.get("isError"), code_of(result))

        # 4. Real conflicts: owner edits what the agent wrote.
        owner(lambda: setattr(suit, "location", (0, 0, 0.5)))
        result = call(admin, "execute_bpy_script", {"code": WRITE_MATERIAL.format(value=0.6)})
        check("owner_moved_written_object_conflicts", code_of(result) == "LEASE_CONFLICT", code_of(result))
        release(admin)
        acquire(admin)
        result = call(admin, "execute_bpy_script", {"code": WRITE_MATERIAL.format(value=0.6)})
        check("reacquire_after_conflict_writes", not result.get("isError"), code_of(result))
        def owner_material():
            bpy.data.materials["Carbon"].node_tree.nodes["Principled BSDF"].inputs["Roughness"].default_value = 0.9
        owner(owner_material)
        result = call(admin, "execute_bpy_script", {"code": WRITE_MATERIAL.format(value=0.7)})
        check("owner_changed_written_material_conflicts", code_of(result) == "LEASE_CONFLICT", code_of(result))
        release(admin)
        acquire(admin)
        call(admin, "execute_bpy_script", {"code": WRITE_MATERIAL.format(value=0.65)})
        owner(enter_edit)
        def move_vertex():
            import bmesh
            bm = bmesh.from_edit_mesh(suit.data)
            bm.verts.ensure_lookup_table()
            bm.verts[0].co.x += 0.2
            bmesh.update_edit_mesh(suit.data)
        owner(move_vertex)
        read = call(admin, "execute_bpy_script", {"code": READ_SELECTION, "read_only": True})
        check("read_while_owner_edits_geometry", not read.get("isError"), code_of(read))
        result = call(admin, "execute_bpy_script", {"code": WRITE_MATERIAL.format(value=0.7)})
        check("owner_edit_mode_vertex_move_conflicts", code_of(result) == "LEASE_CONFLICT", code_of(result))
        owner(lambda: bpy.ops.object.mode_set(mode="OBJECT"))
        release(admin)

        # 5. Owner edits an unrelated object: stale without co-editing, rebased with it.
        acquire(admin)
        call(admin, "execute_bpy_script", {"code": WRITE_MATERIAL.format(value=0.2)})
        owner(lambda: setattr(bpy.data.objects["Chair"], "location", (3, 1, 0)))
        result = call(admin, "execute_bpy_script", {"code": WRITE_MATERIAL.format(value=0.25)})
        check("unrelated_edit_stale_without_coedit", code_of(result) == "STALE_OBSERVATION", code_of(result))
        write_leases.set_coedit(True)
        result = call(admin, "execute_bpy_script", {"code": WRITE_MATERIAL.format(value=0.25)})
        check("unrelated_edit_rebases_with_coedit", not result.get("isError"), code_of(result))
        owner(lambda: setattr(suit, "location", (0, 0, 1.5)))
        result = call(admin, "execute_bpy_script", {"code": WRITE_MATERIAL.format(value=0.3)})
        check("conflict_even_with_coedit", code_of(result) == "LEASE_CONFLICT", code_of(result))
        release(admin)
        face_handoff(admin, suit)
    finally:
        write_leases.set_coedit(False)
        server.stop()
        blender_ai_bridge.unregister()
    failed = [name for name, ok in CHECKS.items() if not ok]
    print("RESULT " + json.dumps({"checks": len(CHECKS), "failed": failed}), flush=True)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
