"""Blender extension entry point. The build script bundles the baib package."""
import bpy
from .baib import host


class BAIB_OT_start(bpy.types.Operator):
    bl_idname = "baib.observer_start"
    bl_label = "Start read-only Bridge"
    bl_description = "Start authenticated local observer; does not enable remote code execution"

    def execute(self, context):
        try:
            state = host.start()
            self.report({"INFO"}, "Observer started. Connection file: " + state["connection_file"])
            return {"FINISHED"}
        except Exception:
            self.report({"ERROR"}, "Observer startup failed; check local Blender configuration")
            return {"CANCELLED"}


class BAIB_OT_stop(bpy.types.Operator):
    bl_idname = "baib.observer_stop"
    bl_label = "Stop Bridge"

    def execute(self, context):
        host.stop()
        return {"FINISHED"}


class BAIB_PT_observer(bpy.types.Panel):
    bl_label = "Blender AI Bridge"
    bl_idname = "BAIB_PT_observer"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "AI Bridge"

    def draw(self, context):
        layout = self.layout
        state = host.status()
        layout.label(text="Observer + geometry camera — no scene writes", icon="LOCKED")
        if state["running"]:
            layout.label(text="Host: " + state["host_id"][:12])
            layout.label(text="127.0.0.1:" + str(state["port"]))
            layout.label(text="Connection: " + state["connection_file"])
            layout.operator("baib.observer_stop", icon="CANCEL")
        else:
            layout.operator("baib.observer_start", icon="PLAY")


_CLASSES = (BAIB_OT_start, BAIB_OT_stop, BAIB_PT_observer)


def register():
    done = []
    try:
        for cls in _CLASSES:
            bpy.utils.register_class(cls)
            done.append(cls)
    except Exception:
        for cls in reversed(done):
            bpy.utils.unregister_class(cls)
        raise


def unregister():
    host.stop()
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
