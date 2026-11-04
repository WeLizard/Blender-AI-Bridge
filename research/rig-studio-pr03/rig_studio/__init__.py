"""Standalone Blender extension. Importing this package does not import bpy."""
from .core import API_VERSION, SCHEMA_VERSION

bl_info = {"name": "Rig Studio", "author": "WeLizard", "version": (0, 2, 8),
           "blender": (4, 2, 0), "location": "View3D > Sidebar > Rig Studio",
           "description": "Versioned character models, landmarks and four-view workspace",
           "category": "Rigging"}


def execute(command, context=None):
    from .adapter import execute as run
    return run(command, context)


def register():
    from . import extensions
    from .ui import register as run, unregister as undo
    extensions.clear()
    ui_started = False
    try:
        extensions.load_builtins()
        ui_started = True
        run()
    except Exception:
        try:
            if ui_started:
                undo()
        finally:
            extensions.clear()
        raise


def unregister():
    from . import extensions
    from .ui import unregister as run
    try:
        run()
    finally:
        extensions.clear()
