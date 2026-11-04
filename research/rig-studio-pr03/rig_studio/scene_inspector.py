"""Bounded, read-only Blender scene inventory for agents.

Intentionally independent of Rig Studio character registration. The inspector
never invokes operators, changes context, evaluates modifiers or writes IDs.
Object names are transient lookup keys, *not* stable cross-session identities.
"""

import hashlib
import json
import math

from . import core

_MAX_PAGE = 80
_DEFAULT_PAGE = 30
_MAX_NAME = 256


def _number(value):
    """Return a JSON-safe scalar; mark invalid geometry with None instead of NaN."""
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _vec(value, count):
    try:
        parts = tuple(value)
    except (TypeError, ValueError):
        return None
    if len(parts) != count:
        return None
    return [_number(item) for item in parts]


def _matrix(value):
    try:
        rows = [_vec(row, 4) for row in value]
    except (TypeError, ValueError):
        return None
    if len(rows) != 4 or any(row is None for row in rows):
        return None
    return rows


def _name(value):
    if value is None:
        return None
    return str(getattr(value, 'name', value))[:_MAX_NAME]


def _validate_fields(command, allowed, required):
    if not isinstance(command, dict) or set(command) - allowed or not required <= set(command):
        core.fail('schema', 'Invalid scene-inspection command fields')


def _pagination(command):
    offset, limit = command.get('offset', 0), command.get('limit', _DEFAULT_PAGE)
    if type(offset) is not int or offset < 0 or offset > 1_000_000:
        core.fail('schema', 'offset must be an integer in [0, 1000000]', 'offset')
    if type(limit) is not int or not 1 <= limit <= _MAX_PAGE:
        core.fail('schema', 'limit must be an integer in [1, 80]', 'limit')
    return offset, limit


def _page(items, offset, limit, projection):
    count = len(items)
    return {'total': count, 'offset': offset, 'limit': limit,
            'has_more': offset + limit < count,
            'items': [projection(items[index]) for index in range(offset, min(count, offset + limit))]}


def _bounds(obj):
    """Static world-space mesh bounds; do not evaluate modifiers or deformers."""
    if getattr(obj, 'type', None) != 'MESH':
        return None
    matrix = _matrix(getattr(obj, 'matrix_world', None))
    if matrix is None or any(value is None for row in matrix for value in row):
        return None
    points = []
    for vertex in getattr(obj, 'bound_box', ()):
        xyz = _vec(vertex, 3)
        if xyz is None or any(x is None for x in xyz):
            return None
        transformed = [sum(matrix[row][col] * xyz[col] for col in range(3)) + matrix[row][3]
                       for row in range(3)]
        if not all(math.isfinite(x) for x in transformed):
            return None
        points.append(transformed)
    if not points:
        return None
    low = [min(p[i] for p in points) for i in range(3)]
    high = [max(p[i] for p in points) for i in range(3)]
    return {'min': low, 'max': high, 'center': [(a + b) / 2 for a, b in zip(low, high)],
            'dimensions': [b - a for a, b in zip(low, high)],
            'basis': 'original object bounding box, including world transform; modifiers and pose not evaluated'}


def _overview(obj):
    data = getattr(obj, 'data', None)
    return {'name': _name(obj), 'type': str(getattr(obj, 'type', 'UNKNOWN')),
            'data': _name(data), 'parent': _name(getattr(obj, 'parent', None)),
            'hide_viewport': bool(getattr(obj, 'hide_viewport', False)),
            'hide_render': bool(getattr(obj, 'hide_render', False)),
            'linked': getattr(obj, 'library', None) is not None,
            'modifiers': len(getattr(obj, 'modifiers', ())),
            'mesh_vertices': len(data.vertices) if getattr(obj, 'type', None) == 'MESH' else None,
            'armature_bones': len(data.bones) if getattr(obj, 'type', None) == 'ARMATURE' else None}


def _inventory_hash(objects, scene):
    """List/structure checksum for pagination, *not* a scene mutation token."""
    state = [(str(obj.name), str(obj.type), str(_name(getattr(obj, 'data', None))))
             for obj in objects]
    value = {'scene': _name(scene), 'objects': state}
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def inspect(context, command):
    """Paginate a scene inventory without requiring character registration."""
    _validate_fields(command, {'command', 'offset', 'limit', 'expected_inventory_hash'}, {'command'})
    if command['command'] != 'scene.inspect':
        core.fail('schema', 'Expected scene.inspect')
    offset, limit = _pagination(command)
    expected = command.get('expected_inventory_hash')
    if expected is not None and (not isinstance(expected, str) or len(expected) != 64):
        core.fail('schema', 'expected_inventory_hash must be a 64-character hash')
    if offset and expected is None:
        core.fail('stale_inventory', 'Pass expected_inventory_hash for subsequent pages')
    scene = getattr(context, 'scene', None)
    if scene is None:
        core.fail('context', 'No active Blender scene')
    objects = sorted(scene.objects, key=lambda obj: (str(obj.type), str(obj.name)))
    fingerprint = _inventory_hash(objects, scene)
    if expected is not None and fingerprint != expected:
        core.fail('stale_inventory', 'Scene object inventory changed; restart pagination')
    units = getattr(scene, 'unit_settings', None)
    result = {'scene': _name(scene), 'frame': int(scene.frame_current),
              'units': {'system': str(getattr(units, 'system', 'NONE')),
                        'scale_length': _number(getattr(units, 'scale_length', 1.0))},
              'camera': _name(getattr(scene, 'camera', None)),
              'inventory_hash': fingerprint,
              'hash_scope': 'scene and sorted object names/types/data names only; not a write guard',
              'objects': _page(objects, offset, limit, _overview)}
    core._bounded(result)
    return result


def _collection(data, attribute):
    value = getattr(data, attribute, ()) if data is not None else ()
    return value if value is not None else ()


def _shape_keys(data):
    shape = getattr(data, 'shape_keys', None) if data is not None else None
    return _collection(shape, 'key_blocks')


def object_inspect(context, command):
    """Inspect bounded object properties, retaining authoring data unchanged."""
    _validate_fields(command, {'command', 'object_name', 'offset', 'limit'}, {'command', 'object_name'})
    if command['command'] != 'scene.object.inspect':
        core.fail('schema', 'Expected scene.object.inspect')
    key = command['object_name']
    if not isinstance(key, str) or not key or len(key) > _MAX_NAME:
        core.fail('schema', 'object_name must be a non-empty name up to 256 characters', 'object_name')
    offset, limit = _pagination(command)
    scene = getattr(context, 'scene', None)
    if scene is None:
        core.fail('context', 'No active Blender scene')
    obj = scene.objects.get(key)
    if obj is None:
        core.fail('not_found', 'Object is absent from the current scene')
    data = getattr(obj, 'data', None)
    animation = getattr(obj, 'animation_data', None)
    result = {'scene': _name(scene), 'object': _overview(obj),
              'transform': {'matrix_world': _matrix(getattr(obj, 'matrix_world', None)),
                            'location': _vec(getattr(obj, 'location', ()), 3),
                            'scale': _vec(getattr(obj, 'scale', ()), 3)},
              'bounds_world_static': _bounds(obj),
              'animation': {'action': _name(getattr(animation, 'action', None)),
                            'nla_tracks': len(getattr(animation, 'nla_tracks', ())) if animation is not None else 0,
                            'drivers': len(getattr(animation, 'drivers', ())) if animation is not None else 0},
              'rig': {'parent_type': str(getattr(obj, 'parent_type', 'OBJECT')),
                      'parent_bone': str(getattr(obj, 'parent_bone', '')),
                      'vertex_groups': len(_collection(obj, 'vertex_groups'))},
              'mesh': ({'vertices': len(data.vertices), 'edges': len(data.edges),
                        'faces': len(data.polygons), 'loops': len(data.loops)}
                       if obj.type == 'MESH' else None),
              'details': {}}
    sections = {
        'modifiers': (_collection(obj, 'modifiers'), lambda x: {
            'name': _name(x), 'type': str(x.type),
            'viewport': bool(getattr(x, 'show_viewport', True)),
            'render': bool(getattr(x, 'show_render', True))}),
        'constraints': (_collection(obj, 'constraints'), lambda x: {'name': _name(x), 'type': str(x.type)}),
        'materials': (_collection(obj, 'material_slots'), lambda x: _name(getattr(x, 'material', None))),
        'uv_layers': (_collection(data, 'uv_layers') if obj.type == 'MESH' else (),
                      lambda x: {'name': _name(x), 'active': bool(getattr(x, 'active', False))}),
        'shape_keys': (_shape_keys(data), lambda x: {'name': _name(x),
                       'value': _number(getattr(x, 'value', 0)),
                       'mute': bool(getattr(x, 'mute', False))}),
        'vertex_groups': (_collection(obj, 'vertex_groups'), lambda x: _name(x)),
        'bones': (_collection(data, 'bones') if obj.type == 'ARMATURE' else (),
                  lambda x: {'name': _name(x), 'parent': _name(getattr(x, 'parent', None))}),
        'children': (_collection(obj, 'children'), lambda x: _name(x)),
    }
    result['details'] = {key: _page(items, offset, limit, projection)
                         for key, (items, projection) in sections.items()}
    core._bounded(result)
    return result
