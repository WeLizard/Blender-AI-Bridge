# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded, read-only glTF 2.0 character artifact evidence, without bpy import.

Only the named local file and embedded GLB/data-URI bytes are read. URI resources
are never opened. This is a focused geometry/skin gate, not a glTF validator,
Blender source comparison, expression-quality review or target-engine test.
"""
from __future__ import annotations

import base64
import binascii
import json
import math
from pathlib import Path
import struct
import time

ARKIT52_CHANNELS = (
    "eyeBlinkLeft", "eyeLookDownLeft", "eyeLookInLeft", "eyeLookOutLeft",
    "eyeLookUpLeft", "eyeSquintLeft", "eyeWideLeft", "eyeBlinkRight",
    "eyeLookDownRight", "eyeLookInRight", "eyeLookOutRight", "eyeLookUpRight",
    "eyeSquintRight", "eyeWideRight", "jawForward", "jawLeft", "jawRight", "jawOpen",
    "mouthClose", "mouthFunnel", "mouthPucker", "mouthLeft", "mouthRight",
    "mouthSmileLeft", "mouthSmileRight", "mouthFrownLeft", "mouthFrownRight",
    "mouthDimpleLeft", "mouthDimpleRight", "mouthStretchLeft", "mouthStretchRight",
    "mouthRollLower", "mouthRollUpper", "mouthShrugLower", "mouthShrugUpper",
    "mouthPressLeft", "mouthPressRight", "mouthLowerDownLeft", "mouthLowerDownRight",
    "mouthUpperUpLeft", "mouthUpperUpRight", "browDownLeft", "browDownRight",
    "browInnerUp", "browOuterUpLeft", "browOuterUpRight", "cheekPuff",
    "cheekSquintLeft", "cheekSquintRight", "noseSneerLeft", "noseSneerRight", "tongueOut",
)
MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_ACCESSOR_ELEMENTS = 4_000_000
EPSILON = 1e-7
_COMPONENTS = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2),
               5123: ("H", 2), 5125: ("I", 4), 5126: ("f", 4)}
_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}


class _Invalid(ValueError):
    pass


class _Unavailable(ValueError):
    pass


def _integer(value, label, minimum=0):
    if type(value) is not int or value < minimum:
        raise _Invalid(f"{label}: expected integer >= {minimum}")
    return value


def _reference(items, index, label):
    index = _integer(index, label)
    if index >= len(items):
        raise _Invalid(f"{label}: index {index} outside {len(items)} items")
    return items[index]


def _verdict(values):
    values = list(values)
    return "fail" if "fail" in values else "unverified" if not values or "unverified" in values else "pass"


def _load(path, limit):
    path = Path(path)
    if path.suffix.lower() not in {".glb", ".gltf"}:
        raise _Invalid("Expected a local .glb or .gltf file")
    if path.stat().st_size > limit:
        raise _Unavailable("file_byte_budget")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise _Unavailable("file_byte_budget")
    binary = None
    if path.suffix.lower() == ".glb":
        if len(raw) < 20:
            raise _Invalid("Truncated GLB header")
        magic, version, length = struct.unpack_from("<4sII", raw)
        if magic != b"glTF" or version != 2 or length != len(raw):
            raise _Invalid("Invalid GLB magic, version or declared length")
        offset, chunks = 12, []
        while offset < len(raw):
            if offset + 8 > len(raw):
                raise _Invalid("Truncated GLB chunk header")
            size, kind = struct.unpack_from("<II", raw, offset)
            offset += 8
            if size % 4 or offset + size > len(raw):
                raise _Invalid("Invalid GLB chunk extent/alignment")
            chunks.append((kind, raw[offset:offset + size]))
            offset += size
        if chunks[0][0] != 0x4E4F534A or sum(kind == 0x4E4F534A for kind, _ in chunks) != 1:
            raise _Invalid("GLB must start with exactly one JSON chunk")
        bins = [i for i, (kind, _) in enumerate(chunks) if kind == 0x004E4942]
        if len(bins) > 1 or bins and bins[0] != 1:
            raise _Invalid("GLB BIN chunk must occur at most once, second")
        binary = chunks[bins[0]][1] if bins else None
        raw = chunks[0][1]
    doc = json.loads(raw.decode("utf-8"), parse_constant=lambda token: (_ for _ in ()).throw(_Invalid(f"Nonfinite JSON {token}")))
    if not isinstance(doc, dict) or not isinstance(doc.get("asset"), dict) or doc["asset"].get("version") != "2.0":
        raise _Invalid("Expected glTF asset.version 2.0")
    return doc, binary


class _Reader:
    def __init__(self, doc, binary, max_elements, deadline):
        self.doc, self.deadline, self.remaining = doc, deadline, max_elements
        self.buffers, self.cache = [], {}
        for key in ("buffers", "bufferViews", "accessors", "meshes", "nodes", "skins", "scenes", "materials", "animations", "textures", "images", "samplers", "cameras"):
            if not isinstance(doc.get(key, []), list) or any(not isinstance(row, dict) for row in doc.get(key, [])):
                raise _Invalid(f"{key} must be an array of objects")
        for i, buffer in enumerate(doc.get("buffers", [])):
            length = _integer(buffer.get("byteLength"), "buffer.byteLength", 1)
            uri = buffer.get("uri")
            if uri is None:
                data = binary if i == 0 else None
                if data is None:
                    raise _Invalid("Buffer has no URI and no matching GLB BIN chunk")
                if not length <= len(data) <= length + 3:
                    raise _Invalid("GLB buffer length does not match BIN chunk")
            elif not isinstance(uri, str):
                raise _Invalid("buffer.uri must be a string")
            elif uri.startswith(("data:application/octet-stream;base64,", "data:application/gltf-buffer;base64,")):
                try:
                    data = base64.b64decode(uri.split(",", 1)[1], validate=True)
                except (ValueError, binascii.Error) as exc:
                    raise _Invalid("Invalid embedded buffer encoding") from exc
                if len(data) != length:
                    raise _Invalid("Embedded buffer byteLength mismatch")
            else:
                data = None  # Deliberately do not interpret paths or fetch URLs.
            self.buffers.append((length, data))
        for view in doc.get("bufferViews", []):
            length, _ = _reference(self.buffers, view.get("buffer"), "bufferView.buffer")
            offset = _integer(view.get("byteOffset", 0), "bufferView.byteOffset")
            size = _integer(view.get("byteLength"), "bufferView.byteLength", 1)
            if offset + size > length:
                raise _Invalid("bufferView extends beyond declared buffer")
            if "byteStride" in view:
                stride = _integer(view["byteStride"], "bufferView.byteStride", 4)
                if stride > 252 or stride % 4:
                    raise _Invalid("Invalid bufferView.byteStride")

    def tick(self, elements=0):
        self.remaining -= elements
        if self.remaining < 0 or time.monotonic() > self.deadline:
            raise _Unavailable("accessor_element_or_time_budget")

    def ref(self, kind, index):
        return _reference(self.doc.get(kind, []), index, kind)

    def _region(self, view_index, offset, count, element_size, component_size, stride=None):
        view = self.ref("bufferViews", view_index)
        offset = _integer(offset, "accessor.byteOffset")
        stride = view.get("byteStride", element_size) if stride is None else stride
        if stride < element_size or stride % component_size or offset % component_size:
            raise _Invalid("Accessor stride/alignment is invalid")
        end = offset + (count - 1) * stride + element_size if count else offset
        if end > view["byteLength"]:
            raise _Invalid("Accessor extends beyond bufferView")
        _, data = self.buffers[view["buffer"]]
        absolute = view.get("byteOffset", 0) + offset
        if absolute % component_size:
            raise _Invalid("Accessor absolute byte alignment is invalid")
        return data, absolute, stride

    def accessor(self, index, decode=True):
        spec = self.ref("accessors", index)
        if decode and index in self.cache:
            return self.cache[index]
        count = _integer(spec.get("count"), "accessor.count", 1)
        component, kind = spec.get("componentType"), spec.get("type")
        if component not in _COMPONENTS or kind not in _WIDTH:
            raise _Invalid("Unsupported accessor componentType/type")
        fmt, size = _COMPONENTS[component]
        width = _WIDTH[kind]
        dimension = int(math.sqrt(width)) if kind.startswith("MAT") else 1
        column_size = ((dimension * size + 3) // 4) * 4 if kind.startswith("MAT") else width * size
        element_size = column_size * dimension if kind.startswith("MAT") else column_size
        offsets = [column * column_size + row * size for column in range(dimension) for row in range(dimension)] if kind.startswith("MAT") else [i * size for i in range(width)]
        if spec.get("normalized", False) and component not in {5120, 5121, 5122, 5123}:
            raise _Invalid("Invalid normalized accessor componentType")
        region = None
        if "bufferView" in spec:
            region = self._region(spec["bufferView"], spec.get("byteOffset", 0), count, element_size, size)
        elif spec.get("byteOffset", 0) != 0:
            raise _Invalid("Accessor without bufferView cannot have byteOffset")
        sparse = spec.get("sparse")
        sparse_regions = None
        if sparse is not None:
            n = _integer(sparse.get("count"), "sparse.count", 1)
            if n > count:
                raise _Invalid("sparse.count exceeds accessor count")
            ids, values = sparse["indices"], sparse["values"]
            for item in (ids, values):
                view = self.ref("bufferViews", item.get("bufferView"))
                if "target" in view or "byteStride" in view:
                    raise _Invalid("Sparse bufferView cannot define target or byteStride")
            if ids.get("componentType") not in {5121, 5123, 5125}:
                raise _Invalid("Invalid sparse index componentType")
            id_fmt, id_size = _COMPONENTS[ids["componentType"]]
            sparse_regions = (n, id_fmt, self._region(ids.get("bufferView"), ids.get("byteOffset", 0), n, id_size, id_size, id_size),
                              self._region(values.get("bufferView"), values.get("byteOffset", 0), n, element_size, size, element_size))
        if not decode:
            return spec
        self.tick(count * width)
        if region is not None and region[0] is None or sparse_regions and (sparse_regions[2][0] is None or sparse_regions[3][0] is None):
            raise _Unavailable("external_buffer_not_read")

        def unpack(data, offset):
            row = tuple(struct.unpack_from("<" + fmt, data, offset + delta)[0] for delta in offsets)
            if any(not math.isfinite(value) for value in row):
                raise _Invalid("Accessor contains nonfinite values")
            return row

        rows = [unpack(region[0], region[1] + i * region[2]) for i in range(count)] if region else [(0,) * width] * count
        if sparse_regions:
            n, id_fmt, ids, values = sparse_regions
            previous = -1
            for i in range(n):
                vertex = struct.unpack_from("<" + id_fmt, ids[0], ids[1] + i * ids[2])[0]
                if not previous < vertex < count:
                    raise _Invalid("Sparse indices must be increasing and in range")
                previous = vertex
                rows[vertex] = unpack(values[0], values[1] + i * values[2])
        if spec.get("normalized"):
            divisor = {5120: 127, 5121: 255, 5122: 32767, 5123: 65535}[component]
            rows = [tuple(max(-1, value / divisor) for value in row) for row in rows]
        self.cache[index] = rows
        self.tick()
        return rows

    def typed(self, index, kind, components, count=None):
        spec = self.accessor(index, decode=False)
        if spec["type"] != kind or spec["componentType"] not in components or count is not None and spec["count"] != count:
            raise _Invalid("Accessor type/component/count does not match its semantic")
        return self.accessor(index)

    def references(self):
        for i in range(len(self.doc.get("accessors", []))):
            self.accessor(i, decode=False)
            self.tick()
        for node in self.doc.get("nodes", []):
            for key, kind in (("mesh", "meshes"), ("skin", "skins"), ("camera", "cameras")):
                if key in node:
                    self.ref(kind, node[key])
            for child in node.get("children", []):
                self.ref("nodes", child)
        for scene in self.doc.get("scenes", []):
            for node in scene.get("nodes", []):
                self.ref("nodes", node)
        if "scene" in self.doc:
            self.ref("scenes", self.doc["scene"])
        for skin in self.doc.get("skins", []):
            joints = skin.get("joints")
            if not isinstance(joints, list) or not joints or len(set(joints)) != len(joints):
                raise _Invalid("Skin joints must be nonempty and unique")
            for joint in joints:
                self.ref("nodes", joint)
            if "skeleton" in skin:
                self.ref("nodes", skin["skeleton"])
            if "inverseBindMatrices" in skin:
                spec = self.accessor(skin["inverseBindMatrices"], decode=False)
                if spec["type"] != "MAT4" or spec["componentType"] != 5126 or spec["count"] < len(joints):
                    raise _Invalid("Invalid inverseBindMatrices accessor")
        for mesh in self.doc.get("meshes", []):
            if not isinstance(mesh.get("primitives"), list) or not mesh["primitives"]:
                raise _Invalid("Mesh has no primitives")
            for primitive in mesh["primitives"]:
                for index in primitive.get("attributes", {}).values():
                    self.ref("accessors", index)
                for target in primitive.get("targets", []):
                    for index in target.values():
                        self.ref("accessors", index)
                if "indices" in primitive:
                    self.ref("accessors", primitive["indices"])
                if "material" in primitive:
                    self.ref("materials", primitive["material"])
        for animation in self.doc.get("animations", []):
            samplers = animation.get("samplers", [])
            for sampler in samplers:
                self.ref("accessors", sampler.get("input"))
                self.ref("accessors", sampler.get("output"))
            for channel in animation.get("channels", []):
                _reference(samplers, channel.get("sampler"), "animation.sampler")
                if "node" in channel.get("target", {}):
                    self.ref("nodes", channel["target"]["node"])


def _mesh_evidence(reader, mesh_index, checks, channels):
    mesh = reader.ref("meshes", mesh_index)
    names = mesh.get("extras", {}).get("targetNames")
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        names = []
    missing = [name for name in ARKIT52_CHANNELS if names.count(name) != 1]
    checks.append({"id": "arkit52_names", "verdict": "fail" if missing else "pass", "missing_or_ambiguous": missing})
    nodes = [node for node in reader.doc.get("nodes", []) if node.get("mesh") == mesh_index]
    skins = [reader.ref("skins", node["skin"]) for node in nodes if "skin" in node]
    if not nodes or len(skins) != len(nodes):
        raise _Invalid("Selected mesh must be instantiated with a skin on every instance")
    for skin in skins:
        if "inverseBindMatrices" in skin:
            reader.typed(skin["inverseBindMatrices"], "MAT4", {5126})
    maxima = {name: 0.0 for name in ARKIT52_CHANNELS}
    for primitive in mesh["primitives"]:
        attributes = primitive.get("attributes", {})
        positions = reader.typed(attributes.get("POSITION"), "VEC3", {5126})
        count = len(positions)
        if "TEXCOORD_0" not in attributes:
            raise _Invalid("GLB character profile requires TEXCOORD_0 on every primitive")
        uv_spec = reader.accessor(attributes["TEXCOORD_0"], decode=False)
        if uv_spec["componentType"] in {5121, 5123} and not uv_spec.get("normalized"):
            raise _Invalid("Integer TEXCOORD_0 must use normalized components")
        # Decode through the same bounded reader; metadata alone cannot prove
        # that exported UV bytes are present, finite and readable.
        reader.typed(attributes["TEXCOORD_0"], "VEC2", {5121, 5123, 5126}, count)
        if "material" not in primitive:
            raise _Invalid("GLB character profile requires material on every primitive")
        reader.ref("materials", primitive["material"])
        for index in attributes.values():
            if reader.accessor(index, decode=False)["count"] != count:
                raise _Invalid("Primitive vertex attribute counts differ")
        if "indices" in primitive:
            indices = reader.typed(primitive["indices"], "SCALAR", {5121, 5123, 5125})
            if any(value[0] >= count for value in indices):
                raise _Invalid("Primitive vertex index outside POSITION accessor")
        targets = primitive.get("targets", [])
        if len(targets) != len(names):
            raise _Invalid("Primitive target count does not match mesh targetNames")
        for i, target in enumerate(targets):
            if "POSITION" not in target:
                if names[i] in maxima:
                    raise _Invalid(f"Morph target {names[i]} has no POSITION deltas")
                continue
            deltas = reader.typed(target["POSITION"], "VEC3", {5126}, count)
            if names[i] in maxima:
                maxima[names[i]] = max(maxima[names[i]], max(math.sqrt(sum(value * value for value in row)) for row in deltas))
        pairs = []
        for semantic in attributes:
            if semantic.startswith("JOINTS_") or semantic.startswith("WEIGHTS_"):
                suffix = semantic.split("_", 1)[1]
                if not suffix.isdigit():
                    raise _Invalid("Invalid skin attribute suffix")
                if suffix not in pairs:
                    pairs.append(suffix)
        if "0" not in pairs:
            raise _Invalid("Primitive has no JOINTS_0/WEIGHTS_0")
        totals = [0.0] * count
        influenced = [set() for _ in range(count)]
        for suffix in pairs:
            joint_id, weight_id = attributes.get("JOINTS_" + suffix), attributes.get("WEIGHTS_" + suffix)
            joint_spec = reader.accessor(joint_id, decode=False)
            weight_spec = reader.accessor(weight_id, decode=False)
            if joint_spec.get("normalized") or weight_spec["componentType"] != 5126 and not weight_spec.get("normalized"):
                raise _Invalid("Skin attributes use invalid normalization")
            joints = reader.typed(joint_id, "VEC4", {5121, 5123}, count)
            weights = reader.typed(weight_id, "VEC4", {5121, 5123, 5126}, count)
            for i, (palette, values) in enumerate(zip(joints, weights)):
                if any(value < 0 or value > 1 for value in values):
                    raise _Invalid("Skin weights outside [0,1]")
                if any(joint >= len(skin["joints"]) for skin in skins for joint in palette):
                    raise _Invalid("JOINTS attribute index outside skin joint palette")
                for joint, weight in zip(palette, values):
                    if weight > 0:
                        if joint in influenced[i]:
                            raise _Invalid("Duplicate positive weights for one joint on a vertex")
                        influenced[i].add(joint)
                totals[i] += sum(values)
        if any(abs(total - 1) > 0.02 for total in totals):
            raise _Invalid("Skin weights are zero or do not sum to one")
        reader.tick()
    for name in ARKIT52_CHANNELS:
        channels.append({"name": name, "verdict": "pass" if name not in missing and maxima[name] > EPSILON else "fail",
                         "max_position_delta": maxima[name]})
    checks.extend([{"id": "morph_position_deltas", "verdict": _verdict(row["verdict"] for row in channels), "epsilon": EPSILON},
                   {"id": "skin_links", "verdict": "pass", "instances": len(nodes), "scope": "Palette references and normalized nonzero weights; no deformation-quality claim"},
                   {"id": "uv_material_retention", "verdict": "pass", "primitive_count": len(mesh["primitives"]),
                    "scope": "Finite readable VEC2 TEXCOORD_0 per POSITION vertex and a resolved material per primitive; no UV layout, texture or shading-quality claim"}])


def inspect_glb_character_data(path, mesh_index=None, max_file_bytes=64 * 1024 * 1024,
                               max_accessor_elements=2_000_000, max_seconds=8.0):
    """Inspect one mesh's ARKit52 morph/skin bytes, without importing the asset.

    mesh_index may be omitted only for an artifact containing exactly one mesh.
    Limits cap the source file, total decoded scalar components and elapsed work.
    A proven defect wins over skipped evidence; unsupported/external data and
    budgets are unverified. Successful export evidence never certifies delivery.
    """
    checks, channels = [], []
    data = {"schema_version": 1, "path": str(path), "mesh_index": mesh_index,
            "vocabulary": "arkit52_v1", "checks": checks, "channels": channels,
            "limits": {"max_file_bytes": max_file_bytes, "max_accessor_elements": max_accessor_elements, "max_seconds": max_seconds},
            "scope": "Artifact geometry/skin evidence only; no source roundtrip comparison, visual expression review, engine execution or full glTF conformance validation."}
    try:
        if type(max_file_bytes) is not int or not 1 <= max_file_bytes <= MAX_FILE_BYTES:
            raise _Invalid("max_file_bytes outside supported bounds")
        if type(max_accessor_elements) is not int or not 1 <= max_accessor_elements <= MAX_ACCESSOR_ELEMENTS:
            raise _Invalid("max_accessor_elements outside supported bounds")
        if type(max_seconds) not in {int, float} or not math.isfinite(max_seconds) or not 0.01 <= max_seconds <= 15:
            raise _Invalid("max_seconds outside supported bounds")
        deadline = time.monotonic() + max_seconds
        doc, binary = _load(path, max_file_bytes)
        reader = _Reader(doc, binary, max_accessor_elements, deadline)
        reader.references()
        checks.append({"id": "container_and_references", "verdict": "pass", "scope": "GLB/glTF and geometry/skin/scene/animation references; not a full schema validator"})
        compressed = any(set(view.get("extensions", {})) & {"EXT_meshopt_compression", "KHR_meshopt_compression"}
                         for view in doc.get("bufferViews", [])) or any(
            "KHR_draco_mesh_compression" in primitive.get("extensions", {})
            for mesh in doc.get("meshes", []) for primitive in mesh.get("primitives", []))
        if doc.get("extensionsRequired") or compressed:
            raise _Unavailable("required_extensions_not_implemented")
        if mesh_index is None:
            if len(doc.get("meshes", [])) != 1:
                raise _Unavailable("Choose mesh_index explicitly for zero/multiple meshes")
            mesh_index = 0
            data["mesh_index"] = 0
        _mesh_evidence(reader, mesh_index, checks, channels)
    except _Unavailable as exc:
        checks.append({"id": "artifact_evidence", "verdict": "unverified", "reason": str(exc)})
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError, struct.error) as exc:
        checks.append({"id": "artifact_evidence", "verdict": "fail", "reason": str(exc)[:500]})
    data["export_verdict"] = _verdict(row["verdict"] for row in checks)
    for identifier in ("source_roundtrip", "expression_quality", "target_runtime"):
        checks.append({"id": identifier, "verdict": "unverified", "reason": "Not measured by binary artifact inspection"})
    data["verdict"] = _verdict(row["verdict"] for row in checks)
    return data


def inspect_glb_character(path, mesh_index=None, max_file_bytes=64 * 1024 * 1024,
                          max_accessor_elements=2_000_000, max_seconds=8.0):
    from .contract import _request, _result
    from .vision_contract import envelope

    data = inspect_glb_character_data(path, mesh_index, max_file_bytes, max_accessor_elements, max_seconds)
    return _result(envelope(_request(), "partial" if data["verdict"] == "unverified" else "complete", data, []))


TOOLS = {
    "inspect_glb_character": {
        "fn": inspect_glb_character,
        "description": "Read a local exported GLB/glTF artifact without scene import. Verify selected mesh ARKit52 targetNames, nonzero morph POSITION bytes, skin joint/weight links, readable TEXCOORD_0 and material references. External buffers, unsupported extensions and limits are unverified; no runtime/visual/roundtrip certification.",
        "inputSchema": {"type": "object", "properties": {
            "path": {"type": "string", "minLength": 1},
            "mesh_index": {"type": ["integer", "null"], "minimum": 0},
            "max_file_bytes": {"type": "integer", "minimum": 1, "maximum": MAX_FILE_BYTES, "default": 67108864},
            "max_accessor_elements": {"type": "integer", "minimum": 1, "maximum": MAX_ACCESSOR_ELEMENTS, "default": 2000000},
            "max_seconds": {"type": "number", "minimum": 0.01, "maximum": 15, "default": 8.0},
        }, "required": ["path"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
}
