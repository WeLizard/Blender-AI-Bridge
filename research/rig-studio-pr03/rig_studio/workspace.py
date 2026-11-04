"""Explicit four-view Blender workspace; never copies scene objects."""
from . import core

WORKSPACE_TAG = "rig_studio_workspace_v1"


def _reorder_workspace_to_back(context, window, workspace, bpy):
    # Workspace activation is deferred by Blender, so explicitly override the
    # active workspace while asking Blender to reorder the newly created one.
    with context.temp_override(window=window, workspace=workspace):
        operator = bpy.ops.workspace.reorder_to_back
        if not operator.poll():
            core.fail("context", "Blender cannot reorder the Rig Studio workspace")
        status = operator()
        # Blender 5.2 returns INTERFACE because the UI update is deferred.
        if not ("INTERFACE" in status or "FINISHED" in status):
            core.fail("host_error", "Rig Studio workspace could not be moved to the last tab")


def _frame_target(context, profile):
    from mathutils import Vector
    if profile is None or "model" not in profile["settings"]:
        return context.scene.cursor.location.copy(), 5.0
    from . import model
    object_map = model.authoring_uuid_map(profile, context)
    body = [object_map[item["uuid"]] for item in profile["settings"]["model"]["source"]["objects"]
            if item["role"] == "body" and item["uuid"] in object_map]
    if not body:
        return context.scene.cursor.location.copy(), 5.0
    lower = Vector((float("inf"),) * 3)
    upper = Vector((float("-inf"),) * 3)
    for obj in body:
        for vertex in obj.data.vertices:
            world = obj.matrix_world @ vertex.co
            for index in range(3):
                lower[index] = min(lower[index], world[index])
                upper[index] = max(upper[index], world[index])
    return (lower + upper) / 2, max((upper - lower).length * 1.5, 0.1)


def open_workspace(context, profile=None):
    import bpy
    from mathutils import Vector
    if bpy.app.background or context.window is None:
        core.fail("context", "Four-view workspace requires an interactive Blender window")
    window = context.window
    scene = window.scene
    center, distance = _frame_target(context, profile)
    owned = [workspace for workspace in bpy.data.workspaces if workspace.get(WORKSPACE_TAG) == 1]
    if len(owned) > 1:
        core.fail("ownership", "Multiple Rig Studio workspaces exist")
    if owned:
        workspace = owned[0]
        screen = workspace.screens[0] if workspace.screens else None
        area = next((area for area in screen.areas if area.type == "VIEW_3D"), None) if screen else None
        if area is None or not area.spaces.active.region_quadviews:
            core.fail("ownership", "Owned workspace lost its four-view layout")
        window.workspace = workspace
        window.scene = scene
        return {"workspace": workspace.name, "reused": True, "views": 4,
                "scene": scene.name, "activation_pending": window.workspace != workspace}
    if context.area is None or context.area.type != "VIEW_3D":
        core.fail("context", "Open Rig Studio from a 3D Viewport")
    previous = window.workspace
    before = set(bpy.data.workspaces)
    workspace = None
    try:
        # Blender owns the screen duplication. All editors continue to use the same scene.
        if not bpy.ops.workspace.duplicate.poll():
            core.fail("context", "Blender cannot duplicate this workspace")
        status = bpy.ops.workspace.duplicate()
        if "FINISHED" not in status:
            core.fail("host_error", "Workspace duplication did not finish")
        created = set(bpy.data.workspaces) - before
        if len(created) != 1:
            core.fail("host_error", "Workspace duplication had an ambiguous result")
        workspace = created.pop()
        workspace[WORKSPACE_TAG] = 1
        workspace.name = "Rig Studio"
        screen = workspace.screens[0] if workspace.screens else None
        area = next((area for area in screen.areas if area.type == "VIEW_3D"), None) if screen else None
        if area is None:
            core.fail("context", "Duplicated workspace has no 3D Viewport")
        region = next((region for region in area.regions if region.type == "WINDOW"), None)
        if region is None:
            core.fail("context", "Duplicated viewport has no window region")
        if not area.spaces.active.region_quadviews:
            with context.temp_override(window=window, screen=screen, area=area, region=region):
                if not bpy.ops.screen.region_quadview.poll():
                    core.fail("context", "Quad View is unavailable in this viewport")
                status = bpy.ops.screen.region_quadview()
                if "FINISHED" not in status:
                    core.fail("host_error", "Quad View did not finish")
        quads = area.spaces.active.region_quadviews
        if len(quads) != 4:
            core.fail("host_error", "Quad View did not create four views")
        # Native Quad View shares one SpaceView3D display configuration and scene.
        for view, camera_offset, perspective in zip(
                quads, ((0, -1, 0), (1, 0, 0), (0, 0, 1), (1, -1, 0.7)),
                ("ORTHO", "ORTHO", "ORTHO", "PERSP")):
            offset = Vector(camera_offset)
            view.view_rotation = (-offset).to_track_quat("-Z", "Y")
            view.view_perspective = perspective
            view.view_location = center
            view.view_distance = distance
        # The duplicate operator inserts next to the current workspace. Move only
        # the newly created workspace to the end before switching the window.
        _reorder_workspace_to_back(context, window, workspace, bpy)
        window.workspace = workspace
        window.scene = scene
        # Blender applies this window transition after the running operator returns.
        # The layout already exists; a queued transition is not a creation failure.
        return {"workspace": workspace.name, "reused": False, "views": 4,
                "scene": scene.name, "activation_pending": window.workspace != workspace}
    except Exception:
        window.workspace = previous
        window.scene = scene
        if (workspace is not None and workspace in bpy.data.workspaces[:]
                and all(w.workspace != workspace for w in bpy.context.window_manager.windows)):
            # Only the newly created inactive Workspace is eligible for rollback.
            bpy.data.batch_remove(ids=(workspace,))
        raise
