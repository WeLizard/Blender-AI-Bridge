# SPDX-License-Identifier: GPL-3.0-or-later
"""Addon preferences and safe accessors used outside the addon context."""

import bpy
from bpy.props import BoolProperty, IntProperty, StringProperty

PACKAGE = __package__ or "blender_ai_bridge"


def _candidate_storage_get(_self):
    from .tools import candidate_config
    return candidate_config.get_root()


def _candidate_storage_set(_self, value):
    from .tools import candidate_config
    candidate_config.set_root(value)



def _slot_storage_get(_self):
    from .tools import slot_config
    return slot_config.read()["slot_storage_root"]
def _slot_storage_set(_self, value):
    from .tools import slot_config
    slot_config.set_root(value)

def _shared_gpu_get(_self):
    from .tools import gpu_config
    return gpu_config._read(gpu_config.config_path())["shared_gpu_root"]


def _shared_gpu_set(_self,value):
    from .tools import gpu_config
    gpu_config.set_root(value)


def _coedit_update(self, _context):
    from . import write_leases
    write_leases.set_coedit(self.live_coedit)


def sync_runtime():
    """Push preference values that pure modules read (no bpy there)."""
    from . import write_leases
    write_leases.set_coedit(bool(get("live_coedit", False)))


class BlenderAIBridgePreferences(bpy.types.AddonPreferences):
    bl_idname = PACKAGE

    auto_start: BoolProperty(
        name="Start server with Blender",
        description="Start the local MCP bridge when this addon is enabled",
        default=True,
    )
    preferred_port: IntProperty(
        name="Preferred port",
        description="0 picks a free port; the actual port is shown in the sidebar",
        default=0,
        min=0,
        max=65535,
    )
    request_timeout: IntProperty(
        name="Request timeout (seconds)",
        description="How long the bridge waits for a tool running on Blender's main thread",
        default=600,
        min=5,
        max=3600,
    )
    max_script_kb: IntProperty(
        name="Max script size (KB)",
        description="Largest script accepted by execute_bpy_script",
        default=32,
        min=1,
        max=256,
    )

    propbr_python: StringProperty(
        name="ProPBR Python",
        description="Absolute path to the Python executable in the local ProPBR virtual environment",
        subtype="FILE_PATH",
        default="",
    )

    agent_workspace_dir: StringProperty(
        name="Agent workspace folder",
        description=(
            "Trusted folder: execute_bpy_script gets `ws`, which imports .py modules from here with full Python "
            "and reads/writes files only inside it. Empty disables it. Only point it at a folder you trust"
        ),
        subtype="DIR_PATH",
        default="",
    )

    live_coedit: BoolProperty(
        name="Co-editing with agents",
        description=(
            "Keep working while an agent holds the write lease: your edits and Ctrl+Z no longer cancel its "
            "lease, the agent writes on top of the live state. Agents still need a lease and cannot share it"
        ),
        default=False,
        update=_coedit_update,
    )

    candidate_storage_root: StringProperty(
        name="Candidate storage directory",
        description="Persistent candidate files; finish all jobs before changing, then restart Blender",
        subtype="DIR_PATH",
        default="",
        get=_candidate_storage_get,
        set=_candidate_storage_set,
    )

    slot_storage_root: StringProperty(name="Slot storage directory", subtype="DIR_PATH", default="", get=_slot_storage_get, set=_slot_storage_set)

    shared_gpu_root: StringProperty(name="Shared GPU storage directory",description="Same persistent folder for participating bridge runtimes; restart this process after changing",subtype="DIR_PATH",default="",get=_shared_gpu_get,set=_shared_gpu_set)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "auto_start")
        layout.prop(self, "slot_storage_root")
        layout.prop(self, "shared_gpu_root")
        layout.prop(self, "preferred_port")
        layout.prop(self, "request_timeout")
        layout.prop(self, "max_script_kb")
        layout.prop(self, "propbr_python")
        layout.prop(self, "agent_workspace_dir")
        if self.agent_workspace_dir:
            layout.label(text="Modules in the agent folder run unsandboxed in this Blender.", icon="ERROR")
        layout.prop(self, "live_coedit")
        if self.live_coedit:
            layout.label(text="Agents write over your live edits; save copies of important files.", icon="INFO")
        from .tools import candidate_config
        try:
            candidate_config.get_root()
        except (ValueError, OSError) as exc:
            layout.label(text=str(exc), icon="ERROR")
        else:
            layout.prop(self, "candidate_storage_root")
        layout.label(text="Candidate folder saves separately; restart after a change.")


def _prefs():
    try:
        entry = bpy.context.preferences.addons.get(PACKAGE)
        return entry.preferences if entry else None
    except Exception:
        return None


def get(name, default):
    prefs = _prefs()
    return getattr(prefs, name, default) if prefs else default


def auto_start():
    return bool(get("auto_start", True))


def request_timeout():
    return int(get("request_timeout", 600))


def max_script_bytes():
    return int(get("max_script_kb", 32)) * 1024
