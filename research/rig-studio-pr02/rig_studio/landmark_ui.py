"""Guided anatomical pins, with one persistent overlay and ephemeral modal drafts.

Coordinates are never written before Enter. The overlay owns one draw handle;
placement owns only its watchdog timer and draft. All writes use the adapter.
"""
import math

import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty, FloatVectorProperty, StringProperty

from . import adapter, landmarks, live_view
from .window import runtime_id

_ACTIVE = None
_SELECTION = {}
_DISPLAYS = {}
_OVERLAY_HANDLE = None
_OVERLAY_ERROR = None
_CLICK_KEYMAP = None
_CLICK_KEYMAP_ITEM = None
_GEOMETRY_DRAFT = None
_RADIUS = 9.0
_ROLE_PAIRS = (
    ("shoulder.L", "Левое плечо", "shoulder.R", "Правое плечо"),
    ("elbow.L", "Левый локоть", "elbow.R", "Правый локоть"),
    ("wrist.L", "Левое запястье", "wrist.R", "Правое запястье"),
    ("hip.L", "Левый тазобедренный", "hip.R", "Правый тазобедренный"),
    ("knee.L", "Левое колено", "knee.R", "Правое колено"),
    ("ankle.L", "Левая лодыжка", "ankle.R", "Правая лодыжка"),
)
_ROLE_CENTRAL = (("pelvis", "Таз"), ("neck", "Основание шеи"), ("head", "Голова"))
_ROLE_LABELS = {role: label for row in _ROLE_PAIRS for role, label in (row[:2], row[2:])}
_ROLE_LABELS.update(_ROLE_CENTRAL)
_GEOMETRY_REASONS = {
    "empty_surface": "участок пуст",
    "no_section": "плоскость не пересекает выделенные грани",
    "open_or_branching_section": "контур сечения разомкнут или ветвится",
    "multiple_section_loops": "получилось несколько контуров",
    "crossing_or_touching_section": "контур сам себя пересекает или касается",
    "centroid_outside_section": "центр площади лежит вне сечения",
    "surface_not_closed_manifold": "для толщины нужен замкнутый объём",
    "expected_two_transversal_hits": "луч должен пересечь объём ровно дважды",
    "hits_do_not_enclose_one_component": "пересечения не ограничивают один объём",
    "enabled_modifiers": "включены модификаторы вида",
    "active_shape_keys": "активны shape keys",
    "show_only_shape_key": "включён показ только активной shape key",
    "absolute_shape_keys": "абсолютные shape keys пока не поддерживаются",
}


def _geometry_reason(reason):
    return _GEOMETRY_REASONS.get(reason, "неоднозначная геометрия (" + reason + ")")


def _pointer(value):
    return value.as_pointer() if value is not None else 0


def _matrix(value):
    return tuple(number for row in value for number in row)


def selected(context, character_id):
    return _SELECTION.get((_pointer(context.scene), character_id), "")


def _tag_views(context, scene=None):
    manager = getattr(context, "window_manager", None)
    for window in manager.windows if manager else ():
        if scene is None or _pointer(window.scene) == _pointer(scene):
            for area in window.screen.areas if window.screen else ():
                if area.type == "VIEW_3D":
                    area.tag_redraw()


def _select(context, character_id, landmark_id):
    key = (_pointer(context.scene), character_id)
    if key not in _SELECTION and len(_SELECTION) >= 128:
        _SELECTION.pop(next(iter(_SELECTION)))
    _SELECTION[key] = landmark_id
    _tag_views(context, context.scene)


def _message(response):
    from .ui import _error_message
    return _error_message(response)


def _read(context):
    response = adapter.execute({"command": "profile.read",
                                "character_id": context.scene.rig_studio_active_id or None}, context)
    if not response["ok"]:
        raise ValueError(_message(response))
    result = response["result"]
    if not result.get("profile"):
        raise ValueError("Выбери профиль персонажа")
    inspected = adapter.execute({"command": "landmark.inspect",
                                 "character_id": result["profile"]["id"]}, context)
    if not inspected["ok"]:
        raise ValueError(_message(inspected))
    if not inspected["result"]["compatible"]:
        raise ValueError("Суставы недоступны: " + (inspected["result"].get("reason") or "обнови модель"))
    return result, inspected["result"]["points"]


def _preview_sources(context, profile):
    """UI identity checks only; geometry is deliberately unverified until Enter."""
    from .model import UUID_TAG, WORKING_SOURCE_TAG, WORKING_OWNER_TAG
    registered = profile["settings"]["model"]
    rows = registered["source"]["objects"]
    required = {row["uuid"]: row["role"] for row in rows}
    if len(required) != len(rows) or not required or registered.get("version") not in (1, 2):
        raise ValueError("Некорректная регистрация модели")
    working = registered["version"] == 2
    scene_ids = {_pointer(obj) for obj in context.scene.objects}
    layer_ids = {_pointer(obj) for obj in context.view_layer.objects}
    objects = {}
    for obj in bpy.data.objects:
        identifier = obj.get(WORKING_SOURCE_TAG if working else UUID_TAG)
        if working:
            if obj.get(WORKING_OWNER_TAG) != profile["id"]:
                continue
            if identifier not in required:
                raise ValueError("Лишний объект рабочей модели")
        elif identifier not in required:
            continue
        if identifier in objects:
            raise ValueError("Два объекта имеют одинаковый UUID модели")
        if (obj.type != "MESH" or obj.mode != "OBJECT" or obj.data is None
                or _pointer(obj) not in scene_ids or _pointer(obj) not in layer_ids
                or any(not math.isfinite(value) for value in _matrix(obj.matrix_world))):
            raise ValueError("Рабочая модель недоступна для показа")
        objects[identifier] = obj
    if set(objects) != set(required):
        raise ValueError("Рабочие сетки отсутствуют")
    sources = [(objects[key], _pointer(objects[key].data), _matrix(objects[key].matrix_world), key)
               for key in required]
    ids = {_pointer(obj) for obj, _, _, _ in sources}
    ids.update(data for _, data, _, _ in sources)
    ids.update(_pointer(obj.data.shape_keys) for obj, _, _, _ in sources
               if getattr(obj.data, "shape_keys", None))
    return sources, ids, required


def _read_preview(context):
    """Read-only UI preview, never an authorization for a landmark mutation."""
    from mathutils import Vector
    response = adapter.execute({"command": "profile.read",
                                "character_id": context.scene.rig_studio_active_id or None}, context)
    if not response["ok"]:
        raise ValueError(_message(response))
    result = dict(response["result"], ui_preview=True)
    profile = result.get("profile")
    if not profile:
        raise ValueError("Выбери профиль персонажа")
    try:
        sources, _, _ = _preview_sources(context, profile)
        landmarks.check_space(profile)
        space = profile["settings"].get("landmark_space") or landmarks.initial_space(profile)
        anchor = next(obj for obj, _, _, key in sources if key == space["anchor_uuid"])
        points = []
        for key, row in landmarks.points(profile).items():
            position = row["position"]
            if len(position) != 3 or any(not math.isfinite(value) for value in position):
                raise ValueError("Некорректная позиция сустава")
            world = list(anchor.matrix_world @ Vector(position))
            if any(not math.isfinite(value) for value in world):
                raise ValueError("Некорректная мировая позиция сустава")
            points.append(dict(row, id=key, world_position=world, verified=False))
        return result, points
    except (KeyError, TypeError, StopIteration) as exc:
        raise ValueError("Некорректная модель для показа") from exc


def _base(result):
    profile = result["profile"]
    return {"character_id": profile["id"], "expected_revision": profile["revision"],
            "expected_scene_token": result["scene_token"]}


def _write(operator, context, command):
    response = adapter.execute(command, context)
    if not response["ok"]:
        operator.report({"ERROR"}, _message(response))
        return {"CANCELLED"}
    role = command.get("role")
    profile = response["result"].get("profile")
    if role and profile:
        point = next((point for point in landmarks.points(profile).values() if point.get("role") == role), None)
        if point:
            _select(context, command["character_id"], point["id"])
    _DISPLAYS.pop(_pointer(context.scene), None)
    _tag_views(context, context.scene)
    return {"FINISHED"}


def _inside(region, x, y):
    return region.x <= x < region.x + region.width and region.y <= y < region.y + region.height


def _pick(projected, x, y, radius=_RADIUS + 5):
    candidates = [(math.hypot(point[0] - x, point[1] - y), landmark_id)
                  for landmark_id, point in projected.items()]
    candidates = [item for item in candidates if item[0] <= radius]
    return min(candidates)[1] if candidates else None


def _capture_sources(context, profile):
    """Capture cheap identities after _read validated this synchronous action.

    This snapshot only supports display and modal invalidation. Every write
    still goes through the adapter's fresh model preflight.
    """
    from .model import UUID_TAG, _authoring_uuid_map_for_validated_model
    required = {item["uuid"]: item["role"] for item in profile["settings"]["model"]["source"]["objects"]}
    if profile["settings"]["model"].get("version") == 2:
        objects = _authoring_uuid_map_for_validated_model(
            profile, profile["settings"]["model"]) if required else {}
    else:
        # Legacy registrations have no isolated working copy; keep their original
        # scene scan behavior for backwards-compatible overlay display.
        objects = {}
        for obj in context.scene.objects:
            value = obj.get(UUID_TAG)
            if value in required:
                if value in objects:
                    raise ValueError("Два объекта имеют одинаковый UUID модели")
                objects[value] = obj
    sources = [(objects[key], _pointer(objects[key].data), _matrix(objects[key].matrix_world), key)
               for key in required]
    scene_ids = {_pointer(obj) for obj in context.scene.objects}
    sources = [row for row in sources if _pointer(row[0]) in scene_ids]
    if len(sources) != len(required):
        raise ValueError("Исходные сетки изменились")
    ids = {_pointer(obj) for obj, _, _, _ in sources}
    ids.update(data for _, data, _, _ in sources)
    ids.update(_pointer(obj.data.shape_keys) for obj, _, _, _ in sources if getattr(obj.data, "shape_keys", None))
    return sources, ids, required


def _sources_current(scene, sources, unit_scale, profile=None):
    from .model import UUID_TAG, WORKING_SOURCE_TAG, WORKING_OWNER_TAG
    if scene.unit_settings.scale_length != unit_scale:
        return False
    present = {_pointer(obj) for obj in scene.objects}
    for obj, data, matrix, identifier in sources:
        if (profile and profile.get("settings", {}).get("model", {}).get("version") == 2
                and obj.get(WORKING_OWNER_TAG) != profile["id"]):
            return False
        if (_pointer(obj) not in present or _pointer(obj.data) != data or obj.mode != "OBJECT"
                or _matrix(obj.matrix_world) != matrix or obj.get(
                    WORKING_SOURCE_TAG if profile and profile.get("settings", {}).get("model", {}).get("version") == 2
                    else UUID_TAG) != identifier):
            return False
    return True


class _Display:
    """World position preview; geometry verification is reserved for writes."""
    def __init__(self, context, result=None, points=(), reason=None):
        self.scene = context.scene
        self.character_id = context.scene.rig_studio_active_id
        self.serialized = getattr(self.scene, adapter.STORE_PROPERTY)
        self.unit_scale = self.scene.unit_settings.scale_length
        self.verified = not (result and result.get("ui_preview"))
        self.points = list(points)
        self.reason = reason
        self.profile = result["profile"] if result is not None else None
        self.sources, self.source_ids = [], set()
        if result is not None:
            self.sources, self.source_ids, _ = (_preview_sources if result.get("ui_preview") else _capture_sources)(context, result["profile"])

    def matches(self, context):
        return (self.character_id == context.scene.rig_studio_active_id
                and self.serialized == getattr(context.scene, adapter.STORE_PROPERTY))

    def current(self):
        if self.reason:
            return False
        try:
            if not _sources_current(self.scene, self.sources, self.unit_scale, self.profile):
                self.invalidate("Модель изменилась — обнови измерение")
                return False
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            self.invalidate("Исходная модель недоступна")
            return False
        return True

    def invalidate(self, reason):
        self.reason = reason
        self.points = []


def _cache_display(context, result, points):
    display = _Display(context, result, points)
    key = _pointer(context.scene)
    if key not in _DISPLAYS and len(_DISPLAYS) >= 64:
        _DISPLAYS.pop(next(iter(_DISPLAYS)))
    _DISPLAYS[key] = display
    return display


def _display_for(context):
    key = _pointer(context.scene)
    display = _DISPLAYS.get(key)
    if display is None or not display.matches(context):
        try:
            result, points = _read_preview(context)
            display = _cache_display(context, result, points)
        except (ValueError, ReferenceError, RuntimeError) as exc:
            display = _Display(context, reason=str(exc))
            if key not in _DISPLAYS and len(_DISPLAYS) >= 64:
                _DISPLAYS.pop(next(iter(_DISPLAYS)))
            _DISPLAYS[key] = display
    return display


def _project(points, region, view):
    from mathutils import Vector
    from bpy_extras.view3d_utils import location_3d_to_region_2d
    projected = {}
    for point in points:
        position = location_3d_to_region_2d(region, view, Vector(point["world_position"]))
        if position is not None and all(math.isfinite(value) for value in position):
            projected[point["id"]] = position
    return projected


def _nonparallel(directions):
    return any(abs(sum(a * b for a, b in zip(first, second))) < .98
               for index, first in enumerate(directions) for second in directions[index + 1:])


def _bounds_center(sources, roles):
    from mathutils import Vector
    corners = [obj.matrix_world @ Vector(corner) for obj, _, _, identifier in sources
               if roles[identifier] == "body" for corner in obj.bound_box]
    if not corners or any(not math.isfinite(value) for corner in corners for value in corner):
        raise ValueError("У модели нет конечных границ")
    return Vector(tuple((min(corner[axis] for corner in corners) + max(corner[axis] for corner in corners)) / 2
                        for axis in range(3)))


class _Session:
    """One guided draft. close() releases its timer, never the persistent overlay."""
    def __init__(self, context, result, points, role="", landmark_id=""):
        from mathutils import Vector
        self.closed = False
        self.timer = None
        self.manager = context.window_manager
        self.window, self.area, self.scene = context.window, context.area, context.scene
        self.workspace, self.screen = _pointer(self.window.workspace), _pointer(self.window.screen)
        self.space = _pointer(self.area.spaces.active)
        self.base = _base(result)
        self.profile = result["profile"]
        self.serialized = getattr(self.scene, adapter.STORE_PROPERTY)
        self.unit_scale = self.scene.unit_settings.scale_length
        self.points = points
        self.verified = not result.get("ui_preview", False)
        self.sources, self.source_ids, roles = (_preview_sources if result.get("ui_preview") else _capture_sources)(context, result["profile"])
        existing = next((point for point in points if (role and point.get("role") == role)
                         or (landmark_id and point["id"] == landmark_id)), None)
        if existing and existing["locked"]:
            raise ValueError("Сустав закреплён — сначала освободи его")
        self.role = role or (existing.get("role") if existing else "")
        self.landmark_id = existing["id"] if existing else ""
        self.name = _ROLE_LABELS.get(self.role, existing["name"] if existing else "Сустав")
        self.initial = Vector(existing["world_position"]) if existing else _bounds_center(self.sources, roles)
        if any(not math.isfinite(value) for value in self.initial):
            raise ValueError("Некорректная начальная позиция сустава")
        self.draft = self.initial.copy()
        self.clicked = False
        self.dragging = False
        self.navigating = False
        self.directions = []
        self.hover_region = None
        self.placement_regions = {}

    def valid(self, context):
        try:
            if self.closed or not any(_pointer(window) == _pointer(self.window) for window in context.window_manager.windows):
                return False
            if (_pointer(self.window.scene) != _pointer(self.scene)
                    or _pointer(self.window.workspace) != self.workspace or _pointer(self.window.screen) != self.screen
                    or not any(_pointer(area) == _pointer(self.area) for area in self.window.screen.areas)
                    or self.area.type != "VIEW_3D" or _pointer(self.area.spaces.active) != self.space
                    or self.scene.rig_studio_active_id != self.base["character_id"]
                    or getattr(self.scene, adapter.STORE_PROPERTY) != self.serialized
                    or not _sources_current(self.scene, self.sources, self.unit_scale,
                                            getattr(self, "profile", None))):
                return False
            for pointer, rectangle in self.placement_regions.items():
                region = next((region for region in self.area.regions if _pointer(region) == pointer), None)
                if region is None or self.rect(region) != rectangle:
                    return False
            return True
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            return False

    @staticmethod
    def rect(region):
        return region.x, region.y, region.width, region.height

    def target(self, context, region):
        return live_view._target(context, {"window_id": runtime_id(self.window), "area_id": runtime_id(self.area),
                                           "region_id": runtime_id(region)})[3]

    def place(self, region, view, x, y, click=False, drag=False):
        from mathutils import Vector
        from bpy_extras.view3d_utils import region_2d_to_location_3d
        if self.clicked and not click and not drag:
            return
        depth = self.draft if self.clicked else self.initial
        draft = region_2d_to_location_3d(region, view, (x, y), depth)
        if any(not math.isfinite(value) for value in draft):
            raise ValueError("Вид вернул некорректную позицию")
        self.draft = draft
        self.hover_region = _pointer(region)
        if click:
            self.clicked = True
            self.placement_regions[_pointer(region)] = self.rect(region)
            direction = tuple((view.view_rotation @ Vector((0, 0, 1))).normalized())
            if not any(abs(sum(a * b for a, b in zip(direction, old))) > .999 for old in self.directions):
                self.directions = (self.directions + [direction])[-8:]

    @property
    def depth_confirmed(self):
        return _nonparallel(self.directions)

    @property
    def status(self):
        return "Проверено в двух видах · глубина задана вручную" if self.depth_confirmed else "Глубина задана вручную"

    def command(self):
        if not self.clicked:
            return None
        if self.landmark_id:
            if all(abs(a - b) <= 1e-8 for a, b in zip(self.draft, self.initial)):
                return None
            return dict(self.base, command="landmark.move", landmark_id=self.landmark_id, position=list(self.draft))
        return dict(self.base, command="landmark.add", role=self.role, name=self.name, position=list(self.draft))

    def close(self):
        global _ACTIVE
        if self.closed:
            return
        self.closed = True
        self.draft = None
        try:
            if self.timer is not None:
                self.manager.event_timer_remove(self.timer)
        except (ValueError, ReferenceError, RuntimeError):
            pass
        finally:
            self.timer = None
        try:
            self.area.header_text_set(None)
            self.area.tag_redraw()
        except (ReferenceError, RuntimeError):
            pass
        if _ACTIVE is self:
            _ACTIVE = None


def _draw_marker(shader, point, color, label, draft=False):
    import blf
    from gpu_extras.batch import batch_for_shader
    radius = _RADIUS + (2 if draft else 0)
    ring = [(point[0] + radius * math.cos(index * math.tau / 32),
             point[1] + radius * math.sin(index * math.tau / 32)) for index in range(33)]
    shader.bind()
    shader.uniform_float("color", color)
    batch_for_shader(shader, "LINE_STRIP", {"pos": ring}).draw(shader)
    disk = [(point[0], point[1])] + [(point[0] + 3 * math.cos(index * math.tau / 16),
                                   point[1] + 3 * math.sin(index * math.tau / 16)) for index in range(16)]
    triangles = [(0, index + 1, (index + 1) % 16 + 1) for index in range(16)]
    batch_for_shader(shader, "TRIS", {"pos": disk}, indices=triangles).draw(shader)
    blf.position(0, point[0] + radius + 5, point[1] + 4, 0)
    blf.size(0, 12)
    blf.color(0, *color)
    blf.draw(0, label)


def _remove_overlay():
    global _OVERLAY_HANDLE
    if _OVERLAY_HANDLE is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_OVERLAY_HANDLE, "WINDOW")
        except (ValueError, ReferenceError, RuntimeError):
            pass
        finally:
            _OVERLAY_HANDLE = None


def _ensure_overlay():
    global _OVERLAY_HANDLE, _OVERLAY_ERROR
    if _OVERLAY_HANDLE is None:
        _OVERLAY_HANDLE = bpy.types.SpaceView3D.draw_handler_add(_draw, (), "WINDOW", "POST_PIXEL")
    _OVERLAY_ERROR = None


def _draw():
    global _OVERLAY_ERROR
    try:
        context = bpy.context
        if (context.area is None or context.area.type != "VIEW_3D" or context.region is None
                or context.region.type != "WINDOW" or context.region_data is None
                or not getattr(context.scene, "rig_studio_show_points", True)
                or not getattr(context.scene, "rig_studio_active_id", "")):
            return
        display = _display_for(context)
        if not display.current():
            return
        session = _ACTIVE
        if session is not None and not session.valid(context):
            session.close()
            session = None
        local_draft = (session is not None and _pointer(context.window) == _pointer(session.window)
                       and _pointer(context.area) == _pointer(session.area))
        points = [point for point in display.points if not (local_draft and point["id"] == session.landmark_id)]
        import gpu
        shader = gpu.shader.from_builtin("UNIFORM_COLOR")
        chosen = selected(context, display.character_id)
        projected = _project(points, context.region, context.region_data)
        for item in points:
            point = projected.get(item["id"])
            if point is None:
                continue
            color = ((1.0, .65, .1, 1.0) if item["id"] == chosen else
                     (.65, .65, .65, 1.0) if item["locked"] else (.15, .85, 1.0, 1.0))
            label = _ROLE_LABELS.get(item.get("role"), item["name"])
            if not display.verified:
                label += " · модель не проверена"
            if item["locked"]:
                label += " · закреплён"
            _draw_marker(shader, point, color, label)
        if local_draft and session.draft is not None:
            draft = {"id": "draft", "world_position": session.draft}
            point = _project([draft], context.region, context.region_data).get("draft")
            if point is not None:
                _draw_marker(shader, point, (1.0, .8, .15, 1.0), session.name + " · черновик, модель не проверена", draft=True)
            import blf
            for index, text in enumerate((session.name, "ЛКМ — поставить / уточнить", session.status,
                                          "Enter — сохранить; Esc — отменить")):
                blf.position(0, 14, context.region.height - 25 - index * 19, 0)
                blf.size(0, 13)
                blf.color(0, 1.0, .85, .35, 1.0)
                blf.draw(0, text)
        preview = _GEOMETRY_DRAFT
        if (preview is not None and preview["scene"] == _pointer(context.scene)
                and preview["character_id"] == display.character_id):
            projected_preview = _project([{"id": "geometry", "world_position": preview["world_position"]}],
                                         context.region, context.region_data).get("geometry")
            if projected_preview is not None:
                _draw_marker(shader, projected_preview, (1.0, .35, .8, 1.0),
                             preview["name"] + " · предложение", draft=True)
    except Exception as exc:
        if _ACTIVE is not None:
            _ACTIVE.close()
        _OVERLAY_ERROR = "Ошибка показа меток: " + str(exc)[:160]
        _remove_overlay()
        _tag_views(bpy.context)


class RIGSTUDIO_OT_landmark_place(bpy.types.Operator):
    bl_idname = "rig_studio.landmark_place"
    bl_label = "Поставить сустав"
    bl_description = "Задай положение вручную в двух видах; Enter — сохранить, Esc — отменить"
    bl_options = {"REGISTER", "UNDO"}
    role: StringProperty(options={"HIDDEN"})
    landmark_id: StringProperty(options={"HIDDEN"})

    def invoke(self, context, event):
        global _ACTIVE
        session = None
        try:
            if context.area is None or context.area.type != "VIEW_3D":
                raise ValueError("Открой 3D-вид")
            role = getattr(self, "role", "")
            landmark_id = getattr(self, "landmark_id", "")
            if role not in _ROLE_LABELS and not landmark_id:
                raise ValueError("Выбери сустав в списке")
            result, points = _read_preview(context)
            existing = next((point for point in points if (role and point.get("role") == role)
                             or (landmark_id and point["id"] == landmark_id)), None)
            if landmark_id and existing is None:
                raise ValueError("Сустав больше не существует")
            if _ACTIVE is not None:
                _ACTIVE.close()
            _cache_display(context, result, points)
            context.scene.rig_studio_show_points = True
            _ensure_overlay()
            _select(context, result["profile"]["id"], existing["id"] if existing else "role:" + role)
            if existing and existing["locked"]:
                self.report({"INFO"}, "Сустав закреплён — сначала освободи его")
                return {"CANCELLED"}
            session = _Session(context, result, points, role, landmark_id)
            self._session = session
            _ACTIVE = session
            session.timer = context.window_manager.event_timer_add(.25, window=context.window)
            context.area.header_text_set(session.name + " (модель не проверена): ЛКМ — поставить, Enter — сохранить, Esc — отменить")
            context.window_manager.modal_handler_add(self)
            _tag_views(context, context.scene)
            return {"RUNNING_MODAL"}
        except Exception as exc:
            if session is not None:
                session.close()
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

    def modal(self, context, event):
        session = self._session
        try:
            if (not session.valid(context) or _pointer(context.window) != _pointer(session.window)
                    or _pointer(context.scene) != _pointer(session.scene)):
                session.close()
                return {"CANCELLED"}
            if event.type in {"ESC", "RIGHTMOUSE", "WINDOW_DEACTIVATE"}:
                if event.type == "RIGHTMOUSE" and event.value != "PRESS":
                    return {"PASS_THROUGH"}
                session.close()
                return {"CANCELLED"}
            if event.type == "TIMER":
                return {"RUNNING_MODAL"}
            if event.type == "MIDDLEMOUSE":
                session.navigating = event.value != "RELEASE"
                return {"PASS_THROUGH"}
            if event.type in {"TRACKPADPAN", "TRACKPADZOOM", "NDOF_MOTION"}:
                return {"PASS_THROUGH"}
            if event.type in {"RET", "NUMPAD_ENTER"} and event.value == "PRESS":
                if not session.clicked:
                    self.report({"INFO"}, "Сначала поставь метку ЛКМ")
                    return {"RUNNING_MODAL"}
                command = session.command()
                refined = session.depth_confirmed
                session.close()
                if command is None:
                    self.report({"INFO"}, "Положение не изменилось — сохранение не требуется")
                    return {"CANCELLED"}
                result = _write(self, context, command)
                if result == {"FINISHED"}:
                    detail = ("Положение сохранено; глубина уточнена по двум видам"
                              if refined else "Положение сохранено по одному виду; глубина не проверена")
                    self.report({"INFO"}, detail)
                return result
            if event.type == "LEFTMOUSE":
                if event.value == "RELEASE":
                    if not session.dragging:
                        return {"PASS_THROUGH"}
                    session.dragging = False
                    return {"RUNNING_MODAL"}
                if event.value != "PRESS":
                    return {"PASS_THROUGH"}
                region = next((region for region in session.area.regions if region.type == "WINDOW"
                               and _inside(region, event.mouse_x, event.mouse_y)), None)
                if region is not None:
                    session.dragging = True
                    view = session.target(context, region)
                    session.place(region, view, event.mouse_x - region.x, event.mouse_y - region.y, click=True)
                    session.area.header_text_set(session.name + " · " + session.status + " · Enter — сохранить")
                    _tag_views(context, context.scene)
                    return {"RUNNING_MODAL"}
                return {"PASS_THROUGH"}
            if event.type == "MOUSEMOVE":
                if session.navigating or not session.clicked or not session.dragging:
                    return {"PASS_THROUGH"}
                region = next((region for region in session.area.regions if region.type == "WINDOW"
                               and _inside(region, event.mouse_x, event.mouse_y)), None)
                if region is None:
                    return {"PASS_THROUGH"}
                view = session.target(context, region)
                session.place(region, view, event.mouse_x - region.x, event.mouse_y - region.y, drag=True)
                _tag_views(context, context.scene)
                return {"RUNNING_MODAL"}
            return {"PASS_THROUGH"}
        except Exception as exc:
            session.close()
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

    def cancel(self, context):
        if hasattr(self, "_session"):
            self._session.close()


class RIGSTUDIO_OT_landmark_select(bpy.types.Operator):
    bl_idname = "rig_studio.landmark_select"
    bl_label = "Выбрать сустав"
    bl_description = "Показать выбранный сустав без изменения профиля"
    landmark_id: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        context.scene.rig_studio_show_points = True
        _ensure_overlay()
        _select(context, context.scene.rig_studio_active_id, self.landmark_id)
        return {"FINISHED"}


class RIGSTUDIO_OT_landmark_geometry(bpy.types.Operator):
    """Preview a source-mesh measurement and accept it through the normal landmark API."""
    bl_idname = "rig_studio.landmark_geometry"
    bl_label = "Предложить сустав по геометрии"
    bl_description = "Измерить выделенные грани тела у 3D-курсора и предложить точку"
    bl_options = {"REGISTER", "UNDO"}
    role: StringProperty(options={"HIDDEN"})

    def _clear(self, context):
        global _GEOMETRY_DRAFT
        if _GEOMETRY_DRAFT is not None and _GEOMETRY_DRAFT.get("owner") == id(self):
            _GEOMETRY_DRAFT = None
            _tag_views(context, context.scene)

    def invoke(self, context, event):
        global _GEOMETRY_DRAFT
        try:
            if self.role not in _ROLE_LABELS:
                raise ValueError("Выбери сустав")
            if context.mode != "OBJECT":
                raise ValueError("Выдели грани тела в Edit Mode, затем вернись в Object Mode")
            obj = context.active_object
            if obj is None or obj.type != "MESH":
                raise ValueError("Выбери зарегистрированный mesh тела")
            from .model import UUID_TAG, WORKING_SOURCE_TAG
            object_uuid = obj.get(WORKING_SOURCE_TAG) or obj.get(UUID_TAG)
            if not isinstance(object_uuid, str) or not object_uuid:
                raise ValueError("Активный mesh не зарегистрирован")
            polygon_indices = [polygon.index for polygon in obj.data.polygons if polygon.select]
            if not polygon_indices:
                raise ValueError("Выдели грани вокруг сустава")
            result, points = _read(context)
            profile = result["profile"]
            existing = next((point for point in points if point.get("role") == self.role), None)
            if existing and existing["locked"]:
                raise ValueError("Сустав закреплён — сначала освободи его")
            axis = getattr(context.scene, "rig_studio_geometry_axis", "Z")
            direction = {"X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0),
                         "Z": (0.0, 0.0, 1.0)}.get(axis)
            if direction is None:
                raise ValueError("Ось измерения недоступна")
            cursor = tuple(float(value) for value in context.scene.cursor.location)
            method = getattr(context.scene, "rig_studio_geometry_method", "section_centroid")
            if method == "section_centroid":
                query = {"origin_world": list(cursor), "normal_world": list(direction)}
            elif method == "ray_midpoint":
                from mathutils import Vector
                corners = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
                extent = max((corner - Vector(cursor)).length for corner in corners) + 1.0
                query = {"start_world": [cursor[i] - extent * direction[i] for i in range(3)],
                         "end_world": [cursor[i] + extent * direction[i] for i in range(3)]}
            else:
                raise ValueError("Метод измерения недоступен")
            request = dict(_base(result), command="landmark.suggest_geometry",
                           expected_source_fingerprint=profile["settings"]["model"]["source"]["fingerprint"],
                           role=self.role, selection={"object_uuid": object_uuid,
                                                       "polygon_indices": polygon_indices},
                           method=method, query=query)
            response = adapter.execute(request, context)
            if not response["ok"]:
                raise ValueError(_message(response))
            suggestion = response["result"]
            if suggestion["status"] != "suggested":
                raise ValueError("Нельзя измерить сустав: " + _geometry_reason(
                    suggestion.get("reason", "unknown")))
            command = dict(suggestion["accept_command"])
            if existing is None:
                command["name"] = _ROLE_LABELS[self.role]
            self._command = command
            self._scene = _pointer(context.scene)
            self._window = _pointer(context.window)
            self._character_id = profile["id"]
            self._position = tuple(suggestion["world_position"])
            self._method = method
            _GEOMETRY_DRAFT = {"owner": id(self), "scene": self._scene,
                               "character_id": self._character_id,
                               "world_position": self._position,
                               "name": _ROLE_LABELS[self.role],
                               "source_ids": {_pointer(obj), _pointer(obj.data)}}
            context.scene.rig_studio_show_points = True
            _ensure_overlay()
            _tag_views(context, context.scene)
            return context.window_manager.invoke_props_dialog(self, width=420)
        except (AttributeError, KeyError, ReferenceError, RuntimeError, TypeError, ValueError) as exc:
            self._clear(context)
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

    def draw(self, context):
        self.layout.label(text=_ROLE_LABELS.get(self.role, self.role))
        self.layout.label(text="Центр сечения" if self._method == "section_centroid"
                          else "Середина толщины замкнутого объёма")
        self.layout.label(text="XYZ: " + ", ".join(f"{value:.4f}" for value in self._position))
        self.layout.label(text="Анатомическую точность проверь вручную", icon="INFO")
        self.layout.label(text="Подтверди, чтобы сохранить предложенную точку")

    def execute(self, context):
        try:
            if (_pointer(context.scene) != self._scene or _pointer(context.window) != self._window
                    or context.scene.rig_studio_active_id != self._character_id):
                raise ValueError("Сцена или персонаж изменились: измерь заново")
            return _write(self, context, self._command)
        except (AttributeError, KeyError, ReferenceError, RuntimeError, TypeError, ValueError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        finally:
            self._clear(context)

    def cancel(self, context):
        self._clear(context)


class RIGSTUDIO_OT_region_ring(bpy.types.Operator):
    """Preview and explicitly accept a geometry-only annular face guide."""
    bl_idname = "rig_studio.region_ring"
    bl_label = "Предложить луп-направляющую"
    bl_description = "Проверить выделенную полосу граней как геометрическую направляющую"
    bl_options = {"REGISTER", "UNDO"}

    def invoke(self, context, event):
        try:
            if context.mode != "OBJECT":
                raise ValueError("В Edit Mode выдели полосу граней, затем вернись в Object Mode и запусти проверку; одних рёбер недостаточно")
            obj = context.active_object
            if obj is None or obj.type != "MESH":
                raise ValueError("Выбери зарегистрированный mesh тела")
            from .model import UUID_TAG, WORKING_SOURCE_TAG
            object_uuid = obj.get(WORKING_SOURCE_TAG) or obj.get(UUID_TAG)
            if not isinstance(object_uuid, str) or not object_uuid:
                raise ValueError("Активный mesh не зарегистрирован")
            polygon_indices = [polygon.index for polygon in obj.data.polygons if polygon.select]
            if not polygon_indices:
                raise ValueError("Выдели грани связанной полосы в Edit Mode, затем вернись в Object Mode; одного edge loop недостаточно")
            result, _points = _read(context)
            profile = result["profile"]
            request = dict(_base(result), command="region.preview_ring",
                           expected_source_fingerprint=profile["settings"]["model"]["source"]["fingerprint"],
                           selection={"object_uuid": object_uuid, "polygon_indices": polygon_indices})
            response = adapter.execute(request, context)
            if not response["ok"]:
                raise ValueError(_message(response))
            preview = response["result"]
            if preview.get("status") != "suggested":
                reason = preview.get("reason", "неоднозначная геометрия")
                reason = {"not_annular": "полоса не образует замкнутое кольцо",
                          "multiple_components": "выделение состоит из нескольких участков",
                          "open_boundary": "граница кольца разомкнута",
                          "non_manifold": "геометрия кольца неоднозначна",
                          "modified_or_shape_key_mesh": "модификаторы или shape keys не поддерживаются"}.get(reason, reason)
                self.report({"WARNING"}, "Луп не подходит: " + str(reason))
                return {"CANCELLED"}
            self._command = dict(preview["accept_command"])
            self._scene = _pointer(context.scene)
            self._window = _pointer(context.window)
            self._character_id = profile["id"]
            self._summary = str(preview.get("summary", "Геометрическая направляющая по выделенной полосе"))
            origin = preview.get("axis_origin")
            centers = preview.get("boundary_centers") or ()
            self._geometry_lines = []
            if isinstance(origin, (list, tuple)) and len(origin) == 3:
                self._geometry_lines.append("Ось: " + ", ".join(f"{float(v):.3f}" for v in origin))
            for index, center in enumerate(centers[:2], 1):
                if isinstance(center, (list, tuple)) and len(center) == 3:
                    self._geometry_lines.append(f"Центр границы {index}: " + ", ".join(f"{float(v):.3f}" for v in center))
            return context.window_manager.invoke_props_dialog(self, width=440)
        except (AttributeError, KeyError, ReferenceError, RuntimeError, TypeError, ValueError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

    def draw(self, context):
        self.layout.label(text=self._summary)
        for line in self._geometry_lines:
            self.layout.label(text=line)
        self.layout.label(text="Только геометрическая направляющая; анатомия не проверена", icon="INFO")
        self.layout.label(text="Выбрана полоса граней, не edge loop. Это геометрический замер.")
        self.layout.label(text="Подтверди, чтобы сохранить её в профиле")

    def execute(self, context):
        try:
            if (_pointer(context.scene) != self._scene or _pointer(context.window) != self._window
                    or context.scene.rig_studio_active_id != self._character_id):
                raise ValueError("Сцена или персонаж изменились: выполни предпросмотр заново")
            result = _write(self, context, self._command)
            if result == {"FINISHED"}:
                self.report({"INFO"}, "Геометрическая направляющая сохранена: " + self._summary)
            return result
        except (AttributeError, KeyError, ReferenceError, RuntimeError, TypeError, ValueError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class RIGSTUDIO_OT_landmark_pin_click(bpy.types.Operator):
    bl_idname = "rig_studio.landmark_pin_click"
    bl_label = "Выбрать метку сустава"
    bl_description = "Выбрать видимую метку и открыть её уточнение"

    def invoke(self, context, event):
        if (_ACTIVE is not None or _OVERLAY_HANDLE is None or _OVERLAY_ERROR is not None
                or getattr(context, "mode", None) != "OBJECT"
                or context.area is None or context.area.type != "VIEW_3D"
                or not getattr(context.scene, "rig_studio_active_id", "")
                or not getattr(context.scene, "rig_studio_show_points", True)):
            return {"PASS_THROUGH"}
        region = next((item for item in context.area.regions
                       if item.type == "WINDOW" and _inside(item, event.mouse_x, event.mouse_y)), None)
        if region is None:
            return {"PASS_THROUGH"}
        try:
            _, _, _, view = live_view._target(context, {
                "window_id": runtime_id(context.window), "area_id": runtime_id(context.area),
                "region_id": runtime_id(region)})
            display = _display_for(context)
            if not display.current():
                return {"PASS_THROUGH"}
            point_id = _pick(_project(display.points, region, view),
                             event.mouse_x - region.x, event.mouse_y - region.y)
            point = next((item for item in display.points if item["id"] == point_id), None)
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
            return {"PASS_THROUGH"}
        if point is None:
            return {"PASS_THROUGH"}
        _select(context, display.character_id, point_id)
        if point["locked"]:
            self.report({"INFO"}, "Сустав закреплён — сначала освободи его")
            return {"FINISHED"}
        bpy.ops.rig_studio.landmark_place("INVOKE_DEFAULT", landmark_id=point_id)
        return {"FINISHED"}


class RIGSTUDIO_OT_landmark_refresh(bpy.types.Operator):
    bl_idname = "rig_studio.landmark_refresh"
    bl_label = "Обновить показ меток"
    bl_description = "Заново проверить источник и показать совместимые метки"

    def execute(self, context):
        try:
            result, points = _read(context)
            _cache_display(context, result, points)
            _ensure_overlay()
            _tag_views(context, context.scene)
            return {"FINISHED"}
        except (ValueError, ReferenceError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class RIGSTUDIO_OT_landmark(bpy.types.Operator):
    """Advanced numeric/cursor actions, outside the normal guided workflow."""
    bl_idname = "rig_studio.landmark"
    bl_label = "Сустав Rig Studio"
    bl_options = {"REGISTER", "UNDO"}
    action: EnumProperty(items=[("ADD", "Свободная точка", "Добавить произвольную точку у 3D-курсора"),
                                ("MOVE", "Мировые XYZ", "Задать мировые координаты сустава"),
                                ("LOCK", "Закрепить / освободить", "Изменить защиту сустава"),
                                ("REMOVE", "Удалить сустав", "Удалить незакреплённый сустав")])
    landmark_id: StringProperty(options={"HIDDEN"})
    name: StringProperty(name="Имя точки", default="Точка", maxlen=128)
    position: FloatVectorProperty(name="Мировые XYZ", size=3, subtype="XYZ", precision=5)

    def invoke(self, context, event):
        try:
            result, points = _read(context)
            self._base = _base(result)
            self._scene, self._window = _pointer(context.scene), _pointer(context.window)
            point = next((item for item in points if item["id"] == self.landmark_id), None)
            if self.action != "ADD" and point is None:
                raise ValueError("Выбери существующий сустав")
            if self.action == "ADD":
                self.position = tuple(context.scene.cursor.location)
            else:
                self.position, self._locked = point["world_position"], point["locked"]
                if self.action in {"MOVE", "REMOVE"} and point["locked"]:
                    raise ValueError("Сначала освободи закреплённый сустав")
            if self.action == "LOCK":
                return self.execute(context)
            if self.action == "REMOVE":
                return context.window_manager.invoke_confirm(self, event)
            return context.window_manager.invoke_props_dialog(self)
        except (ValueError, ReferenceError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

    def draw(self, context):
        if self.action == "ADD":
            self.layout.prop(self, "name")
            self.layout.label(text="Позиция 3D-курсора при открытии диалога")
        self.layout.prop(self, "position")

    def execute(self, context):
        if not hasattr(self, "_base"):
            self.report({"ERROR"}, "Открой действие через панель суставов")
            return {"CANCELLED"}
        if (_pointer(context.scene) != self._scene or _pointer(context.window) != self._window
                or context.scene.rig_studio_active_id != self._base["character_id"]):
            self.report({"ERROR"}, "Сцена или персонаж изменились: открой диалог заново")
            return {"CANCELLED"}
        command = dict(self._base, command="landmark." + self.action.lower())
        if self.action == "ADD":
            command.update(name=self.name, position=list(self.position))
        else:
            command["landmark_id"] = self.landmark_id
            if self.action == "MOVE":
                command["position"] = list(self.position)
            elif self.action == "LOCK":
                command["locked"] = not self._locked
        return _write(self, context, command)


@persistent
def _reset(*_args):
    global _GEOMETRY_DRAFT
    if _ACTIVE is not None:
        _ACTIVE.close()
    _SELECTION.clear()
    _DISPLAYS.clear()
    _GEOMETRY_DRAFT = None


@persistent
def _source_update(scene, depsgraph):
    global _GEOMETRY_DRAFT
    session = _ACTIVE
    try:
        if session is not None and not session.valid(bpy.context):
            session.close()
            session = None
        changed = {_pointer(getattr(update.id, "original", update.id)) for update in depsgraph.updates
                   if update.is_updated_geometry or update.is_updated_transform}
        if _GEOMETRY_DRAFT is not None and changed & _GEOMETRY_DRAFT["source_ids"]:
            _GEOMETRY_DRAFT = None
        for display in tuple(_DISPLAYS.values()):
            if changed & display.source_ids:
                display.invalidate("Модель изменилась — обнови измерение")
        if session is not None and changed & session.source_ids:
            session.close()
    except (AttributeError, ReferenceError, RuntimeError):
        if session is not None:
            session.close()
        for display in _DISPLAYS.values():
            display.invalidate("Исходная модель недоступна")


def _show_update(scene, context):
    if not scene.rig_studio_show_points and _ACTIVE is not None and _pointer(_ACTIVE.scene) == _pointer(scene):
        _ACTIVE.close()
    _tag_views(context, scene)


def draw_panel(layout, context, profile):
    box = layout.box()
    box.label(text="Шаг 2 · Суставы", icon="EMPTY_AXIS")
    if not profile["settings"].get("model"):
        box.label(text="Сначала выбери модель")
        return
    box.prop(context.scene, "rig_studio_show_points", text="Показывать метки в 3D")
    box.label(text="Лево / право — со стороны персонажа")
    box.prop(context.scene, "rig_studio_geometry_method", text="По геометрии")
    box.prop(context.scene, "rig_studio_geometry_axis", text="Ось сечения / луча")
    points = landmarks.points(profile)
    roles = {point.get("role"): point for point in points.values() if point.get("role")}
    chosen = selected(context, profile["id"])
    for pair in _ROLE_PAIRS:
        row = box.row(align=True)
        for role, label in (pair[:2], pair[2:]):
            point = roles.get(role)
            pair_controls = row.row(align=True)
            op = pair_controls.operator("rig_studio.landmark_place", text=label,
                              icon="LOCKED" if point and point["locked"] else "CHECKMARK" if point else "EMPTY_AXIS",
                              depress=chosen == (point["id"] if point else "role:" + role))
            op.role = role
            geom = pair_controls.operator("rig_studio.landmark_geometry", text="", icon="MESH_GRID")
            geom.role = role
    for role, label in _ROLE_CENTRAL:
        point = roles.get(role)
        row = box.row(align=True)
        op = row.operator("rig_studio.landmark_place", text=label,
                          icon="LOCKED" if point and point["locked"] else "CHECKMARK" if point else "EMPTY_AXIS",
                          depress=chosen == (point["id"] if point else "role:" + role))
        op.role = role
        geom = row.operator("rig_studio.landmark_geometry", text="", icon="MESH_GRID")
        geom.role = role
    point = points.get(chosen)
    if point:
        op = box.operator("rig_studio.landmark", text="Освободить сустав" if point["locked"] else "Закрепить сустав",
                          icon="UNLOCKED" if point["locked"] else "LOCKED")
        op.action, op.landmark_id = "LOCK", point["id"]
    if _ACTIVE is not None and _pointer(_ACTIVE.scene) == _pointer(context.scene):
        box.label(text="Черновик: " + _ACTIVE.name)
        box.label(text=_ACTIVE.status, icon="CHECKMARK" if _ACTIVE.depth_confirmed else "INFO")
    box.label(text="Вручную: поставь спереди, уточни сбоку")
    box.label(text="ЛКМ — поставить / уточнить")
    box.label(text="Enter — сохранить; Esc — отменить")
    box.label(text="Геометрия: выдели грани в Edit Mode, Tab,")
    box.label(text="курсор на срез и нажми значок сетки")
    box.operator("rig_studio.region_ring", text="Проверить выделенную полосу как луп", icon="MESH_CIRCLE")
    box.label(text="Геометрическая направляющая; анатомия не проверена")
    display = _DISPLAYS.get(_pointer(context.scene))
    reason = _OVERLAY_ERROR or (display.reason if display and display.matches(context) else None)
    if reason:
        box.label(text=reason, icon="ERROR")
        box.operator("rig_studio.landmark_refresh", text="Обновить показ меток", icon="FILE_REFRESH")


def draw_advanced(layout, context, profile):
    points = landmarks.points(profile)
    chosen = selected(context, profile["id"])
    layout.operator("rig_studio.landmark", text="Свободная точка у 3D-курсора", icon="ADD").action = "ADD"
    for point in points.values():
        row = layout.row(align=True)
        op = row.operator("rig_studio.landmark_select", text=point["name"],
                          icon="LOCKED" if point["locked"] else "EMPTY_AXIS", depress=chosen == point["id"])
        op.landmark_id = point["id"]
    point = points.get(chosen)
    if point:
        row = layout.row(align=True)
        row.enabled = not point["locked"]
        op = row.operator("rig_studio.landmark", text="Мировые XYZ")
        op.action, op.landmark_id = "MOVE", point["id"]
        op = row.operator("rig_studio.landmark", text="Удалить", icon="TRASH")
        op.action, op.landmark_id = "REMOVE", point["id"]
        if not point["locked"]:
            op = layout.operator("rig_studio.landmark_place", text="Уточнить в видах")
            op.landmark_id = point["id"]
    layout.label(text="XYZ: мировые координаты Blender")


CLASSES = (RIGSTUDIO_OT_landmark_place, RIGSTUDIO_OT_landmark_select,
           RIGSTUDIO_OT_landmark_geometry,
           RIGSTUDIO_OT_region_ring,
           RIGSTUDIO_OT_landmark_pin_click,
           RIGSTUDIO_OT_landmark_refresh, RIGSTUDIO_OT_landmark)


def _register_click_keymap():
    global _CLICK_KEYMAP, _CLICK_KEYMAP_ITEM
    if _CLICK_KEYMAP_ITEM is not None:
        return
    manager = getattr(bpy.context, "window_manager", None)
    keyconfig = getattr(getattr(manager, "keyconfigs", None), "addon", None)
    if keyconfig is None:
        return
    keymap = keyconfig.keymaps.new(name="3D View", space_type="VIEW_3D")
    item = keymap.keymap_items.new(RIGSTUDIO_OT_landmark_pin_click.bl_idname,
                                    "LEFTMOUSE", "PRESS")
    _CLICK_KEYMAP, _CLICK_KEYMAP_ITEM = keymap, item


def _unregister_click_keymap():
    global _CLICK_KEYMAP, _CLICK_KEYMAP_ITEM
    if _CLICK_KEYMAP is not None and _CLICK_KEYMAP_ITEM is not None:
        try:
            _CLICK_KEYMAP.keymap_items.remove(_CLICK_KEYMAP_ITEM)
        except (ReferenceError, RuntimeError, ValueError):
            pass
    _CLICK_KEYMAP, _CLICK_KEYMAP_ITEM = None, None


def register():
    for cls in CLASSES:
        if not cls.is_registered:
            bpy.utils.register_class(cls)
    if not hasattr(bpy.types.Scene, "rig_studio_show_points"):
        bpy.types.Scene.rig_studio_show_points = BoolProperty(
            name="Показывать метки в 3D", default=True, options={"SKIP_SAVE"}, update=_show_update)
    if not hasattr(bpy.types.Scene, "rig_studio_geometry_method"):
        bpy.types.Scene.rig_studio_geometry_method = EnumProperty(
            name="Геометрическая подсказка", options={"SKIP_SAVE"},
            items=(("section_centroid", "Сечение", "Центр замкнутого контура сечения"),
                   ("ray_midpoint", "Толщина", "Середина входа и выхода замкнутого объёма")),
            default="section_centroid")
    if not hasattr(bpy.types.Scene, "rig_studio_geometry_axis"):
        bpy.types.Scene.rig_studio_geometry_axis = EnumProperty(
            name="Ось", options={"SKIP_SAVE"},
            items=(("X", "X", "Мировая X"), ("Y", "Y", "Мировая Y"),
                   ("Z", "Z", "Мировая Z")), default="Z")
    for name in ("undo_pre", "redo_pre", "load_pre"):
        handlers = getattr(bpy.app.handlers, name)
        if _reset not in handlers:
            handlers.append(_reset)
    if _source_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_source_update)
    _register_click_keymap()
    _ensure_overlay()


def unregister():
    _reset()
    _unregister_click_keymap()
    _remove_overlay()
    for name in ("undo_pre", "redo_pre", "load_pre"):
        handlers = getattr(bpy.app.handlers, name)
        if _reset in handlers:
            handlers.remove(_reset)
    if _source_update in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_source_update)
    if hasattr(bpy.types.Scene, "rig_studio_show_points"):
        del bpy.types.Scene.rig_studio_show_points
    if hasattr(bpy.types.Scene, "rig_studio_geometry_method"):
        del bpy.types.Scene.rig_studio_geometry_method
    if hasattr(bpy.types.Scene, "rig_studio_geometry_axis"):
        del bpy.types.Scene.rig_studio_geometry_axis
    for cls in reversed(CLASSES):
        if cls.is_registered:
            bpy.utils.unregister_class(cls)
