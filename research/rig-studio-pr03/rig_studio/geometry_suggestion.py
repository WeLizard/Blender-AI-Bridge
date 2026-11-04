"""Conservative, host-independent geometry suggestions from selected triangles.

Coordinates are world coordinates of the base mesh. A suggestion proves only
the reported geometric construction; it never verifies anatomical joint fit.
All tolerances are relative to the selected surface's bounding-box extent.
"""
import math


MAX_VERTICES = 200_000
MAX_TRIANGLES = 200_000
MAX_SECTION_SEGMENTS = 2048  # Bounds the quadratic simple-polygon check.
_EPS = 1e-9


def _sub(a, b):
    return tuple(a[i] - b[i] for i in range(3))


def _add(a, b):
    return tuple(a[i] + b[i] for i in range(3))


def _mul(a, factor):
    return tuple(value * factor for value in a)


def _dot(a, b):
    return sum(a[i] * b[i] for i in range(3))


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _length(a):
    return math.hypot(*a)


def _xyz(value, name):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(name + " must contain three finite numbers")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value):
        raise ValueError(name + " must contain three finite numbers")
    try:
        result = tuple(float(v) for v in value)
    except (OverflowError, ValueError) as exc:
        raise ValueError(name + " exceeds numeric range") from exc
    if not all(math.isfinite(v) for v in result):
        raise ValueError(name + " must contain three finite numbers")
    return result


def _unsupported(reason, diagnostics):
    return {"status": "unsupported", "reason": reason, "diagnostics": diagnostics}


def suggest(vertices_world, triangles, method, query):
    """Suggest a geometric center, or explain why the geometry is unsupported.

    ``ray_midpoint`` takes ``start_world`` and ``end_world``. Both crossings
    must lie strictly inside that bounded segment, on one closed, consistently
    oriented selected component; all selected components must be closed.
    ``section_centroid`` takes ``origin_world`` and ``normal_world`` and requires
    one simple closed intersection polygon with its area centroid inside it.
    Section connectivity uses source vertex/edge identities, never a proximity
    weld. Malformed or oversized requests raise ValueError. Geometric absence,
    degeneracy and ambiguity return ``unsupported`` without mutating inputs.
    """
    fields = {"ray_midpoint": ("start_world", "end_world"),
              "section_centroid": ("origin_world", "normal_world")}
    if not isinstance(method, str) or method not in fields:
        raise ValueError("Unknown suggestion method")
    if not isinstance(query, dict) or set(query) != set(fields[method]):
        raise ValueError("Query fields do not match method")
    vectors = [_xyz(query[name], name) for name in fields[method]]
    if method == "ray_midpoint" and vectors[0] == vectors[1]:
        raise ValueError("Ray segment must have nonzero length")
    if method == "section_centroid" and _length(vectors[1]) == 0:
        raise ValueError("Plane normal must have nonzero length")
    if not isinstance(vertices_world, (list, tuple)) or len(vertices_world) > MAX_VERTICES:
        raise ValueError("Vertex list missing or oversized")
    if not isinstance(triangles, (list, tuple)) or len(triangles) > MAX_TRIANGLES:
        raise ValueError("Triangle list missing or oversized")
    vertices = [_xyz(value, "Vertex") for value in vertices_world]
    faces = []
    for triangle in triangles:
        if not isinstance(triangle, (list, tuple)) or len(triangle) != 3:
            raise ValueError("Each triangle must have three vertex indices")
        if any(isinstance(i, bool) or not isinstance(i, int) or
               i < 0 or i >= len(vertices) for i in triangle):
            raise ValueError("Triangle index outside vertex list")
        faces.append(tuple(triangle))
    diagnostics = {"method": method, "triangle_count": len(faces),
                   "anatomical_validity": "unverified", "surface_enclosure": "unverified"}
    if not faces:
        return _unsupported("empty_surface", diagnostics)

    # Normalize using referenced vertices so unselected vertices cannot alter
    # tolerance or cause a distant source vertex to erase a small section.
    referenced = sorted({index for face in faces for index in face})
    reference = vertices[referenced[0]]
    extent = max(max(vertices[i][axis] for i in referenced) -
                 min(vertices[i][axis] for i in referenced) for axis in range(3))
    if not math.isfinite(extent):
        raise ValueError("Surface extent exceeds numeric range")
    if extent == 0:
        return _unsupported("degenerate_surface", diagnostics)

    def local(point):
        result = tuple((point[i] - reference[i]) / extent for i in range(3))
        if not all(math.isfinite(value) for value in result):
            raise ValueError("Coordinates exceed numeric range relative to surface")
        return result

    points = {i: local(vertices[i]) for i in referenced}
    normals = []
    seen_faces = set()
    for face in faces:
        key = tuple(sorted(face))
        if key in seen_faces:
            return _unsupported("duplicate_triangles", diagnostics)
        seen_faces.add(key)
        a, b, c = (points[i] for i in face)
        normal = _cross(_sub(b, a), _sub(c, a))
        size = _length(normal)
        if size <= _EPS * _EPS:
            return _unsupported("degenerate_triangles", diagnostics)
        normals.append(_mul(normal, 1 / size))
    if method == "ray_midpoint":
        center, reason = _ray(points, faces, normals, local(vectors[0]), local(vectors[1]),
                              diagnostics)
    else:
        # Scale before computing the norm; finite normals may otherwise
        # overflow hypot or underflow the reciprocal at extreme magnitudes.
        magnitude = max(abs(value) for value in vectors[1])
        normal = tuple(value / magnitude for value in vectors[1])
        normal = _mul(normal, 1 / _length(normal))
        center, reason = _section(points, faces, local(vectors[0]), normal, diagnostics)
    if reason:
        return _unsupported(reason, diagnostics)
    world = [reference[i] + extent * center[i] for i in range(3)]
    if not all(math.isfinite(value) for value in world):
        raise ValueError("Suggested coordinates exceed numeric range")
    return {"status": "suggested", "world_position": world, "diagnostics": diagnostics}


def ring_guide(vertices_world, polygons):
    """Inspect a selected face patch as a possible annular guide.

    Requires one connected patch with exactly two simple boundary cycles.
    Returns their centroid axis and the geometric midpoint. This is a preview,
    not an anatomical joint estimate.
    """
    vertices = [_xyz(v, "Vertex") for v in vertices_world]
    if not polygons:
        return _unsupported("empty_patch", {})
    edge_faces, face_neighbors = {}, [[] for _ in polygons]
    seen_faces = set()
    for fi, polygon in enumerate(polygons):
        if len(polygon) < 3 or any(type(v) is not int or v < 0 or v >= len(vertices) for v in polygon):
            raise ValueError("Invalid polygon in ring guide")
        if len(set(polygon)) != len(polygon):
            return _unsupported("degenerate_face", {"face_index": fi})
        face_key = tuple(sorted(polygon))
        if face_key in seen_faces:
            return _unsupported("duplicate_faces", {"face_index": fi})
        seen_faces.add(face_key)
        area_vector = tuple(math.fsum(_cross(vertices[polygon[i]], vertices[polygon[(i + 1) % len(polygon)]])[a]
                                      for i in range(len(polygon))) for a in range(3))
        extent = max(max(v[a] for v in vertices) - min(v[a] for v in vertices) for a in range(3))
        if _length(area_vector) <= max(extent, 1.0) ** 2 * _EPS:
            return _unsupported("degenerate_face", {"face_index": fi})
        for a, b in zip(polygon, polygon[1:] + polygon[:1]):
            edge_faces.setdefault(tuple(sorted((a, b))), []).append(fi)
    for edge, faces in edge_faces.items():
        if len(faces) > 2:
            return _unsupported("nonmanifold_patch", {"edge": list(edge)})
        if len(faces) == 2:
            face_neighbors[faces[0]].append(faces[1]); face_neighbors[faces[1]].append(faces[0])
    seen, components = set(), 0
    for root in range(len(polygons)):
        if root in seen: continue
        components += 1
        stack = [root]
        while stack:
            i = stack.pop()
            if i in seen: continue
            seen.add(i); stack.extend(face_neighbors[i])
    if components != 1:
        return _unsupported("disconnected_patch", {"component_count": components})
    boundary = [edge for edge, faces in edge_faces.items() if len(faces) == 1]
    adjacency = {}
    for a, b in boundary:
        adjacency.setdefault(a, []).append(b); adjacency.setdefault(b, []).append(a)
    if not adjacency or any(len(ns) != 2 for ns in adjacency.values()):
        return _unsupported("open_or_branching_boundary", {"boundary_edges": len(boundary)})
    cycles, remaining = [], set(adjacency)
    while remaining:
        start = min(remaining); loop, previous, current = [], None, start
        while current not in loop:
            loop.append(current); remaining.discard(current)
            options = adjacency[current]
            nxt = options[0] if options[0] != previous else options[1]
            previous, current = current, nxt
        if current != start or len(loop) < 3:
            return _unsupported("invalid_boundary_cycle", {})
        cycles.append(loop)
    if len(cycles) != 2:
        return _unsupported("expected_two_boundary_cycles", {"boundary_cycle_count": len(cycles)})
    cycles.sort(key=lambda loop: tuple(sorted(loop)))
    centers = [tuple(math.fsum(vertices[i][a] for i in loop) / len(loop) for a in range(3)) for loop in cycles]
    centers.sort()
    axis = _sub(centers[1], centers[0]); size = _length(axis)
    extent = max(max(v[a] for v in vertices) - min(v[a] for v in vertices) for a in range(3))
    if size <= max(extent, 1.0) * 1e-9:
        return _unsupported("ambiguous_ring_axis", {})
    direction = _mul(axis, 1 / size)
    return {"status": "suggested", "label": "geometric_candidate_not_anatomical_center",
            "axis_origin": list(_mul(_add(centers[0], centers[1]), .5)),
            "axis_direction": list(direction), "boundary_centers": [list(c) for c in centers],
            "diagnostics": {"boundary_cycle_count": 2, "patch_connected": True,
                            "confidence": "geometric_only", "anatomical_validity": "unverified"}}


def _closed_components(faces):
    edges = {}
    parents = list(range(len(faces)))

    def root(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    for index, face in enumerate(faces):
        for a, b in zip(face, face[1:] + face[:1]):
            edges.setdefault((min(a, b), max(a, b)), []).append((index, a < b))
    for adjacent in edges.values():
        if len(adjacent) != 2:
            return None, "surface_not_closed_manifold"
        if adjacent[0][1] == adjacent[1][1]:
            return None, "inconsistent_surface_orientation"
        first, second = (root(item[0]) for item in adjacent)
        parents[max(first, second)] = min(first, second)
    return [root(i) for i in range(len(faces))], None


def _barycentric(point, a, b, c):
    ab, ac, ap = _sub(b, a), _sub(c, a), _sub(point, a)
    normal = _cross(ab, ac)
    denominator = _dot(normal, normal)
    v = _dot(_cross(ap, ac), normal) / denominator
    w = _dot(_cross(ab, ap), normal) / denominator
    return (1 - v - w, v, w)


def _coplanar_overlap(start, end, a, b, c):
    first, last = _barycentric(start, a, b, c), _barycentric(end, a, b, c)
    lower, upper = 0.0, 1.0
    for value, finish in zip(first, last):
        slope = finish - value
        if abs(slope) <= _EPS:
            if value < -_EPS:
                return False
        elif slope > 0:
            lower = max(lower, (-_EPS - value) / slope)
        else:
            upper = min(upper, (-_EPS - value) / slope)
    return lower <= upper


def _winding_inside(point, points, faces):
    angles = []
    for face in faces:
        a, b, c = (_sub(points[i], point) for i in face)
        la, lb, lc = _length(a), _length(b), _length(c)
        if min(la, lb, lc) <= _EPS:
            return False
        denominator = la * lb * lc + _dot(a, b) * lc + _dot(b, c) * la + _dot(c, a) * lb
        angles.append(2 * math.atan2(_dot(a, _cross(b, c)), denominator))
    return abs(abs(math.fsum(angles)) - 4 * math.pi) <= 1e-6


def _ray(points, faces, normals, start, end, diagnostics):
    components, reason = _closed_components(faces)
    if reason:
        return None, reason
    diagnostics["component_count"] = len(set(components))
    delta = _sub(end, start)
    distance = _length(delta)
    if not math.isfinite(distance) or distance <= _EPS:
        return None, "segment_too_short"
    tolerance = _EPS / distance
    hits = []
    for index, (face, normal) in enumerate(zip(faces, normals)):
        a, b, c = (points[i] for i in face)
        denominator = _dot(normal, delta)
        plane_distance = _dot(normal, _sub(a, start))
        if abs(denominator) <= _EPS * distance:
            if abs(plane_distance) <= _EPS and _coplanar_overlap(start, end, a, b, c):
                return None, "coplanar_intersection"
            continue
        parameter = plane_distance / denominator
        if parameter < -tolerance or parameter > 1 + tolerance:
            continue
        location = _add(start, _mul(delta, parameter))
        if min(_barycentric(location, a, b, c)) >= -_EPS:
            hits.append((parameter, denominator > 0, components[index]))
    hits.sort()
    groups = []
    for hit in hits:
        if groups and abs(hit[0] - groups[-1][0][0]) <= tolerance:
            groups[-1].append(hit)
        else:
            groups.append([hit])
    diagnostics["hit_count"] = len(groups)
    if len(groups) != 2:
        return None, "expected_two_transversal_hits"
    for group in groups:
        if len({(item[1], item[2]) for item in group}) != 1:
            return None, "ambiguous_or_tangent_intersection"
        if group[0][0] <= tolerance or group[0][0] >= 1 - tolerance:
            return None, "segment_endpoint_on_surface"
    first, second = groups[0][0], groups[1][0]
    if first[1] == second[1] or first[2] != second[2]:
        return None, "hits_do_not_enclose_one_component"
    center = _add(start, _mul(delta, (first[0] + second[0]) / 2))
    component_faces = [face for i, face in enumerate(faces) if components[i] == first[2]]
    if not _winding_inside(center, points, component_faces):
        return None, "enclosure_unverified"
    diagnostics["surface_enclosure"] = "verified"
    return center, None


def _section(points, faces, origin, normal, diagnostics):
    nodes, neighbors, segments = {}, {}, set()
    for face in faces:
        signed = [_dot(_sub(points[i], origin), normal) for i in face]
        signs = [0 if abs(value) <= _EPS else (1 if value > 0 else -1) for value in signed]
        if signs.count(0) >= 2:
            return None, "coplanar_section_edge_or_face"
        if min(signs) >= 0 or max(signs) <= 0:
            if 0 in signs:
                return None, "tangential_section_contact"
            continue
        crossings = {}
        for offset in range(3):
            other = (offset + 1) % 3
            a, b = face[offset], face[other]
            if signs[offset] == 0:
                crossings[("vertex", a, a)] = points[a]
            elif signs[offset] != signs[other] and signs[other] != 0:
                # Sort endpoints before interpolation for deterministic roundoff.
                lo, hi = sorted((a, b))
                dlo = _dot(_sub(points[lo], origin), normal)
                dhi = _dot(_sub(points[hi], origin), normal)
                displacement = _mul(_sub(points[hi], points[lo]), dlo / (dlo - dhi))
                crossings[("edge", lo, hi)] = _add(points[lo], displacement)
        if len(crossings) != 2:
            return None, "ambiguous_section_triangle"
        a, b = sorted(crossings)
        if (a, b) in segments:
            return None, "duplicate_section_segment"
        segments.add((a, b))
        if len(segments) > MAX_SECTION_SEGMENTS:
            raise ValueError("Section exceeds bounded simple-polygon check")
        nodes.update(crossings)
        neighbors.setdefault(a, []).append(b)
        neighbors.setdefault(b, []).append(a)
    diagnostics["section_segment_count"] = len(segments)
    diagnostics["section_closed"] = False
    if not segments:
        return None, "no_section"
    if any(len(adjacent) != 2 for adjacent in neighbors.values()):
        return None, "open_or_branching_section"
    start = min(nodes)
    order, previous, current = [], None, start
    while current not in order:
        order.append(current)
        options = sorted(neighbors[current])
        following = options[0] if options[0] != previous else options[1]
        previous, current = current, following
    if current != start or len(order) != len(nodes):
        return None, "multiple_section_loops"
    if len(order) < 3:
        return None, "degenerate_section"
    # Work in an orthonormal plane basis relative to one polygon point.
    axis = min(range(3), key=lambda i: abs(normal[i]))
    seed = tuple(1.0 if i == axis else 0.0 for i in range(3))
    u = _cross(normal, seed)
    u = _mul(u, 1 / _length(u))
    v = _cross(normal, u)
    base = nodes[order[0]]
    polygon = [(_dot(_sub(nodes[key], base), u), _dot(_sub(nodes[key], base), v))
               for key in order]
    count = len(polygon)
    for i, a in enumerate(polygon):
        b = polygon[(i + 1) % count]
        if math.hypot(b[0] - a[0], b[1] - a[1]) <= _EPS:
            return None, "degenerate_section_edge"
        for j in range(i + 2, count):
            if i == 0 and j == count - 1:
                continue
            if _segments_intersect(a, b, polygon[j], polygon[(j + 1) % count]):
                return None, "crossing_or_touching_section"
    products = [a[0] * b[1] - b[0] * a[1]
                for a, b in zip(polygon, polygon[1:] + polygon[:1])]
    twice_area = math.fsum(products)
    if abs(twice_area) <= _EPS * _EPS:
        return None, "degenerate_section_area"
    cx = math.fsum((polygon[i][0] + polygon[(i + 1) % count][0]) * products[i]
                   for i in range(count)) / (3 * twice_area)
    cy = math.fsum((polygon[i][1] + polygon[(i + 1) % count][1]) * products[i]
                   for i in range(count)) / (3 * twice_area)
    diagnostics["section_closed"] = True
    if not _strictly_inside_polygon((cx, cy), polygon):
        return None, "centroid_outside_section"
    return _add(base, _add(_mul(u, cx), _mul(v, cy))), None


def _strictly_inside_polygon(point, polygon):
    inside = False
    x, y = point
    for a, b in zip(polygon, polygon[1:] + polygon[:1]):
        edge_length = math.hypot(b[0] - a[0], b[1] - a[1])
        cross = (b[0] - a[0]) * (y - a[1]) - (b[1] - a[1]) * (x - a[0])
        if (abs(cross) <= _EPS * edge_length and
                min(a[0], b[0]) - _EPS <= x <= max(a[0], b[0]) + _EPS and
                min(a[1], b[1]) - _EPS <= y <= max(a[1], b[1]) + _EPS):
            return False
        if (a[1] > y) != (b[1] > y):
            intersection = a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
            if intersection > x:
                inside = not inside
    return inside


def _segments_intersect(a, b, c, d):
    def orientation(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    # Include touching/overlap: a simple polygon cannot have either at
    # nonadjacent edges. The bounding check avoids distant collinear edges.
    if any(max(a[k], b[k]) < min(c[k], d[k]) - _EPS or
           max(c[k], d[k]) < min(a[k], b[k]) - _EPS for k in (0, 1)):
        return False
    first, second = orientation(a, b, c), orientation(a, b, d)
    third, fourth = orientation(c, d, a), orientation(c, d, b)
    return ((first >= -_EPS and second <= _EPS or first <= _EPS and second >= -_EPS) and
            (third >= -_EPS and fourth <= _EPS or third <= _EPS and fourth >= -_EPS))
