# SPDX-License-Identifier: GPL-3.0-or-later
"""Local Blender controls for the same authenticated ProPBR queue used by MCP."""

import hashlib
import os
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread

import bpy

from . import client_context, principal_auth, server
from .tools import propbr_jobs


OPERATION_ITEMS = [(value, value.title(), "") for value in propbr_jobs.SLOTS]
LABELS = {"glb": "GLB Copy", "scan_bundle": "Scan Bundle", "recipe": "Paint Recipe",
          "bake_bundle": "Bake Bundle"}
LAST_JOB_ID = ""
INPUT_CHECK = None
STATUS_TEXT = ""


def _call(name, arguments):
    authority = principal_auth.AUTHORITY
    if not server.STATE["server"] or authority is None:
        raise ValueError("Start Blender AI Bridge first")
    principal = authority.authenticate(server.STATE["token"])
    actor = client_context.validate("local-propbr-panel", name="Blender ProPBR panel")
    with principal_auth.scope(principal), client_context.scope(actor):
        response = server.registry.call_tool(name, arguments)
    if response.get("isError"):
        structured = response.get("structuredContent") or {}
        errors = structured.get("errors") or [{}]
        raise ValueError(errors[0].get("reason") or structured.get("error") or "ProPBR call failed")
    return response["structuredContent"]["data"]


def _stamp(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _pin_inputs(paths, results, stopped):
    try:
        pinned = {}
        for slot, path in paths.items():
            path = propbr_jobs.local_input(slot, path)
            digest = hashlib.sha256()
            path_stamp = _stamp(path.stat())
            with path.open("rb") as source:
                handle_stamp = _stamp(os.fstat(source.fileno()))
                # Windows can report different ctime values for path and handle
                # queries. Compare ctime only to the same kind of observation.
                if path_stamp[:4] != handle_stamp[:4]:
                    raise ValueError(f"{LABELS[slot]} changed before it could be read")
                read = 0
                while chunk := source.read(1024 * 1024):
                    if stopped.is_set():
                        return
                    read += len(chunk)
                    if read > propbr_jobs.MAX_INPUT:
                        raise ValueError(f"{LABELS[slot]} exceeds 512 MiB")
                    digest.update(chunk)
                if read != handle_stamp[2] or handle_stamp != _stamp(os.fstat(source.fileno())):
                    raise ValueError(f"{LABELS[slot]} changed while being checked")
            if path_stamp != _stamp(path.stat()):
                raise ValueError(f"{LABELS[slot]} changed while being checked")
            pinned[slot] = ({"path": str(path), "sha256": digest.hexdigest()}, path_stamp)
        results.put((pinned, None))
    except (OSError, ValueError) as exc:
        results.put((None, str(exc)))


class BLENDER_AI_BRIDGE_OT_propbr_submit(bpy.types.Operator):
    bl_idname = "blender_ai_bridge.propbr_submit"
    bl_label = "Run ProPBR Job"
    bl_description = "Choose an operation and local files. Their hashes are computed before queueing"

    operation: bpy.props.EnumProperty(name="Operation", items=OPERATION_ITEMS, default="inspect")
    glb: bpy.props.StringProperty(name=LABELS["glb"], subtype="FILE_PATH")
    scan_bundle: bpy.props.StringProperty(name=LABELS["scan_bundle"], subtype="FILE_PATH")
    recipe: bpy.props.StringProperty(name=LABELS["recipe"], subtype="FILE_PATH")
    bake_bundle: bpy.props.StringProperty(name=LABELS["bake_bundle"], subtype="FILE_PATH")
    zone: bpy.props.StringProperty(name="Zone", description="Zone from Inspect, for example n3.p0", maxlen=48)
    queue: bpy.props.BoolProperty(name="Queue if Busy", default=False)
    timeout_seconds: bpy.props.IntProperty(name="Timeout (seconds)", min=1, max=3600, default=600)

    @classmethod
    def poll(cls, _context):
        return bool(INPUT_CHECK is None and server.STATE["server"] and propbr_jobs.capability()["configured"])

    def invoke(self, context, _event):
        return context.window_manager.invoke_props_dialog(self, width=480)

    def draw(self, _context):
        layout = self.layout
        layout.prop(self, "operation")
        for slot in propbr_jobs.SLOTS[self.operation]:
            layout.prop(self, slot)
        if self.operation in {"scan", "seams"}:
            layout.prop(self, "zone")
        layout.prop(self, "queue")
        layout.prop(self, "timeout_seconds")

    def execute(self, _context):
        global INPUT_CHECK, STATUS_TEXT
        paths = {slot: getattr(self, slot) for slot in propbr_jobs.SLOTS[self.operation]}
        if any(not value for value in paths.values()):
            self.report({"ERROR"}, "Choose a file for each input")
            return {"CANCELLED"}
        results, stopped = Queue(maxsize=1), Event()
        thread = Thread(target=_pin_inputs, args=(paths, results, stopped),
                        name="propbr-input-hash", daemon=True)
        params = {"zone": self.zone} if self.operation in {"scan", "seams"} else {}
        INPUT_CHECK = {
            "thread": thread, "stopped": stopped, "results": results,
            "arguments": {"operation": self.operation, "params": params,
                          "queue": self.queue, "timeout_seconds": self.timeout_seconds},
        }
        try:
            if not bpy.app.timers.is_registered(_finish_input_check):
                bpy.app.timers.register(_finish_input_check, first_interval=.1, persistent=True)
            thread.start()
        except RuntimeError as exc:
            shutdown()
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        STATUS_TEXT = "Checking input files"
        _redraw()
        return {"FINISHED"}


def _redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def _finish_input_check():
    global INPUT_CHECK, LAST_JOB_ID, STATUS_TEXT
    check = INPUT_CHECK
    if check is None:
        return None
    if check["stopped"].is_set():
        if check["thread"].is_alive():
            return .1
        STATUS_TEXT = "Input check cancelled"
    else:
        try:
            pinned, error = check["results"].get_nowait()
        except Empty:
            return .1
        try:
            if error:
                raise ValueError(error)
            for slot, (entry, stamp) in pinned.items():
                if _stamp(Path(entry["path"]).stat()) != stamp:
                    raise ValueError(f"{LABELS[slot]} changed after it was checked")
            data = _call("submit_propbr_job", dict(check["arguments"],
                         inputs={slot: entry for slot, (entry, _) in pinned.items()}))
            job = data["job"]
            if job["status"] in {"failed", "cancelled"}:
                raise ValueError(job.get("error") or job["status"])
            LAST_JOB_ID = job["job_id"]
            STATUS_TEXT = f"{job['params']['operation'].title()} {job['status']}"
        except (OSError, ValueError) as exc:
            STATUS_TEXT = str(exc)
    INPUT_CHECK = None
    _redraw()
    return None


class BLENDER_AI_BRIDGE_OT_propbr_cancel_check(bpy.types.Operator):
    bl_idname = "blender_ai_bridge.propbr_cancel_check"
    bl_label = "Cancel Input Check"

    @classmethod
    def poll(cls, _context):
        return bool(INPUT_CHECK and not INPUT_CHECK["stopped"].is_set())

    def execute(self, _context):
        INPUT_CHECK["stopped"].set()
        return {"FINISHED"}


class BLENDER_AI_BRIDGE_OT_propbr_status(bpy.types.Operator):
    bl_idname = "blender_ai_bridge.propbr_status"
    bl_label = "Last ProPBR Job"
    bl_description = "Show the status and artifacts from the last job submitted through the panel"

    @classmethod
    def poll(cls, _context):
        return bool(LAST_JOB_ID and server.STATE["server"])

    def invoke(self, context, _event):
        try:
            self._details = _call("get_render_job", {"job_id": LAST_JOB_ID})
        except ValueError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return context.window_manager.invoke_props_dialog(self, width=560)

    def draw(self, _context):
        job = self._details["job"]
        self.layout.label(text=f"{job['params']['operation'].title()} · {job['status']}")
        if job.get("error"):
            self.layout.label(text=str(job["error"])[:160], icon="ERROR")
        if (job.get("result") or {}).get("passed") is False:
            self.layout.label(text="Audit found a mismatch. See the report", icon="ERROR")
        self.layout.label(text=self._details["job_dir"])
        if job.get("result"):
            self.layout.label(text="Artifacts are in the output folder")
        self.layout.operator("wm.path_open", text="Open Job Folder", icon="FILE_FOLDER").filepath = self._details["job_dir"]

    def execute(self, _context):
        return {"FINISHED"}


def draw_panel(layout):
    box = layout.box()
    box.label(text="ProPBR")
    if not propbr_jobs.capability()["configured"]:
        box.label(text="Set ProPBR Python in Add-on Preferences")
        return
    box.operator(BLENDER_AI_BRIDGE_OT_propbr_submit.bl_idname, icon="PLAY")
    if STATUS_TEXT:
        box.label(text=STATUS_TEXT[:140])
    if INPUT_CHECK:
        box.operator(BLENDER_AI_BRIDGE_OT_propbr_cancel_check.bl_idname, icon="CANCEL")
    if LAST_JOB_ID:
        box.operator(BLENDER_AI_BRIDGE_OT_propbr_status.bl_idname, icon="FILE_FOLDER")


def shutdown():
    global INPUT_CHECK, LAST_JOB_ID, STATUS_TEXT
    if INPUT_CHECK:
        INPUT_CHECK["stopped"].set()
        thread = INPUT_CHECK["thread"]
        if thread.is_alive():
            thread.join(timeout=.25)
        INPUT_CHECK = None
    if bpy.app.timers.is_registered(_finish_input_check):
        bpy.app.timers.unregister(_finish_input_check)
    LAST_JOB_ID = ""
    STATUS_TEXT = ""


CLASSES = (BLENDER_AI_BRIDGE_OT_propbr_submit, BLENDER_AI_BRIDGE_OT_propbr_cancel_check,
           BLENDER_AI_BRIDGE_OT_propbr_status)
