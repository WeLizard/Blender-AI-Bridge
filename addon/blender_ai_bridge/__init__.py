# SPDX-License-Identifier: GPL-3.0-or-later

bl_info = {
    "name": "Blender AI Bridge",
    "author": "Lizard",
    "version": (0, 4, 101),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > AI",
    "description": "Local MCP bridge exposing Blender scene, scripting, render and export tools to external AI agents",
    "category": "Interface",
}

import bpy

from . import prefs, presence, server, propbr_ui, ui
from .tools import agent_desk, candidate_tasks, slots
from bpy.app.handlers import persistent

CLASSES = (prefs.BlenderAIBridgePreferences, *ui.CLASSES)


@persistent
def _candidate_load_pre(*_args):
    candidate_tasks.invalidate()


def register():
    slots.initialize()
    candidate_tasks.invalidate()
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    server.register()
    presence.register()
    agent_desk.register()
    bpy.app.handlers.load_post.append(server.on_load_post)
    if _candidate_load_pre not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_candidate_load_pre)
    if not bpy.app.timers.is_registered(candidate_tasks.tick):
        bpy.app.timers.register(candidate_tasks.tick, persistent=True, first_interval=.25)
    if prefs.auto_start():
        server.start_async()


def unregister():
    propbr_ui.shutdown()
    agent_desk.unregister()
    presence.unregister()
    slots.shutdown()
    candidate_tasks.shutdown()
    if _candidate_load_pre in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_candidate_load_pre)
    if bpy.app.timers.is_registered(candidate_tasks.tick):
        bpy.app.timers.unregister(candidate_tasks.tick)
    if server.on_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(server.on_load_post)
    server.unregister()
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
