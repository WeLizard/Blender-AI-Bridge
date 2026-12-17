# SPDX-License-Identifier: GPL-3.0-or-later
"""BAB-67 proof package: one pixel of a canonical observation -> surface address.

Builds a fixture with analytic answers in an isolated background Blender (never the
owner's), observes it through `bab`, and checks `pick_surface` against ground truth
computed here from raw mesh data, not by the bridge's own code:

- the image pixel and the pick name the same object (colour of the rendered pixel);
- the hit location is the analytic world point;
- barycentric weights on the reported triangle rebuild that location;
- the UV is the corner (loop) UV interpolated on the triangle the renderer uses
  (loop_triangles), including both sides of a UV seam and a non-affine n-gon;
- source-face mapping is exact only without modifiers, otherwise `unavailable`;
- occlusion order, and refusals: background, missing UV set, out of bounds, stale.

    python tests/surface_address_proof.py [--report report.json]

Exit 0 when every case passes. The report lists each case with expected and actual.
"""

from __future__ import annotations

import argparse
import json

import struct
import sys
import tempfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from isolated_bridge import TEMP_ROOT, isolated_bridge  # noqa: E402

WIDTH = HEIGHT = 256
ORTHO_SCALE = 8.0
CAMERA_XY = (0.5, 0.0)
SESSION = "bab67-proof"
COLORS = {"Affine": (1, 0, 0), "Seam": (0, 1, 0), "Ngon": (0, 0, 1), "Subdiv": (1, 1, 0),
          "Front": (1, 0, 1), "Back": (0, 1, 1)}
HEX_CENTER, HEX_RADIUS = (2.75, 1.5), 1.0
HEX_UVS = [(0.0, 0.0), (1.0, 0.1), (0.9, 0.8), (0.3, 1.0), (0.05, 0.7), (0.2, 0.3)]

SETUP = """
import bpy, math
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)
scene = bpy.context.scene
scene.view_settings.view_transform = 'Standard'
COLORS = %(colors)r

def material(name):
    mat = bpy.data.materials.new(name + 'Mat')
    color = COLORS[name] + (1.0,)
    mat.diffuse_color = color
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    nodes.clear()
    emission = nodes.new('ShaderNodeEmission')
    emission.inputs['Color'].default_value = color
    emission.inputs['Strength'].default_value = 1.0
    output = nodes.new('ShaderNodeOutputMaterial')
    mat.node_tree.links.new(emission.outputs[0], output.inputs['Surface'])
    return mat

def make(name, vertices, faces, uvs=None, z=0.0):
    mesh = bpy.data.meshes.new(name + 'Mesh')
    mesh.from_pydata([(x, y, z) for x, y in vertices], [], faces)
    mesh.update()
    if uvs is not None:
        layer = mesh.uv_layers.new(name='UVMap')
        for polygon in mesh.polygons:
            for loop_index in polygon.loop_indices:
                vertex = mesh.loops[loop_index].vertex_index
                layer.data[loop_index].uv = uvs(polygon.index, vertices[vertex])
    obj = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(obj)
    obj.data.materials.append(material(name))
    return obj

make('Affine', [(-3, -1), (-1.5, -1), (-1.5, 1), (-3, 1)], [(0, 1, 2, 3)],
     lambda face, p: ((p[0] + 3) / 1.5, (p[1] + 1) / 2))
make('Seam', [(-1, -1), (0, -1), (1, -1), (1, 1), (0, 1), (-1, 1)], [(0, 1, 4, 5), (1, 2, 3, 4)],
     lambda face, p: ((0.1 + 0.3 * (p[0] + 1)) if face == 0 else (0.6 + 0.3 * p[0]), (p[1] + 1) / 2))
hexagon = [(%(hx)r + %(hr)r * math.cos(math.radians(60 * i)), %(hy)r + %(hr)r * math.sin(math.radians(60 * i))) for i in range(6)]
HEX_UVS = %(hex_uvs)r
make('Ngon', hexagon, [tuple(range(6))], lambda face, p: HEX_UVS[hexagon.index(p)])
subdiv = make('Subdiv', [(2.0, -2.25), (3.5, -2.25), (3.5, -0.75), (2.0, -0.75)], [(0, 1, 2, 3)],
              lambda face, p: (p[0] - 2.0, p[1] + 2.25))
modifier = subdiv.modifiers.new('Subdivision', 'SUBSURF')
modifier.levels = modifier.render_levels = 2
make('Back', [(-2.85, -3.1), (-1.65, -3.1), (-1.65, -1.9), (-2.85, -1.9)], [(0, 1, 2, 3)],
     lambda face, p: (p[0] + 2.85, p[1] + 3.1))
make('Front', [(-2.55, -2.8), (-1.95, -2.8), (-1.95, -2.2), (-2.55, -2.2)], [(0, 1, 2, 3)],
     lambda face, p: (p[0] + 2.55, p[1] + 2.8), z=0.5)
camera_data = bpy.data.cameras.new('ProofCam')
camera_data.type = 'ORTHO'
camera_data.ortho_scale = %(scale)r
camera = bpy.data.objects.new('ProofCam', camera_data)
camera.location = (%(cx)r, %(cy)r, 10.0)
scene.collection.objects.link(camera)
scene.camera = camera
world = scene.world or bpy.data.worlds.new('ProofWorld')
scene.world = world
world.use_nodes = True
background = world.node_tree.nodes.get('Background')
if background:
    background.inputs[0].default_value = (0.02, 0.02, 0.02, 1.0)
result = sorted(obj.name for obj in scene.objects)
""" % {"colors": COLORS, "hx": HEX_CENTER[0], "hy": HEX_CENTER[1], "hr": HEX_RADIUS, "hex_uvs": HEX_UVS,
       "scale": ORTHO_SCALE, "cx": CAMERA_XY[0], "cy": CAMERA_XY[1]}

DUMP = """
import bpy
out = {}
for name in %r:
    obj = bpy.data.objects[name]
    mesh = obj.data
    mesh.calc_loop_triangles()
    layer = mesh.uv_layers.get('UVMap')
    out[name] = {
        'modifiers': [m.type for m in obj.modifiers],
        'matrix_world': [list(row) for row in obj.matrix_world],
        'vertices': [list(obj.matrix_world @ v.co) for v in mesh.vertices],
        'loop_vertex': [loop.vertex_index for loop in mesh.loops],
        'loop_uv': [list(item.uv) for item in layer.data] if layer else None,
        'loop_triangles': [{'loops': list(t.loops), 'vertices': list(t.vertices), 'polygon': t.polygon_index}
                           for t in mesh.loop_triangles],
    }
result = out
"""


def to_pixel(x, y):
    frame_w, frame_h = ORTHO_SCALE, ORTHO_SCALE * HEIGHT / WIDTH
    return ((x - CAMERA_XY[0]) / frame_w + 0.5) * WIDTH, (0.5 - (y - CAMERA_XY[1]) / frame_h) * HEIGHT


def barycentric_2d(p, a, b, c):
    det = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
    wa = ((b[1] - c[1]) * (p[0] - c[0]) + (c[0] - b[0]) * (p[1] - c[1])) / det
    wb = ((c[1] - a[1]) * (p[0] - c[0]) + (a[0] - c[0]) * (p[1] - c[1])) / det
    return wa, wb, 1.0 - wa - wb


def truth_uv(mesh, point):
    """UV interpolated on the loop triangle (renderer tessellation) that contains point."""
    for triangle in mesh["loop_triangles"]:
        corners = [mesh["vertices"][index] for index in triangle["vertices"]]
        weights = barycentric_2d(point, *corners)
        if min(weights) >= -1e-9:
            uvs = [mesh["loop_uv"][loop] for loop in triangle["loops"]]
            return [sum(w * uv[axis] for w, uv in zip(weights, uvs)) for axis in (0, 1)], triangle
    return None, None


def read_png(path):
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    offset, chunks, header = 8, [], None
    while offset < len(data):
        length, kind = struct.unpack(">I4s", data[offset:offset + 8])
        body = data[offset + 8:offset + 8 + length]
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            chunks.append(body)
        offset += 12 + length
    width, height, depth, color_type = header[:4]
    if depth != 8 or color_type not in (2, 6):
        raise ValueError(f"unsupported PNG depth {depth} colour type {color_type}")
    channels = 3 if color_type == 2 else 4
    raw = zlib.decompress(b"".join(chunks))
    stride = width * channels
    rows, previous, position = [], bytearray(stride), 0
    for _ in range(height):
        kind, line = raw[position], bytearray(raw[position + 1:position + 1 + stride])
        position += 1 + stride
        for i in range(stride):
            left = line[i - channels] if i >= channels else 0
            up = previous[i]
            corner = previous[i - channels] if i >= channels else 0
            if kind == 1:
                line[i] = (line[i] + left) & 255
            elif kind == 2:
                line[i] = (line[i] + up) & 255
            elif kind == 3:
                line[i] = (line[i] + (left + up) // 2) & 255
            elif kind == 4:
                estimate = left + up - corner
                pa, pb, pc = abs(estimate - left), abs(estimate - up), abs(estimate - corner)
                line[i] = (line[i] + (left if pa <= pb and pa <= pc else up if pb <= pc else corner)) & 255
        rows.append(bytes(line))
        previous = line
    return width, height, lambda x, y: tuple(rows[y][x * channels:x * channels + 3])


def classify(rgb):
    peak = max(rgb)
    if peak < 40:
        return "background"
    normal = [value / peak for value in rgb]
    return min(COLORS, key=lambda name: sum((a - b) ** 2 for a, b in zip(normal, COLORS[name])))


def close(a, b, tolerance):
    return a is not None and b is not None and len(a) == len(b) and all(abs(x - y) <= tolerance for x, y in zip(a, b))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--report", help="write the JSON report here")
    options = parser.parse_args()
    cases, environment = [], {}

    def case(name, ok, expected, actual, note=""):
        cases.append({"case": name, "pass": bool(ok), "expected": expected, "actual": actual, **({"note": note} if note else {})})

    with isolated_bridge("bab67-") as bridge, tempfile.TemporaryDirectory(prefix="bab67-images-", dir=TEMP_ROOT) as images:
        def data(result):
            return ((result or {}).get("result") or {}).get("data") or {}

        _, listed, _ = bridge.bab("instances")
        _, tools, _ = bridge.bab("tools")
        code, capabilities, error = bridge.call("get_capabilities", {"session_id": SESSION})
        session = data(capabilities).get("capabilities", {}).get("session") or data(capabilities).get("session") or {}
        record = (listed or {}).get("instances", [{}])[0]
        environment = {"instance_id": record.get("instance_id"), "blender_version": record.get("blender_version"),
                       "blend_file": record.get("blend_file") or "(unsaved factory scene)", "tool_count": (tools or {}).get("count"),
                       "adapter_revision": session.get("adapter_revision"), "capabilities_exit": code}

        assert bridge.bab("lease", "acquire", "--ttl", "600")[0] == 0, "lease acquire failed"
        try:
            code, setup, error = bridge.call("execute_bpy_script", {"code": SETUP})
            if code:
                raise RuntimeError(f"fixture setup failed: {error or setup}")
            code, dump, error = bridge.call("execute_bpy_script", {"code": DUMP % list(COLORS), "read_only": True})
            meshes = dump["result"]["result"]
            def observe(consistency):
                return bridge.call("observe_scene", {
                    "session_id": SESSION,
                    "view": {"kind": "scene_camera", "camera_id": "ProofCam", "resolution": {"width": WIDTH, "height": HEIGHT}},
                    "channels": ["rgb"], "consistency": consistency, "allow_partial": True,
                    "delivery": {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"},
                }, "--images", images)

            code, observed, error = observe("live_revision_guarded")
            observation_id = data(observed).get("observation_id")
            _, frozen, _ = observe("immutable_snapshot")
            frozen_id = data(frozen).get("observation_id")
            environment["immutable_observation_id"] = frozen_id
            if code or not observation_id:
                raise RuntimeError(f"observe_scene failed ({code}): {error or observed}")
            environment["observation_id"] = observation_id
            png = (observed.get("images") or [{}])[0].get("path")
            width, height, pixel_at = read_png(png)
            environment["image"] = {"width": width, "height": height}
            scale = width / WIDTH

            def pick(x, y, frozen_mode=False, **extra):
                target = frozen_id if frozen_mode else observation_id
                arguments = {"observation": {"observation_id": target, "access_mode": "immutable_snapshot" if frozen_mode else "live_if_unchanged"},
                             "image_artifact_id": f"artifact-{target}-source",
                             "pixel": {"x": x, "y": y, "coordinate_space": "source_pixels"},
                             "layer_policy": "first_visible", "include_uv_overlap_impact": False, **extra}
                code, result, error = bridge.call("pick_surface", arguments)
                envelope = (result or {}).get("result") or {}
                errors = envelope.get("errors") or []
                return code, data(result), (errors[0].get("code") if errors else None) or (error or None)

            def surface_case(name, obj, world, expected_uv=None, uv_tolerance=1e-4):
                px, py = to_pixel(*world)
                code, picked, error = pick(px, py)
                hit = picked.get("hit") or {}
                mesh = meshes[obj]
                problems = []
                if code or hit.get("object") != obj:
                    problems.append(f"object {hit.get('object')} (exit {code}, {error})")
                location = hit.get("location")
                if not close(location, [world[0], world[1], location[2] if location else 0], 1e-4):
                    problems.append(f"location {location}")
                triangle_index = hit.get("triangle_index")
                weights = hit.get("barycentric")
                triangle = mesh["loop_triangles"][triangle_index] if isinstance(triangle_index, int) and triangle_index < len(mesh["loop_triangles"]) else None
                rebuilt = None
                if triangle and weights and not mesh["modifiers"]:
                    if triangle["vertices"] != hit.get("triangle_vertices"):
                        problems.append(f"triangle vertices {hit.get('triangle_vertices')} != loop_triangles {triangle['vertices']}")
                    if triangle["loops"] != hit.get("triangle_loops"):
                        problems.append(f"triangle loops {hit.get('triangle_loops')} != loop_triangles {triangle['loops']}")
                    corners = [mesh["vertices"][index] for index in triangle["vertices"]]
                    rebuilt = [sum(w * corner[axis] for w, corner in zip(weights, corners)) for axis in range(3)]
                    if not close(rebuilt, location, 1e-4):
                        problems.append(f"barycentric rebuild {rebuilt} != location {location}")
                reported_uv = (hit.get("uv") or {}).get("uv")
                truth, truth_triangle = (expected_uv, None) if expected_uv is not None else truth_uv(mesh, world)
                if truth is not None and not close(reported_uv, truth, uv_tolerance):
                    problems.append(f"uv {reported_uv} != truth {[round(v, 6) for v in truth]}")
                if triangle and weights and mesh["loop_uv"] and not mesh["modifiers"]:
                    on_reported = [sum(w * mesh["loop_uv"][loop][axis] for w, loop in zip(weights, triangle["loops"])) for axis in (0, 1)]
                    if not close(reported_uv, on_reported, uv_tolerance):
                        problems.append(f"uv {reported_uv} is not the corner UVs of the reported triangle {[round(v, 6) for v in on_reported]}")
                mapping = (hit.get("source_face_mapping") or {}).get("status")
                expected_mapping = "unavailable" if mesh["modifiers"] else "exact"
                if mapping != expected_mapping:
                    problems.append(f"source mapping {mapping} != {expected_mapping}")
                sx, sy = min(width - 1, int(px * scale)), min(height - 1, int(py * scale))
                seen = classify(pixel_at(sx, sy))
                if seen != obj:
                    problems.append(f"image pixel shows {seen}")
                case(name, not problems,
                     {"object": obj, "world": list(world), "uv": [round(v, 6) for v in truth] if truth else None, "source_mapping": expected_mapping},
                     {"object": hit.get("object"), "location": location, "triangle_index": triangle_index, "barycentric": weights,
                      "uv": reported_uv, "source_mapping": mapping, "image_pixel": seen, "pixel": [round(px, 3), round(py, 3)]},
                     "; ".join(problems))

            surface_case("affine_quad", "Affine", (-2.25, 0.3), [0.5, 0.65])
            surface_case("affine_quad_corner_triangle", "Affine", (-1.6, -0.9), [(-1.6 + 3) / 1.5, 0.05])
            surface_case("seam_left_island", "Seam", (-0.02, 0.0), [0.1 + 0.3 * 0.98, 0.5])
            surface_case("seam_right_island", "Seam", (0.02, 0.0), [0.6 + 0.3 * 0.02, 0.5])
            for index, offset in enumerate(((0.6, 0.1), (-0.5, -0.4), (0.0, 0.7), (-0.2, 0.05))):
                surface_case(f"ngon_nonaffine_{index}", "Ngon", (HEX_CENTER[0] + offset[0], HEX_CENTER[1] + offset[1]))
            surface_case("subdivision_modifier", "Subdiv", (2.75, -1.5), None)

            px, py = to_pixel(-2.25, -2.5)
            code, picked, error = pick(px, py)
            case("occlusion_first_visible", (picked.get("hit") or {}).get("object") == "Front", "Front", (picked.get("hit") or {}).get("object"))
            code, picked, error = pick(px, py, layer_policy="all_intersections")
            order = [hit.get("object") for hit in picked.get("hits") or []]
            case("occlusion_all_intersections", order[:2] == ["Front", "Back"], ["Front", "Back"], order)
            code, picked, error = pick(px, py, layer_policy="selected_objects_only", object_ids=["Back"])
            occluders = [hit.get("object") for hit in picked.get("occluders") or []]
            case("occlusion_selected_hidden_target", (picked.get("hit") or {}).get("object") == "Back" and "Front" in occluders,
                 {"hit": "Back", "occluders": ["Front"]}, {"hit": (picked.get("hit") or {}).get("object"), "occluders": occluders})

            code, _, error = pick(*to_pixel(4.3, 3.8))
            case("background_refused", error == "NO_SURFACE_HIT", "NO_SURFACE_HIT", error)
            code, _, error = pick(*to_pixel(-2.25, 0.3), uv_set_id="Missing")
            case("missing_uv_set_refused", error == "UV_UNAVAILABLE", "UV_UNAVAILABLE", error)
            code, _, error = pick(WIDTH + 1, 5)
            case("out_of_bounds_refused", error == "OUT_OF_BOUNDS", "OUT_OF_BOUNDS", error)
            code, _, _ = bridge.call("execute_bpy_script", {"code": "import bpy\nbpy.data.objects['Affine'].location.x += 0.25\nresult = True\n"})
            code, _, error = pick(*to_pixel(-2.25, 0.3))
            case("stale_observation_refused", error == "STALE_OBSERVATION", "STALE_OBSERVATION", error)

            # The frozen snapshot answers after the scene changed, with the same address rules.
            world = (HEX_CENTER[0] + 0.6, HEX_CENTER[1] + 0.1)
            truth, _ = truth_uv(meshes["Ngon"], world)
            code, picked, error = pick(*to_pixel(*world), frozen_mode=True)
            hit = picked.get("hit") or {}
            case("immutable_ngon_uv_after_change", hit.get("object") == "Ngon" and close((hit.get("uv") or {}).get("uv"), truth, 1e-4),
                 {"object": "Ngon", "uv": [round(v, 6) for v in truth]}, {"object": hit.get("object"), "uv": (hit.get("uv") or {}).get("uv"), "error": error})
            code, picked, error = pick(*to_pixel(-2.25, 0.3), frozen_mode=True)
            hit = picked.get("hit") or {}
            case("immutable_keeps_old_position", hit.get("object") == "Affine" and close((hit.get("uv") or {}).get("uv"), [0.5, 0.65], 1e-4),
                 {"object": "Affine", "uv": [0.5, 0.65]}, {"object": hit.get("object"), "uv": (hit.get("uv") or {}).get("uv"), "error": error})
            code, picked, error = pick(*to_pixel(-2.25, -2.5), frozen_mode=True, layer_policy="selected_objects_only", object_ids=["Back"])
            occluders = [item.get("object") for item in picked.get("occluders") or []]
            case("immutable_selected_hidden_target", (picked.get("hit") or {}).get("object") == "Back" and "Front" in occluders,
                 {"hit": "Back", "occluders": ["Front"]}, {"hit": (picked.get("hit") or {}).get("object"), "occluders": occluders, "error": error})
        finally:
            bridge.bab("lease", "release")
        environment["bab_seconds_max"] = max(bridge.seconds)
    passed = sum(item["pass"] for item in cases)
    report = {"task": "BAB-67", "environment": environment, "passed": passed, "total": len(cases), "cases": cases}
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if options.report:
        Path(options.report).write_text(text + "\n", encoding="utf-8")
    print(text)
    print("BAB67_PROOF_OK" if cases and passed == len(cases) else "BAB67_PROOF_FAIL")
    return 0 if cases and passed == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
