# SPDX-License-Identifier: GPL-3.0-or-later
"""Show where a texture boundary and a form edge of a mesh object do and do not run together.

The caller names an object (or its selected faces). The tool finds the form lines from the
mesh, the texture lines from the Base Color image, and measures the distance between each
pair along the surface. It reports lines, mesh addresses and pictures. It does not judge
which line is right and changes nothing in the scene.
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


def inspect_texture_alignment(object_id, scope="object", uv_set="", image="", corridor=None, step=None, min_angle_degrees=None,
                              form_lines=None, max_seconds=20.0, max_findings=8, pictures=3, overview=True, overlay=False):
    request_id = _request()
    started = time.perf_counter()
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
    wanted = None if form_lines is None else {int(index) for index in form_lines}
    options = {"corridor": corridor, "step": step, "min_angle_degrees": min_angle_degrees}
    result = core.analyse(co, tri, tri_poly, tri_uv, images, options, clock=time.perf_counter, deadline=started + float(max_seconds),
                          rail_filter=None if wanted is None else (lambda rail: rail.index in wanted), tri_image=tri_image, triangle_mask=mask)
    analysed = time.perf_counter()
    summary = core.summarise(result, max_findings=int(max_findings))
    listed = summary["form_lines"]["listed"]
    summary["form_lines"]["listed"] = [line for line in listed if line["findings"]] + [line for line in listed if not line["findings"]][:MAX_LISTED_FORM_LINES]
    summary["form_lines"]["listed_count"] = len(summary["form_lines"]["listed"])
    shown = result["findings"][:int(max_findings)]
    content, image_records = [], []

    def attach(role, title, description, picture, about, finding=None):
        if picture is None:
            return
        png = _png(picture, title, description)
        record = {**about, "role": role, "title": title, "mime_type": "image/png", "width": int(picture.shape[1]), "height": int(picture.shape[0]),
                  "content_index": len(content) + 1, "sha256": hashlib.sha256(png).hexdigest()}
        if finding is not None:
            record["finding"] = finding
        image_records.append(record)
        content.append({"type": "image", "data": base64.b64encode(png).decode("ascii"), "mimeType": "image/png"})

    if overview and shown:
        picture, about = views.overview_picture(result, shown, images, tri_image)
        attach("overview", "Findings on the object", "Both broad sides. Yellow: form lines. Red: texture lines. Numbers: finding ids.", picture, about or {})
    for number, item in enumerate(shown[:int(pictures)]):
        picture, about = views.strip_picture(item)
        attach("strip", f"Finding {number}: surface unrolled along the form line",
               "Left to right runs along the form line, plus side at the top. Yellow: form line. Red: texture line.", picture, about, number)
        picture, about = views.surface_picture(result, item, images, tri_image)
        attach("surface", f"Finding {number}: on the model where the lines are farthest apart",
               "Face-on view. Yellow: form line. Red: texture line.", picture, about or {}, number)
    receipt = None
    if overlay:
        form, texture = [], []
        for item in shown:
            form_points, texture_points, _ = views.finding_lines(item)
            form += _segments(form_points)
            texture += _segments(texture_points)
        agent_desk.overlay_draw(layer=FORM_OVERLAY, segments=form[:agent_desk.MAX_SEGMENTS], color=[1.0, 0.84, 0.04, 1.0], width=4.0)
        receipt = agent_desk.overlay_draw(layer=TEXTURE_OVERLAY, segments=texture[:agent_desk.MAX_SEGMENTS], color=[1.0, 0.18, 0.33, 1.0], width=2.5)
        receipt = {"layers": [FORM_OVERLAY, TEXTURE_OVERLAY], "form_segments": min(len(form), agent_desk.MAX_SEGMENTS),
                   "texture_segments": min(len(texture), agent_desk.MAX_SEGMENTS), "clear_with": "overlay_clear"}
    data = {
        "object": obj.name, "source": "evaluated_mesh", "scope": scope,
        "units": {"length": "world_units", "world_unit_in_metres": float(bpy.context.scene.unit_settings.scale_length)},
        "indices": {"triangle": "evaluated loop triangle", "polygon": "evaluated polygon", "match_authored_mesh": bool(same_topology)},
        "legend": {"form_line": "an edge of the shape, found from the mesh alone", "texture_line": "a boundary or thin line in the Base Color image",
                   "offset": "distance along the surface from the form line to the texture line; positive toward offset.plus_side"},
        "materials": records,
        **summary,
        "seconds": {"analysis": analysed - started, "total": time.perf_counter() - started},
        "images": image_records,
        "overlay": receipt,
    }
    data = _rounded(data)
    brief = {"object": obj.name, "complete": data["complete"], "form_lines": {key: data["form_lines"][key] for key in ("count", "by_state")},
             "findings": [{"id": item["id"], "relation": item["relation"], "form_line": item["form_line"]["index"],
                           "texture_line": item["texture_line"]["kind"], "offset": {key: item["offset"][key] for key in ("min", "median", "max")}}
                          for item in data["findings"]],
             "images": [{key: record[key] for key in ("role", "content_index") if key in record} | ({"finding": record["finding"]} if "finding" in record else {})
                        for record in image_records]}
    content.insert(0, {"type": "text", "text": json.dumps(brief)})
    return _result(envelope(request_id, "complete" if data["complete"] else "partial", data, []), content)


TOOLS = {
    "inspect_texture_alignment": {
        "fn": inspect_texture_alignment,
        "description": (
            "Scan one mesh object (or its selected faces) for places where a boundary of the Base Color texture and an edge of the shape "
            "run together, drift apart or part ways. Finds both lines itself: form lines from creases of the evaluated mesh, texture lines "
            "(a colour or pattern boundary, or a thin line such as a stitch) from the image, searched within `corridor` of each form line. "
            "Returns per finding the signed distance along the surface, runs where the lines coincide or differ, stations with world points "
            "and mesh addresses (triangle, polygon, barycentric, UV), and PNGs: an overview, the surface unrolled along the form line, and a "
            "close-up on the model (yellow form line, red texture line). States facts only; it does not decide which line is wrong and edits "
            "nothing. Blocks Blender for up to `max_seconds`; status is partial when form lines were left unexamined: narrow with "
            "`scope`, `form_lines` or raise the limit. Object Mode only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "scope": {"type": "string", "enum": ["object", "selected_faces"], "default": "object"},
                "uv_set": {"type": "string", "description": "UV layer to read the image with. Default: the one the Base Color image node uses."},
                "image": {"type": "string", "description": "Name of the image to use when several feed Base Color."},
                "corridor": {"type": "number", "minimum": 1e-9, "description": "Half width searched around a form line, world units. Default: 50 sampling steps."},
                "step": {"type": "number", "minimum": 1e-9, "description": "Sampling step on the surface, world units. Default: two texels."},
                "min_angle_degrees": {"type": "number", "minimum": 1, "maximum": 90, "default": 12},
                "form_lines": {"type": "array", "items": {"type": "integer", "minimum": 0}, "maxItems": 64,
                               "description": "Examine only these form lines (indices from an earlier call with the same object state, scope and options). "
                                              "A texture line beside one of them is still reported on the form line it runs nearest to."},
                "max_seconds": {"type": "number", "minimum": 1, "maximum": 120, "default": 20},
                "max_findings": {"type": "integer", "minimum": 1, "maximum": 40, "default": 8},
                "pictures": {"type": "integer", "minimum": 0, "maximum": 8, "default": 3, "description": "How many findings get a strip and a close-up picture."},
                "overview": {"type": "boolean", "default": True},
                "overlay": {"type": "boolean", "default": False, "description": "Also draw the lines in the 3D viewport (layers texture_alignment_form and texture_alignment_texture)."},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}
