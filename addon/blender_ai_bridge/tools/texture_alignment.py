# SPDX-License-Identifier: GPL-3.0-or-later
"""Show where the Base Color texture of a mesh object and its shape do and do not agree.

The caller names an object (or its selected faces). The tool finds the form lines from the
mesh, the texture lines from the Base Color image, and measures the distance between each
pair along the surface. It also finds the small raised or sunk details of the mesh and the
compact patches of paint, pairs them and measures how far each paint lies off its relief.
It reports lines, details, mesh addresses and pictures. It does not judge which side is
right and changes nothing in the scene.
"""
from __future__ import annotations

import base64
import hashlib
import json
import time

import bpy
import numpy as np

from . import agent_desk
from . import texture_alignment_core as core
from . import texture_alignment_details as details
from . import texture_alignment_views as views
from .contract import _error, _request, _result
from .materials import _reachable_textures
from .mesh_inspect import _authored_uv_edit_mode_error
from .uv_artifacts import _png
from .uv_metrics import READ_ONLY, _find_object
from .vision_contract import envelope

MAX_TRIANGLES = 300000
MAX_IMAGE_PIXELS = 8192 * 8192
MAX_LISTED_FORM_LINES = 40
FORM_OVERLAY = "texture_alignment_form"
TEXTURE_OVERLAY = "texture_alignment_texture"


def _read_image(image):
    """RGB values of an image as the eye sees them, row 0 at v = 0, or the reason they cannot be read."""
    width, height = int(image.size[0]), int(image.size[1])
    if image.source == "TILED":
        return None, "udim_tiles_not_supported"
    if width < 2 or height < 2:
        return None, "image_has_no_pixels"
    if width * height > MAX_IMAGE_PIXELS:
        return None, "image_too_large"
    channels = int(image.channels)
    buffer = np.empty(width * height * channels, dtype=np.float32)
    image.pixels.foreach_get(buffer)
    pixels = buffer.reshape(height, width, channels)
    rgb = pixels[..., :3] if channels >= 3 else np.broadcast_to(pixels[..., :1], (height, width, 3))
    if image.is_float and channels >= 3:  # stored scene-linear: bring to the same encoding as 8-bit pictures
        np.clip(rgb, 0.0, 1.0, out=rgb)
        rgb[...] = np.where(rgb <= 0.0031308, 12.92 * rgb, 1.055 * np.power(rgb, 1.0 / 2.4) - 0.055)
    return rgb, None


def _material_sources(obj, mesh, image_name, uv_set):
    """Per material slot: the Base Color image and the UV layer it is read with."""
    render_layer = next((layer.name for layer in mesh.uv_layers if layer.active_render), None)
    fallback = uv_set or render_layer or (mesh.uv_layers.active.name if mesh.uv_layers.active else None)
    records, images, slot_image = [], {}, []
    for slot_index, slot in enumerate(obj.material_slots):
        material = slot.material
        record = {"slot": slot_index, "material": material.name if material else None, "image": None, "uv_layer": None, "state": "no_base_color_image"}
        records.append(record)
        slot_image.append(-1)
        if material is None:
            continue
        feeding = []
        for entry in _reachable_textures(material):
            node = material.node_tree.nodes.get(entry["node"])
            if "Base Color" in entry["feeds"] and node is not None and node.image is not None:
                feeding.append((node.image, entry["uv_map"]))
        if image_name:
            feeding = [item for item in feeding if item[0].name == image_name]
        if not feeding:
            continue
        image, uv_map = feeding[0]
        record["other_base_color_images"] = sorted({item[0].name for item in feeding[1:]} - {image.name})
        layer = uv_set or uv_map or fallback
        record.update(image=image.name, size=[int(image.size[0]), int(image.size[1])], uv_layer=layer)
        if layer is None or mesh.uv_layers.get(layer) is None:
            record["state"] = "uv_layer_unavailable"
            continue
        if image.name not in images:
            pixels, reason = _read_image(image)
            images[image.name] = (len([value for value in images.values() if value[0] is not None]) if pixels is not None else -1, pixels, reason)
        index, _, reason = images[image.name]
        if index < 0:
            record["state"] = reason
            continue
        record["state"] = "used"
        slot_image[slot_index] = index
    ordered = [pixels for _, (index, pixels, _) in sorted(images.items(), key=lambda item: item[1][0]) if index >= 0]
    return records, ordered, slot_image


def _surface(obj, mesh, records, slot_image):
    """World-space triangles of the evaluated mesh with the UV and picture of each."""
    vertices, loops, polygons, triangles = len(mesh.vertices), len(mesh.loops), len(mesh.polygons), len(mesh.loop_triangles)
    co = np.empty(vertices * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    world = np.array(obj.matrix_world, dtype=np.float64)
    co = co.reshape(-1, 3).astype(np.float64) @ world[:3, :3].T + world[:3, 3]
    loop_vertex = np.empty(loops, dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", loop_vertex)
    tri_loops = np.empty(triangles * 3, dtype=np.int32)
    mesh.loop_triangles.foreach_get("loops", tri_loops)
    tri_loops = tri_loops.reshape(-1, 3)
    tri_poly = np.empty(triangles, dtype=np.int32)
    mesh.loop_triangles.foreach_get("polygon_index", tri_poly)
    material = np.empty(polygons, dtype=np.int32)
    mesh.polygons.foreach_get("material_index", material)
    selected = np.empty(polygons, dtype=bool)
    mesh.polygons.foreach_get("select", selected)
    slot = np.clip(material[tri_poly], 0, max(len(slot_image) - 1, 0))
    tri_image = np.asarray(slot_image + [-1], dtype=np.int64)[slot] if slot_image else np.full(triangles, -1, dtype=np.int64)
    tri_uv = np.zeros((triangles, 3, 2))
    layers = {}
    for index, record in enumerate(records):
        if record["state"] != "used":
            continue
        name = record["uv_layer"]
        if name not in layers:
            data = np.empty(loops * 2, dtype=np.float32)
            mesh.uv_layers[name].uv.foreach_get("vector", data)
            layers[name] = data.reshape(-1, 2).astype(np.float64)
        picked = slot == index
        tri_uv[picked] = layers[name][tri_loops[picked]]
    return co, loop_vertex[tri_loops], tri_poly, tri_uv, tri_image, selected[tri_poly]


def _rounded(value):
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, dict):
        return {key: _rounded(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_rounded(item) for item in value]
    return value


def _segments(points):
    """Pairs of neighbouring points, leaving out the jumps where a line has a gap."""
    if len(points) < 2:
        return []
    step = np.linalg.norm(np.diff(points, axis=0), axis=1)
    usual = float(np.median(step))
    return [[first.tolist(), second.tolist()] for first, second, length in zip(points[:-1], points[1:], step) if length <= 6.0 * usual]


def _ring(centre, right, up, radius, sides=20):
    """A circle as overlay segments."""
    angle = np.linspace(0.0, 2.0 * np.pi, sides + 1)
    points = centre + radius * (np.cos(angle)[:, None] * right + np.sin(angle)[:, None] * up)
    return [[first.tolist(), second.tolist()] for first, second in zip(points[:-1], points[1:])]


def _detail_marks(items):
    """Overlay geometry of measured details: a yellow ring round each relief, a red ring round each paint, their ids."""
    form, texture, labels = [], [], []
    for number, item in enumerate(items):
        chart = item["chart"]
        lift = 2.0 * chart.pixel + (abs(item["relief"]["height"]) if "relief" in item and item["relief"]["sign"] < 0 else 0.0)
        for part, segments in (("relief", form), ("paint", texture)):
            if part in item:
                centre = np.asarray(item[part]["point"]) + lift * chart.normal
                segments += _ring(centre, chart.right, chart.up, 0.3 * (item[part]["length"] + item[part]["width"]))
        if "pair" in item:
            texture.append([(np.asarray(item["relief"]["point"]) + lift * chart.normal).tolist(), (np.asarray(item["paint"]["point"]) + lift * chart.normal).tolist()])
        at = np.asarray(item.get("relief", item.get("paint"))["point"]) + lift * chart.normal
        labels.append({"at": at.tolist(), "text": f"d{number}"})
    return form, texture, labels


def inspect_texture_alignment(object_id, scope="object", uv_set="", image="", corridor=None, step=None, min_angle_degrees=None,
                              form_lines=None, max_seconds=20.0, max_findings=8, pictures=3, overview=True, overlay=False,
                              look_for=None, detail_size=None, max_details=12):
    request_id = _request()
    started = time.perf_counter()
    look_for = look_for or ("lines" if form_lines is not None else "both")
    want_lines, want_details = look_for != "details", look_for != "lines"
    obj = _find_object(object_id)
    if obj is None:
        return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found", {}, request_id)
    if obj.type != "MESH" or obj.data is None:
        return _error("OBJECT_NOT_FOUND", f"'{obj.name}' is {obj.type}, not a mesh", {}, request_id)
    mode_error = _authored_uv_edit_mode_error(obj, obj.data, request_id)
    if mode_error is not None:
        return mode_error
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.to_mesh()
    try:
        mesh.calc_loop_triangles()
        if not mesh.polygons:
            return _error("CAPABILITY_UNAVAILABLE", "The evaluated mesh has no polygons", {"object": obj.name}, request_id)
        if len(mesh.loop_triangles) > MAX_TRIANGLES:
            return _error("CAPABILITY_UNAVAILABLE", "Evaluated triangle work limit exceeded",
                          {"triangle_count": len(mesh.loop_triangles), "max_triangles": MAX_TRIANGLES}, request_id)
        if uv_set and mesh.uv_layers.get(uv_set) is None:
            return _error("UV_UNAVAILABLE", f"UV layer '{uv_set}' is unavailable", {"available": [layer.name for layer in mesh.uv_layers]}, request_id)
        records, images, slot_image = _material_sources(evaluated, mesh, image, uv_set)
        if not images:
            return _error("CAPABILITY_UNAVAILABLE", f"No material of '{obj.name}' has a readable image texture feeding Base Color with a UV layer",
                          {"object": obj.name, "materials": records}, request_id)
        co, tri, tri_poly, tri_uv, tri_image, tri_selected = _surface(evaluated, mesh, records, slot_image)
        same_topology = len(mesh.polygons) == len(obj.data.polygons) and len(mesh.vertices) == len(obj.data.vertices)
    finally:
        evaluated.to_mesh_clear()
    mask = None
    if scope == "selected_faces":
        if not tri_selected.any():
            return _error("INVALID_INPUT", f"No face of '{obj.name}' is selected. Select faces in Edit Mode, return to Object Mode and retry.",
                          {"object": obj.name, "scope": scope}, request_id)
        mask = tri_selected
    topology = core.Topology(co, tri, tri_poly)
    surface = (co, tri, tri_poly, tri_uv, images)
    limit = float(max_seconds)
    seconds, content, image_records = {}, [], []

    def attach(role, title, description, picture, about, **which):
        if picture is None:
            return
        png = _png(picture, title, description)
        image_records.append({**about, "role": role, "title": title, "mime_type": "image/png", "width": int(picture.shape[1]), "height": int(picture.shape[0]),
                              "content_index": len(content) + 1, "sha256": hashlib.sha256(png).hexdigest(), **which})
        content.append({"type": "image", "data": base64.b64encode(png).decode("ascii"), "mimeType": "image/png"})

    # Details first and on half of the time: their work is bounded by the surface, and the lines get all that is left.
    found_details, detail_summary, shown_details = None, None, []
    if want_details:
        found_details = details.analyse(*surface, {"step": step, "detail_size": detail_size}, clock=time.perf_counter,
                                        deadline=started + (0.5 if want_lines else 1.0) * limit, tri_image=tri_image, triangle_mask=mask, topology=topology)
        detail_summary = details.summarise(found_details, max_details=int(max_details))
        shown_details = found_details["details"][:int(max_details)]
        seconds["details"] = time.perf_counter() - started
    summary = {"mesh": core.mesh_facts(topology), "findings": [], "findings_total": 0, "complete": True, "stopped_by_time_limit": False}
    result, shown = None, []
    if want_lines:
        before = time.perf_counter()
        wanted = None if form_lines is None else {int(index) for index in form_lines}
        options = {"corridor": corridor, "step": step, "min_angle_degrees": min_angle_degrees}
        result = core.analyse(*surface, options, clock=time.perf_counter, deadline=started + limit,
                              rail_filter=None if wanted is None else (lambda rail: rail.index in wanted), tri_image=tri_image, triangle_mask=mask,
                              topology=topology)
        summary = core.summarise(result, max_findings=int(max_findings))
        listed = summary["form_lines"]["listed"]
        summary["form_lines"]["listed"] = [line for line in listed if line["findings"]] + [line for line in listed if not line["findings"]][:MAX_LISTED_FORM_LINES]
        summary["form_lines"]["listed_count"] = len(summary["form_lines"]["listed"])
        shown = result["findings"][:int(max_findings)]
        seconds["lines"] = time.perf_counter() - before
    seconds["analysis"] = time.perf_counter() - started
    if overview and shown:
        picture, about = views.overview_picture(result, shown, images, tri_image)
        attach("overview", "Findings on the object", "Both broad sides. Yellow: form lines. Red: texture lines. Numbers: finding ids.", picture, about or {})
    for number, item in enumerate(shown[:int(pictures)]):
        picture, about = views.strip_picture(item)
        attach("strip", f"Finding {number}: surface unrolled along the form line",
               "Left to right runs along the form line, plus side at the top. Yellow: form line. Red: texture line.", picture, about, finding=number)
        picture, about = views.surface_picture(result, item, images, tri_image)
        attach("surface", f"Finding {number}: on the model where the lines are farthest apart",
               "Face-on view. Yellow: form line. Red: texture line.", picture, about or {}, finding=number)
    if overview and shown_details:
        marks = [(item.get("relief", item.get("paint"))["point"], number) for number, item in enumerate(shown_details)]
        picture, about = views.overview_picture(found_details, [], images, tri_image, marks=marks)
        attach("detail_overview", "Details on the object", "Both broad sides. Numbers: detail ids.", picture, about or {})
    for number, item in enumerate(shown_details[:int(pictures)]):
        picture, about = views.detail_picture(item)
        attach("detail", f"Detail {number}: {details.class_name(item)}",
               "Square-on. Left: Base Color. Right: height above the surface around, lit from the upper left. Yellow: outline of the relief. "
               "Red: outline of the paint.", picture, about, detail=number)
    receipt = None
    if overlay:
        form, texture = [], []
        for item in shown:
            form_points, texture_points, _ = views.finding_lines(item)
            form += _segments(form_points)
            texture += _segments(texture_points)
        rings, patches, labels = _detail_marks(shown_details)
        form, texture = (form + rings)[:agent_desk.MAX_SEGMENTS], (texture + patches)[:agent_desk.MAX_SEGMENTS]
        agent_desk.overlay_draw(layer=FORM_OVERLAY, segments=form, labels=labels, color=[1.0, 0.84, 0.04, 1.0], width=4.0)
        agent_desk.overlay_draw(layer=TEXTURE_OVERLAY, segments=texture, color=[1.0, 0.18, 0.33, 1.0], width=2.5)
        receipt = {"layers": [FORM_OVERLAY, TEXTURE_OVERLAY], "form_segments": len(form), "texture_segments": len(texture),
                   "detail_labels": len(labels), "clear_with": "overlay_clear"}
    complete = bool(summary["complete"] and (detail_summary is None or detail_summary["complete"]))
    legend = {}
    if want_lines:
        legend.update({"form_line": "an edge of the shape, found from the mesh alone", "texture_line": "a boundary or thin line in the Base Color image",
                       "offset": "distance along the surface from the form line to the texture line; positive toward offset.plus_side"})
    if want_details:
        legend.update({
            "relief": "a small raised or sunk part of the mesh, measured against the surface around it",
            "paint": "a compact patch of the Base Color image that differs from the colour around it",
            "shift": "from the middle of the relief to the middle of its paint, along the surface; in_place when within shift.tolerance",
            "reading": "for paint with no relief under it: shade_without_cause_in_form (same hue, soft edge, no step beside it: light or shadow "
                       "that is in the picture and not in the shape), shade_beside_a_step, patch_without_relief",
        })
    data = {
        "object": obj.name, "source": "evaluated_mesh", "scope": scope, "looked_for": [name for name, on in (("lines", want_lines), ("details", want_details)) if on],
        "units": {"length": "world_units", "world_unit_in_metres": float(bpy.context.scene.unit_settings.scale_length)},
        "indices": {"triangle": "evaluated loop triangle", "polygon": "evaluated polygon", "match_authored_mesh": bool(same_topology)},
        "legend": legend,
        "materials": records,
        **summary,
        "complete": complete,
        "seconds": {**seconds, "total": time.perf_counter() - started},
        "images": image_records,
        "overlay": receipt,
    }
    if detail_summary is not None:
        data["details"] = detail_summary
    data = _rounded(data)
    brief = {"object": obj.name, "complete": complete, "looked_for": data["looked_for"],
             "images": [{key: record[key] for key in ("role", "content_index", "finding", "detail") if key in record} for record in image_records]}
    if want_lines:
        brief["form_lines"] = {key: data["form_lines"][key] for key in ("count", "by_state")}
        brief["findings"] = [{"id": item["id"], "relation": item["relation"], "form_line": item["form_line"]["index"],
                              "texture_line": item["texture_line"]["kind"], "offset": {key: item["offset"][key] for key in ("min", "median", "max")}}
                             for item in data["findings"]]
    if want_details:
        brief["details"] = {"count": data["details"]["count"], "by_class": data["details"]["by_class"], "listed": [
            {"id": item["id"], "class": item["class"], **{key: item[key] for key in ("relation", "reading") if key in item},
             **({"shift": item["shift"]["distance"], "width": item["relief"]["width"]} if "shift" in item else {}),
             "at": item.get("relief", item.get("paint"))["at"]["point"]} for item in data["details"]["listed"]]}
    content.insert(0, {"type": "text", "text": json.dumps(brief)})
    return _result(envelope(request_id, "complete" if complete else "partial", data, []), content)


TOOLS = {
    "inspect_texture_alignment": {
        "fn": inspect_texture_alignment,
        "description": (
            "Scan one mesh object (or its selected faces) for places where the Base Color texture and the shape disagree. One call finds and "
            "measures everything itself; the caller only names the object. Two scans, chosen with `look_for`. "
            "Lines: form lines from creases of the evaluated mesh, texture lines (a colour or pattern boundary, or a thin line such as a "
            "stitch) from the image, searched within `corridor` of each form line; per finding the signed distance along the surface, runs "
            "where the lines coincide or differ, and stations. "
            "Details: small raised or sunk parts of the mesh (a button, a buckle) and compact patches of paint up to `detail_size` across. "
            "Each relief is paired with its paint and the shift of the paint off the relief is measured (`relief_with_paint`: in_place, "
            "shifted, different_shape). Relief with no paint of its own (`relief_only`) and paint with no relief under it (`paint_only`) are "
            "listed too; the latter is read as `shade_without_cause_in_form` (same hue, soft edge, no step beside it: light or shadow baked "
            "into the picture), `shade_beside_a_step` or `patch_without_relief`. "
            "Returns world points with mesh addresses (triangle, polygon, barycentric, UV) and PNGs: overviews with numbered findings and "
            "details, the surface unrolled along a form line, close-ups (yellow: form, red: texture). States facts only; it does not decide "
            "which side is wrong and edits nothing. Blocks Blender for up to `max_seconds`; status is partial when something was left "
            "unexamined: narrow with `scope`, `look_for` or `form_lines`, or raise the limit. Object Mode only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "scope": {"type": "string", "enum": ["object", "selected_faces"], "default": "object"},
                "look_for": {"type": "string", "enum": ["both", "lines", "details"],
                             "description": "Which scan to run. Default: both; lines when `form_lines` is given. With both, details get at most half "
                                            "of `max_seconds` and lines the rest."},
                "uv_set": {"type": "string", "description": "UV layer to read the image with. Default: the one the Base Color image node uses."},
                "image": {"type": "string", "description": "Name of the image to use when several feed Base Color."},
                "corridor": {"type": "number", "minimum": 1e-9, "description": "Half width searched around a form line, world units. Default: 50 sampling steps."},
                "step": {"type": "number", "minimum": 1e-9, "description": "Sampling step on the surface, world units. Default: two texels."},
                "detail_size": {"type": "number", "minimum": 1e-9,
                                "description": "Widest detail looked for, world units. Default: 3 % of the bounding-box diagonal. Details narrower "
                                               "than an eighth of it are not seen: lower it to find smaller ones."},
                "min_angle_degrees": {"type": "number", "minimum": 1, "maximum": 90, "default": 12},
                "form_lines": {"type": "array", "items": {"type": "integer", "minimum": 0}, "maxItems": 64,
                               "description": "Examine only these form lines (indices from an earlier call with the same object state, scope and options). "
                                              "A texture line beside one of them is still reported on the form line it runs nearest to."},
                "max_seconds": {"type": "number", "minimum": 1, "maximum": 120, "default": 20},
                "max_findings": {"type": "integer", "minimum": 1, "maximum": 40, "default": 8},
                "max_details": {"type": "integer", "minimum": 1, "maximum": 40, "default": 12,
                                "description": "How many details are listed; what is out of place comes first."},
                "pictures": {"type": "integer", "minimum": 0, "maximum": 8, "default": 3,
                             "description": "How many findings get a strip and a close-up picture, and how many details get a close-up."},
                "overview": {"type": "boolean", "default": True},
                "overlay": {"type": "boolean", "default": False,
                            "description": "Also draw the lines and a ring round every listed relief and paint in the 3D viewport "
                                           "(layers texture_alignment_form and texture_alignment_texture)."},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}
