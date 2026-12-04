# SPDX-License-Identifier: GPL-3.0-or-later
"""Sidebar panel and controls."""

import json

import bpy

from . import propbr_ui, server


class BLENDER_AI_BRIDGE_OT_start(bpy.types.Operator):
    bl_idname = "blender_ai_bridge.start"
    bl_label = "Start Bridge"
    bl_description = "Start the local MCP bridge on 127.0.0.1"

    def execute(self, context):
        try:
            server.start()
        except Exception as exc:
            self.report({"ERROR"}, f"Could not start: {exc}")
            return {"CANCELLED"}
        self.report({"INFO"}, f"Bridge listening on 127.0.0.1:{server.STATE['port']}")
        return {"FINISHED"}


class BLENDER_AI_BRIDGE_OT_stop(bpy.types.Operator):
    bl_idname = "blender_ai_bridge.stop"
    bl_label = "Stop Bridge"
    bl_description = "Stop the local MCP bridge"

    def execute(self, context):
        server.stop()
        self.report({"INFO"}, "Bridge stopped")
        return {"FINISHED"}


class BLENDER_AI_BRIDGE_OT_copy_config(bpy.types.Operator):
    bl_idname = "blender_ai_bridge.copy_config"
    bl_label = "Copy MCP Config"
    bl_description = "Copy the mcpServers JSON for Claude Code, Codex or Qoder"

    def execute(self, context):
        config = json.dumps(server.mcp_config(), indent=2)
        context.window_manager.clipboard = config
        self.report({"INFO"}, "MCP config copied to clipboard")
        return {"FINISHED"}


class BLENDER_AI_BRIDGE_OT_copy_data_path(bpy.types.Operator):
    bl_idname = "blender_ai_bridge.copy_data_path"
    bl_label = "Copy Data Folder"
    bl_description = "Copy the discovery folder path"

    def execute(self, context):
        context.window_manager.clipboard = str(server.DISCOVERY_DIR)
        self.report({"INFO"}, "Data folder path copied")
        return {"FINISHED"}


class BLENDER_AI_BRIDGE_OT_grant_credential(bpy.types.Operator):
    bl_idname = "blender_ai_bridge.grant_credential"
    bl_label = "Grant Principal Credential"
    bl_description = "Create a private per-launch credential file for an external agent"
    role: bpy.props.EnumProperty(items=[(role,role.title(),"") for role in ("reader","writer","admin")],default="reader")
    filepath: bpy.props.StringProperty(subtype="FILE_PATH")

    def invoke(self,context,event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self,context):
        try:server.grant_credential(self.filepath,self.role)
        except Exception as exc:
            self.report({"ERROR"},str(exc));return {"CANCELLED"}
        self.report({"INFO"},"Private credential created for this bridge launch")
        return {"FINISHED"}


class BLENDER_AI_BRIDGE_OT_revoke_credential(bpy.types.Operator):
    bl_idname = "blender_ai_bridge.revoke_credential"
    bl_label = "Revoke Principal Credential"
    principal_id: bpy.props.StringProperty(name="Principal ID")
    def invoke(self,context,event):return context.window_manager.invoke_props_dialog(self)
    def execute(self,context):
        try:server.revoke_credential(self.principal_id)
        except Exception as exc:
            self.report({"ERROR"},str(exc));return {"CANCELLED"}
        return {"FINISHED"}


class VIEW3D_PT_blender_ai_bridge(bpy.types.Panel):
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "AI"
    bl_label = "Blender AI Bridge"

    def draw(self, context):
        layout = self.layout
        state = server.STATE
        running = state["server"] is not None
        box = layout.box()
        if running:
            box.label(text=f"Running · 127.0.0.1:{state['port']}", icon="LINKED")
            box.label(text=f"Scene: {state['scene_name'] or '-'}")
            box.label(text=f"Blender {state['blender_version'] or '-'}")
            box.label(text=f"Tools: {len(server.registry.TOOLS)}")
            box.operator("blender_ai_bridge.stop", icon="CANCEL")
        else:
            box.label(text="Stopped", icon="UNLINKED")
            box.operator("blender_ai_bridge.start", icon="PLAY")
        if running:
            for role in ("reader","writer","admin"):
                operator=layout.operator("blender_ai_bridge.grant_credential",text="Grant "+role.title())
                operator.role=role
            layout.operator("blender_ai_bridge.revoke_credential")
        layout.operator("blender_ai_bridge.copy_config", icon="COPYDOWN")
        layout.operator("blender_ai_bridge.copy_data_path", icon="FILE_FOLDER")
        propbr_ui.draw_panel(layout)
        if state["last_error"]:
            layout.label(text="Last error:", icon="ERROR")
            layout.label(text=str(state["last_error"])[:200])
        if state["calls"]:
            last = state["calls"][-1]
            status = "error" if last.get("is_error") else "ok"
            layout.label(text=f"Last: {last.get('tool')} · {status} · {last.get('elapsed_ms')} ms")


CLASSES = (
    BLENDER_AI_BRIDGE_OT_grant_credential,
    BLENDER_AI_BRIDGE_OT_revoke_credential,
    BLENDER_AI_BRIDGE_OT_start,
    BLENDER_AI_BRIDGE_OT_stop,
    BLENDER_AI_BRIDGE_OT_copy_config,
    BLENDER_AI_BRIDGE_OT_copy_data_path,
    *propbr_ui.CLASSES,
    VIEW3D_PT_blender_ai_bridge,
)
