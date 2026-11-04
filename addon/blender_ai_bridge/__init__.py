# SPDX-License-Identifier: GPL-3.0-or-later

bl_info = {
    "name": "Blender AI Bridge",
    "author": "Lizard",
    "version": (0, 4, 80),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > AI",
    "description": "Local MCP bridge exposing Blender scene, scripting, render and export tools to external AI agents",
    "category": "Interface",
}

import bpy

from . import prefs, server, ui

CLASSES = (prefs.BlenderAIBridgePreferences, *ui.CLASSES)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    server.register()
    bpy.app.handlers.load_post.append(server.on_load_post)
    if prefs.auto_start():
        server.start_async()


def unregister():
    if server.on_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(server.on_load_post)
    server.unregister()
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
