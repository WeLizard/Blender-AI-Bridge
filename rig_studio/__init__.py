"""Standalone Blender extension. Importing this package does not import bpy."""
from .core import API_VERSION, SCHEMA_VERSION

bl_info = {"name": "Rig Studio", "author": "WeLizard", "version": (0, 2, 1),
           "blender": (4, 2, 0), "location": "View3D > Sidebar > Rig Studio",
           "description": "Versioned character models, measured height and four-view workspace",
           "category": "Rigging"}


def execute(command, context=None):
    from .adapter import execute as run
    return run(command, context)


def register():
    from .ui import register as run
    run()


def unregister():
    from .ui import unregister as run
    run()
