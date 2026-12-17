# SPDX-License-Identifier: GPL-3.0-or-later
"""BAB-68 and BAB-72 proof package: one call finds where a texture and a shape disagree.

Builds surfaces with a known answer (tests/texture_alignment_fixtures.py) in an isolated
background Blender (never the owner's), calls `inspect_texture_alignment` through `bab`
and checks what comes back against the fixture, not against the tool's own code:

- a cuff whose rib ends on the edge at one place and up to 4 mm past it elsewhere: one
  finding, the right relation, every station within tolerance of the painted boundary;
- the same cuff with the rib ending on the edge, with one texture everywhere, and with a
  boundary of pattern only;
- a soft fold made of many small creases, a stitch beside a fold, a round tube with a
  painted ring (colour only: no form line, so no number);
- pictures: overview, unrolled strip and close-up exist, decode and show both lines;
- a panel with eight details (BAB-72): buttons with their paint in place and shifted, a sunk
  one, a buckle, relief without paint, paint without relief, a soft shade with nothing in the
  form to cast it; every one named with its class, the shift measured against the drawn one,
  addresses, pictures with both outlines;
- refusals, the face-selection scope, chosen form lines, viewport overlay under a lease;
- nothing in the scene changes.

    python tests/texture_alignment_proof.py [--report report.json] [--images DIR]

Exit 0 when every case passes. The report lists each case with expected and actual.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import tempfile
import zlib
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import numpy as np  # noqa: E402

import texture_alignment_fixtures as fixtures  # noqa: E402
from isolated_bridge import TEMP_ROOT, isolated_bridge  # noqa: E402

TOOL = "inspect_texture_alignment"
YELLOW, RED = (255, 214, 10), (255, 45, 85)
PLACES = {"Cuff": (0.0, 0.0, 0.0), "CuffAligned": (0.3, 0.0, 0.0), "CuffPlain": (0.6, 0.0, 0.0), "CuffPattern": (0.9, 0.0, 0.0),
          "Soft": (0.0, 0.4, 0.1), "Stitch": (0.3, 0.4, 0.1), "Round": (0.6, 0.4, 0.0), "NoImage": (0.9, 0.4, 0.1), "Details": (0.0, 0.8, 0.0)}


def class_name(item):
    """The tool's one-word name of a detail, from a drawn detail or from a reported one."""
    if item["class"] == "relief_with_paint":
        return "relief_with_paint_" + item["relation"]
    return "paint_only_" + item["reading"] if item["class"] == "paint_only" else item["class"]


def build_fixtures():
    """The test objects for the line scan, built once here; Blender receives the same arrays from disk."""
    cuff, cuff_arc = fixtures.cuff_profile()
    fold, fold_arc = fixtures.bend_profile(0.04, 0.04, 35.0)
    soft, soft_arc = fixtures.bend_profile(0.04, 0.04, 40.0, steps=8)
    round_tube = np.array([(x, 0.02) for x in np.linspace(0, 0.08, 9)])
    return {
        "Cuff": fixtures.tube(cuff, cuff_arc, fixtures.wave(0.004), "rib"),
        "CuffAligned": fixtures.tube(cuff, cuff_arc, fixtures.wave(0.0), "rib"),
        "CuffPlain": fixtures.tube(cuff, cuff_arc, fixtures.wave(0.0), "plain"),
        "CuffPattern": fixtures.tube(cuff, cuff_arc, fixtures.wave(0.004), "pattern"),
        "Soft": fixtures.panel(soft, soft_arc, fixtures.constant(0.003), "shade"),
        "Stitch": fixtures.panel(fold, fold_arc, fixtures.constant(0.002), "stitch"),
        "Round": fixtures.tube(round_tube, 0.04, fixtures.wave(0.003), "shade", segments=24),
        "NoImage": fixtures.panel(fold, fold_arc, fixtures.constant(0.0), "shade"),
    }


# The bridge's script guard has no file access of its own; the arrays arrive through numpy.
SETUP = """
import bpy
import numpy as np
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)
scene = bpy.context.scene
PLACES = %(places)r
for name in sorted(PLACES):
    fixture = np.load(%(folder)r + "/" + name + ".npz")
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(fixture["co"].tolist(), [], fixture["quads"].tolist())
    mesh.update()
    layer = mesh.uv_layers.new(name="Paint")
    loop_vertex = np.empty(len(mesh.loops), dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", loop_vertex)
    layer.uv.foreach_set("vector", fixture["vertex_uv"][loop_vertex].astype(np.float32).ravel())
    obj = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(obj)
    obj.location = PLACES[name]
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    if name != "NoImage":
        pixels = fixture["image"]
        picture = bpy.data.images.new(name, pixels.shape[1], pixels.shape[0], alpha=False)
        picture.pixels.foreach_set(np.concatenate((pixels, np.ones(pixels.shape[:2] + (1,), dtype=np.float32)), axis=2).ravel())
        node = material.node_tree.nodes.new("ShaderNodeTexImage")
        node.image = picture
        shader = next(item for item in material.node_tree.nodes if item.type == "BSDF_PRINCIPLED")
        material.node_tree.links.new(node.outputs["Color"], shader.inputs["Base Color"])
    mesh.materials.append(material)
    if name == "Stitch":
        mesh.materials.append(bpy.data.materials.new(name + "Spare"))
    for polygon in mesh.polygons:
        polygon.select = False
bpy.context.view_layer.update()
result = sorted(obj.name for obj in bpy.data.objects)
"""

STATE = """
import bpy
result = {
    "objects": sorted((obj.name, tuple(round(v, 6) for v in obj.location), obj.mode, obj.select_get()) for obj in bpy.data.objects),
    "meshes": sorted((mesh.name, len(mesh.vertices), len(mesh.polygons), sum(p.select for p in mesh.polygons)) for mesh in bpy.data.meshes),
    "images": sorted((image.name, tuple(image.size), image.is_dirty) for image in bpy.data.images),
    "materials": sorted(material.name for material in bpy.data.materials),
    "active": bpy.context.view_layer.objects.active.name if bpy.context.view_layer.objects.active else None,
}
"""

SELECT = """
import bpy
mesh = bpy.data.objects['Cuff'].data
low, high = %(low)r, %(high)r
for polygon in mesh.polygons:
    polygon.select = low <= polygon.center.x <= high
result = sum(polygon.select for polygon in mesh.polygons)
"""


def read_png(path):
    """Decode an RGB8 PNG without third-party code: returns (width, height, pixel bytes by row)."""
    blob = Path(path).read_bytes()
    assert blob[:8] == b"\x89PNG\r\n\x1a\n"
    offset, payload, size = 8, bytearray(), None
    while offset < len(blob):
        length, tag = struct.unpack_from(">I4s", blob, offset)
        chunk = blob[offset + 8:offset + 8 + length]
        assert zlib.crc32(tag + chunk) == struct.unpack_from(">I", blob, offset + 8 + length)[0]
        if tag == b"IHDR":
            size = struct.unpack(">II", chunk[:8])
        elif tag == b"IDAT":
            payload.extend(chunk)
        offset += 12 + length
    width, height = size
    rows = np.frombuffer(zlib.decompress(bytes(payload)), dtype=np.uint8).reshape(height, 1 + 3 * width)
    assert not rows[:, 0].any(), "only unfiltered scanlines are written"
    return rows[:, 1:].reshape(height, width, 3), hashlib.sha256(blob).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--report", help="write the JSON report here")
    parser.add_argument("--images", help="keep the returned pictures of the first case in this folder")
    options = parser.parse_args()
    cases, environment = [], {}
    truth = build_fixtures()
    _, panel, wanted = next(fixtures.detail_cases())  # the flat panel with eight details and what was drawn on it
    truth["Details"] = panel

    def case(name, ok, expected, actual, note=""):
        cases.append({"case": name, "pass": bool(ok), "expected": expected, "actual": actual, **({"note": note} if note else {})})

    def mm(value):
        return None if value is None else round(1000.0 * value, 3)

    with isolated_bridge("bab68-") as bridge, tempfile.TemporaryDirectory(prefix="bab68-images-", dir=TEMP_ROOT) as scratch:
        def run(arguments, *extra):
            code, payload, error = bridge.call(TOOL, arguments, *extra)
            result = (payload or {}).get("result") or {} if isinstance(payload, dict) else {}
            return code, result, payload, error

        def script(code, read_only=False):
            exit_code, payload, error = bridge.call("execute_bpy_script", {"code": code, **({"read_only": True} if read_only else {})})
            if exit_code:
                raise RuntimeError(f"script failed: {error or payload}")
            return payload["result"]["result"]

        _, listed, _ = bridge.bab("instances")
        _, tools, _ = bridge.bab("tools")
        _, found, _ = bridge.bab("find", "texture", "boundary", "form", "edge")
        record = (listed or {}).get("instances", [{}])[0]
        environment = {"blender_version": record.get("blender_version"), "blend_file": record.get("blend_file") or "(unsaved factory scene)",
                       "tool_count": (tools or {}).get("count")}
        names = list((tools or {}).get("tools") or {})
        case("tool_is_listed_and_found", TOOL in names and TOOL in json.dumps(found), {"listed": True, "found_by_words": True},
             {"listed": TOOL in names, "found_by_words": TOOL in json.dumps(found)})

        assert bridge.bab("lease", "acquire", "--ttl", "600")[0] == 0, "lease acquire failed"
        for name, fixture in truth.items():
            np.savez(Path(scratch) / f"{name}.npz", **{key: fixture[key] for key in ("co", "quads", "vertex_uv", "image")})
        built = script(SETUP % {"folder": Path(scratch).as_posix(), "places": PLACES})
        bridge.bab("lease", "release")
        before = script(STATE, read_only=True)

        # ---- the cuff: the rib ends on the edge at one place and up to 4 mm past it elsewhere
        pictures = Path(options.images) if options.images else Path(scratch) / "cuff"
        code, result, payload, error = run({"object_id": "Cuff"}, "--images", str(pictures))
        data = result.get("data") or {}
        findings = data.get("findings") or []
        first = findings[0] if findings else {}
        environment["cuff_seconds"] = (data.get("seconds") or {}).get("total")
        case("cuff_one_finding_without_a_lease", code == 0 and result.get("status") == "complete" and len(findings) == 1 and data.get("findings_total") == 1,
             {"exit": 0, "status": "complete", "findings": 1}, {"exit": code, "status": result.get("status"), "findings": len(findings), "error": error})
        form, offset = first.get("form_line") or {}, first.get("offset") or {}
        case("cuff_form_line_is_the_closed_valley", form.get("kind") == "valley" and form.get("closed") is True and abs(form.get("length", 0) - 0.112) < 0.002,
             {"kind": "valley", "closed": True, "length_mm": 112.0}, {"kind": form.get("kind"), "closed": form.get("closed"), "length_mm": mm(form.get("length"))})
        fixture, place = truth["Cuff"], np.array(PLACES["Cuff"])
        sign = 1.0 if float(np.array(offset.get("plus_side", [0, 0, 0])) @ fixture["across_axis"]) > 0 else -1.0
        nearest, farthest = sorted((sign * offset.get("min", 9), sign * offset.get("max", 9)))  # toward the sleeve is positive
        case("cuff_relation_and_range", first.get("relation") == "meets_and_departs" and abs(nearest) < 0.0006 and abs(farthest - 0.004) < 0.0006,
             {"relation": "meets_and_departs", "nearest_mm": 0.0, "farthest_mm": 4.0, "tolerance_mm": 0.6},
             {"relation": first.get("relation"), "nearest_mm": mm(nearest), "farthest_mm": mm(farthest)},
             "signed toward the sleeve, whichever side the tool calls plus")
        worst_offset = worst_uv = 0.0
        for station in first.get("stations") or []:
            expected = float(fixture["truth"](np.array(station["texture_point"]) - place))
            worst_offset = max(worst_offset, abs(sign * station["offset"] - expected))
            worst_uv = max(worst_uv, abs(station["uv"][1] * fixture["arc"][-1] - (fixture["form_arc"] + expected)))
        stations = len(first.get("stations") or [])
        case("cuff_stations_match_the_painted_boundary", stations >= 8 and worst_offset < 0.0007 and worst_uv < 0.0008,
             {"stations": ">= 8", "worst_offset_error_mm": "< 0.7", "worst_uv_error_mm": "< 0.8"},
             {"stations": stations, "worst_offset_error_mm": mm(worst_offset), "worst_uv_error_mm": mm(worst_uv)},
             "offset and UV of every station against the boundary painted into the fixture image")
        saved = {item.get("index"): item for item in (payload or {}).get("images") or []} if isinstance(payload, dict) else {}
        roles, colours, hashes = [], {}, True
        for entry in data.get("images") or []:
            roles.append(entry["role"])
            saved_item = saved.get(entry["content_index"]) or {}
            if not saved_item.get("path"):
                hashes = False
                continue
            pixels, digest = read_png(saved_item["path"])
            hashes &= digest == entry["sha256"] and pixels.shape[:2] == (entry["height"], entry["width"])
            colours[entry["role"]] = [bool((pixels == np.array(colour)).all(axis=2).any()) for colour in (YELLOW, RED)]
        case("cuff_pictures_show_both_lines", roles == ["overview", "strip", "surface"] and hashes and all(all(value) for value in colours.values()) and len(colours) == 3,
             {"roles": ["overview", "strip", "surface"], "hash_and_size_match": True, "yellow_and_red_in_each": True},
             {"roles": roles, "hash_and_size_match": hashes, "yellow_red": colours})

        # ---- the other controls
        def brief(name, **arguments):
            code, result, _, error = run({"object_id": name, "pictures": 0, "overview": False, "look_for": "lines", **arguments})
            data = result.get("data") or {}
            return code, result, data, (data.get("findings") or [{}])[0], error

        code, result, data, finding, error = brief("CuffAligned")
        case("rib_ending_on_the_edge_is_coincident", finding.get("relation") == "coincident" and len(data.get("findings") or []) == 1,
             {"relation": "coincident"}, {"relation": finding.get("relation"), "max_abs_mm": mm(max(abs(finding.get("offset", {}).get("min", 9)), abs(finding.get("offset", {}).get("max", 9))))})
        code, result, data, finding, error = brief("CuffPlain")
        states = (data.get("form_lines") or {}).get("by_state")
        case("one_texture_everywhere_gives_no_finding", code == 0 and data.get("findings") == [] and states == {"no_texture_line_in_corridor": 2},
             {"findings": 0, "form_lines": {"no_texture_line_in_corridor": 2}}, {"findings": len(data.get("findings") or []), "form_lines": states})
        code, result, data, finding, error = brief("CuffPattern")
        texture = finding.get("texture_line") or {}
        case("pattern_only_boundary_is_found", finding.get("relation") == "meets_and_departs" and texture.get("delta_e", 9) < 1.0 and texture.get("pattern_change", 0) >= 0.4,
             {"relation": "meets_and_departs", "delta_e": "< 1", "pattern_change": ">= 0.4"},
             {"relation": finding.get("relation"), "delta_e": texture.get("delta_e"), "pattern_change": texture.get("pattern_change")})
        code, result, data, finding, error = brief("Soft", corridor=0.012)
        form, offset = finding.get("form_line") or {}, finding.get("offset") or {}
        case("soft_fold_is_one_line_with_a_constant_offset",
             (data.get("form_lines") or {}).get("count") == 1 and finding.get("relation") == "parallel_offset" and abs(abs(offset.get("median", 0)) - 0.003) < 0.0004
             and abs(form.get("soft_fold_width", 0) - 0.007) < 0.0005,
             {"form_lines": 1, "relation": "parallel_offset", "median_mm": 3.0, "soft_fold_width_mm": 7.0},
             {"form_lines": (data.get("form_lines") or {}).get("count"), "relation": finding.get("relation"), "median_mm": mm(offset.get("median")), "soft_fold_width_mm": mm(form.get("soft_fold_width"))})
        code, result, data, finding, error = brief("Stitch")
        offset = finding.get("offset") or {}
        slots = [(item.get("material"), item.get("state")) for item in data.get("materials") or []]
        case("stitch_is_a_thin_line_and_a_slot_without_image_is_reported",
             (finding.get("texture_line") or {}).get("kind") == "thin_line" and abs(abs(offset.get("median", 0)) - 0.002) < 0.0005 and slots == [("Stitch", "used"), ("StitchSpare", "no_base_color_image")],
             {"kind": "thin_line", "median_mm": 2.0, "materials": [["Stitch", "used"], ["StitchSpare", "no_base_color_image"]]},
             {"kind": (finding.get("texture_line") or {}).get("kind"), "median_mm": mm(offset.get("median")), "materials": slots})
        code, result, data, finding, error = brief("Round")
        case("colour_only_ring_on_a_round_tube_gives_no_number", code == 0 and (data.get("form_lines") or {}).get("count") == 0 and data.get("findings") == [],
             {"form_lines": 0, "findings": 0}, {"form_lines": (data.get("form_lines") or {}).get("count"), "findings": len(data.get("findings") or [])})

        # ---- details: raised and sunk parts of the mesh against the patches of paint that belong to them
        place = np.array(PLACES["Details"])
        code, result, payload, error = run({"object_id": "Details", "look_for": "details", "max_details": 20}, "--images", str(Path(scratch) / "details"))
        data = result.get("data") or {}
        section = data.get("details") or {}
        listed = section.get("listed") or []
        environment["details_seconds"] = (data.get("seconds") or {}).get("total")
        counts = {}
        for item in wanted:
            counts[class_name(item)] = counts.get(class_name(item), 0) + 1
        case("details_one_call_names_every_drawn_detail",
             code == 0 and result.get("status") == "complete" and data.get("looked_for") == ["details"] and "form_lines" not in data
             and section.get("count") == len(wanted) and section.get("by_class") == counts,
             {"exit": 0, "status": "complete", "looked_for": ["details"], "count": len(wanted), "by_class": counts},
             {"exit": code, "status": result.get("status"), "looked_for": data.get("looked_for"), "count": section.get("count"), "by_class": section.get("by_class"), "error": error})

        def where(record):
            return np.array((record.get("relief") or record.get("paint"))["at"]["point"])

        worst_shift = worst_uv = 0.0
        wrong = []
        for item in wanted:
            at = np.array(item["at"])
            centre = place + panel["place"](*at)
            near = min(listed, key=lambda record: float(np.linalg.norm(where(record) - centre)), default=None)
            if near is None or float(np.linalg.norm(where(near) - centre)) > 0.0025:
                wrong.append({"at": item["at"], "found": None})
                continue
            if class_name(near) != class_name(item) or ("relief" in near and near["relief"]["kind"] != item.get("kind", "raised")):
                wrong.append({"at": item["at"], "found": class_name(near), "drawn": class_name(item)})
            if "shift" in item:
                drawn_shift = panel["place"](*(at + np.array(item["shift"]))) - panel["place"](*at)
                worst_shift = max(worst_shift, float(np.linalg.norm(np.array(near["shift"]["vector"]) - drawn_shift)))
            for part in ("relief", "paint"):
                if part in near:
                    address = near[part]["at"]
                    worst_uv = max(worst_uv, float(np.linalg.norm(np.array(address["uv"]) * panel["size"] - (np.array(address["point"]) - place)[:2])))
        case("details_classes_shifts_and_addresses", len(listed) == len(wanted) and not wrong and worst_shift < 0.0003 and worst_uv < 0.0004,
             {"every_drawn_detail_found_with_its_class": True, "worst_shift_error_mm": "< 0.3", "worst_uv_error_mm": "< 0.4"},
             {"listed": len(listed), "wrong": wrong, "worst_shift_error_mm": mm(worst_shift), "worst_uv_error_mm": mm(worst_uv)},
             "class, relation or reading, raised or sunk, the shift vector against the drawn one, and the UV of every reported point")
        saved = {item.get("index"): item for item in (payload or {}).get("images") or []} if isinstance(payload, dict) else {}
        roles, colours, hashes = [], [], True
        for entry in data.get("images") or []:
            roles.append(entry["role"])
            saved_item = saved.get(entry["content_index"]) or {}
            if not saved_item.get("path"):
                hashes = False
                continue
            pixels, digest = read_png(saved_item["path"])
            hashes &= digest == entry["sha256"] and pixels.shape[:2] == (entry["height"], entry["width"])
            colours.append([bool((pixels == np.array(colour)).all(axis=2).any()) for colour in (YELLOW, RED)])
        case("details_pictures_show_the_outlines",
             roles == ["detail_overview", "detail", "detail", "detail"] and hashes and colours == [[True, True], [True, True], [True, True], [False, True]],
             {"roles": ["detail_overview", "detail", "detail", "detail"], "hash_and_size_match": True,
              "yellow_red": [[True, True], [True, True], [True, True], [False, True]]},
             {"roles": roles, "hash_and_size_match": hashes, "yellow_red": colours},
             "the two shifted buttons come first and show a relief outline and a paint outline; the third is paint with no relief, so red only")
        code, result, _, error = run({"object_id": "Details", "pictures": 0, "overview": False, "max_seconds": 60})
        data = result.get("data") or {}
        both = {"exit": code, "status": result.get("status"), "looked_for": data.get("looked_for"), "details": (data.get("details") or {}).get("count"),
                "has_form_lines": "form_lines" in data}
        case("default_call_runs_both_scans", both == {"exit": 0, "status": "complete", "looked_for": ["lines", "details"], "details": len(wanted), "has_form_lines": True},
             {"exit": 0, "status": "complete", "looked_for": ["lines", "details"], "details": len(wanted), "has_form_lines": True}, {**both, "error": error})
        code, result, _, error = run({"object_id": "Details", "pictures": 0, "overview": False, "look_for": "lines"})
        data = result.get("data") or {}
        case("lines_only_leaves_the_details_out", code == 0 and data.get("looked_for") == ["lines"] and "details" not in data,
             {"looked_for": ["lines"], "details_section": False}, {"exit": code, "looked_for": data.get("looked_for"), "details_section": "details" in data})
        code, result, _, error = run({"object_id": "Details", "pictures": 0, "overview": False, "max_seconds": 1})
        data = result.get("data") or {}
        section = data.get("details") or {}
        case("time_limit_gives_partial_and_says_so", result.get("status") == "partial" and section.get("complete") is False and section.get("stopped_by_time_limit") is True,
             {"status": "partial", "details_complete": False, "details_stopped_by_time_limit": True},
             {"status": result.get("status"), "details_complete": section.get("complete"), "details_stopped_by_time_limit": section.get("stopped_by_time_limit"),
              "charts": (section.get("searched") or {}).get("charts"), "charts_total": (section.get("searched") or {}).get("charts_total")},
             "with both scans the details get half of one second")

        # ---- refusals
        def refusal(arguments):
            code, result, payload, error = run(arguments)
            failure = ((result.get("errors") or [{}])[0]) if result else {}
            return code, failure.get("code") or json.dumps(payload)[:160], failure.get("details") or {}

        code, name, details = refusal({"object_id": "NoImage"})
        case("no_base_color_image_is_refused", code != 0 and name == "CAPABILITY_UNAVAILABLE" and details.get("materials", [{}])[0].get("state") == "no_base_color_image",
             "CAPABILITY_UNAVAILABLE", name)
        code, name, details = refusal({"object_id": "Nobody"})
        case("unknown_object_is_refused", code != 0 and name == "OBJECT_NOT_FOUND", "OBJECT_NOT_FOUND", name)
        code, name, details = refusal({"object_id": "Cuff", "threshold": 3})
        case("unknown_argument_is_refused", code != 0 and name == "INVALID_INPUT" and bool(details.get("violations")), "INVALID_INPUT with violations", {"code": name, "violations": details.get("violations")})
        code, name, details = refusal({"object_id": "Cuff", "scope": "selected_faces"})
        case("empty_selection_is_refused", code != 0 and name == "INVALID_INPUT", "INVALID_INPUT", name)

        # ---- scope and chosen lines
        assert bridge.bab("lease", "acquire", "--ttl", "600")[0] == 0, "lease acquire failed"
        try:
            script(SELECT % {"low": 0.05, "high": 1.0})
            code, result, data, finding, error = brief("Cuff", scope="selected_faces")
            away = ((data.get("form_lines") or {}).get("count"), len(data.get("findings") or []))
            script(SELECT % {"low": 0.0, "high": 0.029})
            code, result, data, finding, error = brief("Cuff", scope="selected_faces")
            near = ((data.get("form_lines") or {}).get("count"), len(data.get("findings") or []), finding.get("relation"))
            case("selected_faces_limit_the_form_lines", away == (0, 0) and near == (1, 1, "meets_and_departs"),
                 {"faces_away_from_the_edge": [0, 0], "faces_up_to_the_edge": [1, 1, "meets_and_departs"]}, {"faces_away_from_the_edge": away, "faces_up_to_the_edge": near},
                 "the cuff's own faces are selected: the edge on the border of the selection is examined, and the rib boundary past it is still seen")
            script(SELECT % {"low": 2.0, "high": 1.0})
            code, result, data, finding, error = brief("Cuff")
            index = (finding.get("form_line") or {}).get("index")
            others = [line["index"] for line in (data.get("form_lines") or {}).get("listed", []) if line["index"] != index]
            code, result, chosen, finding, error = brief("Cuff", form_lines=[index])
            implied = (run({"object_id": "Cuff", "form_lines": [index], "pictures": 0, "overview": False})[1].get("data") or {}).get("looked_for")
            code, result, rest, other, error = brief("Cuff", form_lines=others)
            states = {line["index"]: line["state"] for line in (rest.get("form_lines") or {}).get("listed", [])}
            beside = [line["index"] for line in other.get("other_form_lines") or []]
            case("chosen_form_lines_mean_the_line_scan_alone", implied == ["lines"], {"looked_for": ["lines"]}, {"looked_for": implied})
            actual = {"chosen_finding_on": (finding.get("form_line") or {}).get("index"), "other_edge_finding_on": (other.get("form_line") or {}).get("index"),
                      "other_edge_listed_beside": beside, "states": states}
            case("choosing_the_other_edge_does_not_move_the_texture_line_to_it",
                 actual == {"chosen_finding_on": index, "other_edge_finding_on": index, "other_edge_listed_beside": others,
                            "states": {index: "texture_line_found", others[0]: "texture_line_nearer_another_form_line"}},
                 {"chosen_finding_on": index, "other_edge_finding_on": index, "other_edge_listed_beside": others}, actual,
                 "the bevel has two edges; asked about the far one, the tool still gives the rib boundary to the near one and lists the far one beside it")

            # ---- overlay is a viewport write: it needs the lease the caller holds here
            code, result, data, finding, error = brief("Cuff", overlay=True)
            _, layers, _ = bridge.call("overlay_list", {})
            drawn = {layer.get("layer"): layer.get("segments") for layer in ((layers or {}).get("result") or {}).get("layers", [])} if isinstance(layers, dict) else {}
            bridge.call("overlay_clear", {})
            case("overlay_draws_both_lines", code == 0 and drawn.get("texture_alignment_form", 0) > 50 and drawn.get("texture_alignment_texture", 0) > 50,
                 {"texture_alignment_form": "> 50 segments", "texture_alignment_texture": "> 50 segments"}, {"exit": code, "layers": drawn, "error": error})
            code, result, data, finding, error = brief("Details", overlay=True, look_for="details")
            receipt = data.get("overlay") or {}
            _, layers, _ = bridge.call("overlay_list", {})
            drawn = {layer.get("layer"): layer.get("segments") for layer in ((layers or {}).get("result") or {}).get("layers", [])} if isinstance(layers, dict) else {}
            bridge.call("overlay_clear", {})
            reliefs, paints = sum("relief" in item["class"] for item in wanted), sum("paint" in item["class"] for item in wanted)
            case("overlay_rings_every_detail",
                 code == 0 and receipt.get("detail_labels") == len(wanted) and drawn.get("texture_alignment_form") == 20 * reliefs
                 and drawn.get("texture_alignment_texture", 0) >= 20 * paints,
                 {"labels": len(wanted), "texture_alignment_form": 20 * reliefs, "texture_alignment_texture": f">= {20 * paints}"},
                 {"exit": code, "labels": receipt.get("detail_labels"), "layers": drawn, "error": error},
                 "a ring of 20 segments round every relief and every paint, and a segment from each relief to its paint")
        finally:
            bridge.bab("lease", "release")
        code, result, _, error = run({"object_id": "Cuff", "pictures": 0, "overview": False, "overlay": True})
        case("overlay_without_a_lease_is_refused", code != 0, "refused", {"exit": code, "error": (error or json.dumps(result))[:160]})

        after = script(STATE, read_only=True)
        case("scene_is_unchanged", before == after and built == sorted(PLACES), {"objects": sorted(PLACES), "state": "identical before and after"},
             {"objects": built, "identical": before == after})
        environment["bab_seconds_max"] = max(bridge.seconds)
    passed = sum(item["pass"] for item in cases)
    report = {"task": "BAB-68, BAB-72", "environment": environment, "passed": passed, "total": len(cases), "cases": cases}
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if options.report:
        Path(options.report).write_text(text + "\n", encoding="utf-8")
    print(text)
    print("BAB68_PROOF_OK" if cases and passed == len(cases) else "BAB68_PROOF_FAIL")
    return 0 if cases and passed == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
