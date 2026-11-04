"""Small Russian N-panel; every visible action uses the shared command API."""
import os
import tempfile
import uuid
import bpy
from bpy.props import StringProperty, EnumProperty, FloatProperty
from bpy_extras.io_utils import ImportHelper, ExportHelper
from . import core, adapter, landmark_ui, modules, extensions, face_mapping

_TARGET_LABELS = {"unity": "Unity", "unreal": "Unreal Engine", "godot": "Godot",
                  "threejs": "Three.js", "custom": "Своя"}
_CHARACTER_ENUM_DESCRIPTION = "Профиль персонажа"
# Blender may keep pointers to enum strings after an items callback returns.
# Keep every dynamic identifier/name alive until the RNA property is removed.
_CHARACTER_ENUM_STRINGS = {}
_BIND_ENUM_STRINGS = {}
_BIND_ENUM_CACHE = {}
_FACE_ENUM_STRINGS = {}
_FACE_ENUM_CACHE = {}
_FACE_SNAPSHOTS = {}


def _remember_face(context, report):
    _FACE_SNAPSHOTS[(context.scene.as_pointer(), report["character_id"])] = report


def _face_string(value):
    return _FACE_ENUM_STRINGS.setdefault(value, value)


def _face_sources(self, context):
    try:
        inventory = core.loads(self.inventory_json)
    except core.StudioError:
        return [("NONE", "Нет источников", "Выбери зарегистрированную модель", 0)]
    rows = tuple((row["source_uuid"], row["name"]) for row in inventory.get("sources", []))
    if not rows:
        return [("NONE", "Нет источников", "Обнови данные зарегистрированной модели", 0)]
    signature = ("face_sources", rows)
    if signature not in _FACE_ENUM_CACHE:
        _FACE_ENUM_CACHE[signature] = tuple((_face_string(identity), _face_string(name),
            _face_string("Источник " + identity), index) for index, (identity, name) in enumerate(rows))
    return _FACE_ENUM_CACHE[signature]


def _face_keys(self, context):
    try:
        report = core.loads(self.inventory_json)
    except core.StudioError:
        report = {"inventory": {}, "sources": []}
    names = tuple(_face_key_names(report, self.source_uuid))
    signature = ("face_keys", names)
    if signature not in _FACE_ENUM_CACHE:
        _FACE_ENUM_CACHE[signature] = (("NONE", "Выбери форму", "Basis исключена", 0),) + tuple(
            (_face_string("KEY_" + str(index)), _face_string(name), _face_string("Исходная форма " + name), index + 1)
            for index, name in enumerate(names))
    return _FACE_ENUM_CACHE[signature]


def _face_key_names(report, source_uuid):
    basis = next((row.get("basis_key") for row in report.get("sources", []) if row["source_uuid"] == source_uuid), None)
    return [name for name in report.get("inventory", {}).get(source_uuid, {}).get("shape_keys", [])
            if name not in {"Basis", basis}]

_SLOT_LABELS = {"pelvis": "Таз", "base": "Начало", "tip": "Конец",
                "head": "Голова", "shoulder": "Плечо", "elbow": "Локоть",
                "wrist": "Запястье", "hip": "Бедро", "knee": "Колено",
                "ankle": "Голеностоп", "toe": "Носок", "pivot": "Шарнир",
                "origin": "Начало взгляда", "target": "Цель взгляда"}


def _character_enum_string(value):
    return _CHARACTER_ENUM_STRINGS.setdefault(value, value)


def _bind_enum_string(value):
    return _BIND_ENUM_STRINGS.setdefault(value, value)


def _binding_profile(context):
    if context is None:
        return None
    response = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
    return response["result"].get("profile") if response["ok"] else None


def _binding_slots(self, context):
    profile = _binding_profile(context)
    row = profile["modules"].get(self.module_id) if profile else None
    kind = row.get("module_type") if row else None
    slots = modules.SPECS[kind][2] if kind in modules.SPECS else ()
    signature = ("slots", kind)
    if signature not in _BIND_ENUM_CACHE:
        _BIND_ENUM_CACHE[signature] = (("NONE", "Выбери часть", "Сначала выбери слот модуля", 0),) + tuple((_bind_enum_string(slot),
            _bind_enum_string(_SLOT_LABELS.get(slot, slot)),
            _bind_enum_string("Сустав для модуля " + kind), index)
            for index, slot in enumerate(slots, 1))
    return _BIND_ENUM_CACHE[signature]


def _bound_slots(self, context):
    profile = _binding_profile(context)
    row = profile["modules"].get(self.module_id) if profile else None
    refs = row.get("landmark_refs", {}) if row else {}
    points = profile["landmarks"] if profile else {}
    entries = tuple((slot, points[point_id].get("name", point_id))
                    for slot, point_id in refs.items())
    signature = ("bound_slots", entries)
    if signature not in _BIND_ENUM_CACHE:
        _BIND_ENUM_CACHE[signature] = (("NONE", "Выбери связь", "Выбери заполненный слот", 0),) + tuple(
            (_bind_enum_string(slot),
             _bind_enum_string(_SLOT_LABELS.get(slot, slot) + " · " + name),
             _bind_enum_string("Снять связь, сохранив точку на модели"), index)
            for index, (slot, name) in enumerate(entries, 1))
    return _BIND_ENUM_CACHE[signature]


def _binding_points(self, context):
    from . import landmarks
    profile = _binding_profile(context)
    points = landmarks.points(profile) if profile else {}
    signature = ("points", tuple((key, row["name"], row.get("role"))
                                 for key, row in points.items()))
    if signature not in _BIND_ENUM_CACHE:
        _BIND_ENUM_CACHE[signature] = (("NONE", "Выбери точку", "Сначала выбери сустав модели", 0),) + tuple((_bind_enum_string(key),
            _bind_enum_string(row["name"] + (" · " + row["role"] if row.get("role") else "")),
            _bind_enum_string("Точка на зарегистрированной модели"), index)
            for index, (key, row) in enumerate(points.items(), 1))
    return _BIND_ENUM_CACHE[signature]


def _character_rows(self):
    try:
        store = core.read_store(getattr(self, adapter.STORE_PROPERTY, ""))
        return tuple((profile["id"], profile["name"], profile["revision"], index)
                     for index, profile in enumerate(store["characters"].values(), 1))
    except core.StudioError:
        return ()


def _characters(self, context):
    signature = _character_rows(self)
    # Blender retains pointers to these strings. Reuse the exact tuple until its
    # visible contents change; RNA getters/setters must never rebuild this cache.
    if getattr(_characters, "signature", None) != signature:
        _characters.items = (("NONE", "Не выбран", "Создай, выбери или импортируй профиль", "NONE", 0),) + tuple(
            (_character_enum_string(identifier), _character_enum_string(name),
             _CHARACTER_ENUM_DESCRIPTION, "NONE", index)
            for identifier, name, revision, index in signature)
        _characters.signature = signature
    return _characters.items


def _get_character(self):
    return next((index for identifier, _, _, index in _character_rows(self)
                 if identifier == self.rig_studio_active_id), 0)


def _set_character(self, value):
    self.rig_studio_active_id = next((identifier for identifier, _, _, index in _character_rows(self)
                                     if index == value), "")


def _active(context):
    return context.scene.rig_studio_active_id or None


def _error_message(response):
    code = response["error"]["code"]
    messages = {"stale_revision": "Профиль изменился: обнови выбранного персонажа и повтори действие",
                "schema": "Некорректные поля или значения профиля",
                "schema_version": "Версия профиля пока не поддерживается",
                "invalid_json": "Некорректный JSON", "nonfinite": "Координаты и числа должны быть конечными",
                "duplicate_id": "В профиле повторяются идентификаторы",
                "dangling_ref": "Ссылка профиля указывает на отсутствующий элемент",
                "cycle": "В связях профиля обнаружен цикл", "not_found": "Персонаж не найден",
                "no_snapshot": "Нет предыдущей операции для отката", "payload_limit": "Превышен предел данных",
                "context": "Диагностика доступна в режиме объекта",
                "capability": "Установи и включи совместимый Rigify",
                "ownership": "Диагностическая коллекция неоднозначна или неполна",
                "host_error": "Ошибка Blender; подробности доступны в ответе API",
                "build_failed": "Rigify не завершил диагностическую сборку",
                "landmark_locked": "Сначала освободи закреплённый сустав",
                "landmark_space": "Система координат суставов несовместима с моделью",
                "stale_landmarks": "Источник суставов изменился: восстанови совместимый профиль",
                "duplicate_landmark_role": "Этот сустав уже задан — выбери его для перемещения",
                "landmark_role": "Роль сустава нельзя менять после создания",
                "module_conflict": "Схема уже существует; сначала проверь её",
                "module_root": "В схеме должен быть один корневой модуль",
                "port_type": "Выбранные соединения модулей несовместимы",
                "port_capacity": "К этому соединению уже прикреплён модуль"}
    messages.update({"module_missing": "Выбери поддерживаемый модуль схемы",
                     "module_unsupported": "Этот тип модуля пока не поддерживается",
                     "module_slot": "У модуля нет такого сустава",
                     "unmanaged_landmark": "Выбери отмеченный сустав зарегистрированной модели",
                     "duplicate_module_point": "Для разных частей одного модуля нужны разные точки"})
    messages.update({"fit_frame": "Для первой подгонки нужен человек в метрах, Z вверх и -Y вперёд",
                     "fit_unsupported": "Первая подгонка поддерживает исходную схему «Человек»",
                     "fit_bindings": "Исправь чужие или противоречивые связи суставов",
                     "fit_geometry": "Проверь расположение суставов нейтральной позы"})
    messages.update({"source_invalid": "Модель не подходит: " + response["error"]["message"],
                     "source_missing": "Исходная модель отсутствует в сцене",
                     "stale_source": "Геометрия, положение или единицы изменились: обнови модель",
                     "stale_session": "Сцена изменилась или был откат: перечитай профиль",
                     "geometry_unsupported": "Выбранный объём или сечение изменились: измерь сустав заново",
                     "stale_geometry_suggestion": "Геометрическая точка изменилась: измерь сустав заново"})
    messages.update({"face_mapping": "Проверь канал, UUID источника и название формы",
                     "face_inventory": "Не удалось прочитать формы зарегистрированной модели",
                     "face_source_missing": "Выбранный источник отсутствует среди зарегистрированных",
                     "face_key_missing": "Выбранная форма отсутствует на источнике",
                     "face_basis": "Базовую форму нельзя назначать каналу",
                     "face_target_duplicate": "Эта форма уже назначена другому каналу",
                     "face_stale_source": "Исходные формы или анимация изменились: проверь и сохрани карту заново",
                     "face_unsupported": "Есть неподдерживаемые данные: сохранение карты заблокировано",
                     "candidate_incompatible": "Кандидат создан старой версией: он сохранён, нужна отдельная безопасная миграция",
                     "weights_incompatible": "Кандидат весов создан старой версией: он сохранён, нужна отдельная безопасная миграция",
                     "stale_plan": "План устарел: повтори предпросмотр"})
    return messages.get(code, "Операция Rig Studio не выполнена: " + code)


def _report_model_cleanup(operator, result):
    if result.get("cleanup_pending"):
        operator.report({"WARNING"}, "Рабочая модель готова; очистка старых копий не завершена: " +
                        result.get("cleanup_warning", "проверь скрытые старые копии"))


def _run(operator, command, context):
    result = adapter.execute(command, context)
    if not result["ok"]:
        operator.report({"ERROR"}, _error_message(result))
        return {"CANCELLED"}
    character_id = result["result"].get("character_id")
    if character_id and result["result"].get("profile"):
        context.scene.rig_studio_active_character = character_id
    elif character_id and result["result"].get("restored"):
        context.scene.rig_studio_active_id = ""
    height = result.get("actual_height_m") if isinstance(result, dict) else None
    operator.report({"INFO"}, ("Рабочая модель готова: %.1f см" % (height * 100)
                                if isinstance(height, (int, float)) else
                                "Rig Studio: операция выполнена"))
    _report_model_cleanup(operator, result["result"])
    return {"FINISHED"}


class RIGSTUDIO_OT_command(bpy.types.Operator):
    bl_idname = "rig_studio.command"
    bl_label = "Команда Rig Studio"
    bl_description = "Типизированная JSON-команда; изменения поддерживают Ctrl+Z"
    bl_options = {"REGISTER", "UNDO"}
    command_json: StringProperty(name="Command JSON", default="{}")

    def execute(self, context):
        try:
            command = core.loads(self.command_json)
        except core.StudioError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return _run(self, command, context)


class RIGSTUDIO_OT_create(bpy.types.Operator):
    bl_idname = "rig_studio.create"
    bl_label = "Создать персонажа"
    bl_description = "Создать профиль персонажа и выбрать его активным"
    bl_options = {"REGISTER", "UNDO"}
    name: StringProperty(name="Имя персонажа", description="Имя нового профиля", default="Персонаж", maxlen=128)
    export_target: EnumProperty(name="Цель", description="Целевой движок для будущего экспорта", items=[
        ("unity", "Unity", "Настройка будущего экспорта"),
        ("unreal", "Unreal Engine", "Настройка будущего экспорта"),
        ("godot", "Godot", "Настройка будущего экспорта"),
        ("threejs", "Three.js", "Настройка будущего экспорта"),
        ("custom", "Своя", "Пользовательский договор экспорта")], default="unity")
    target_height_cm: FloatProperty(name="Рост, см (0 = исходный)", min=0, max=100000,
                                    precision=1, default=0)
    body_name: StringProperty(options={"HIDDEN"})
    selection_snapshot: StringProperty(options={"HIDDEN"})

    def invoke(self, context, event):
        meshes = [obj for obj in context.selected_objects if obj.type == "MESH"]
        if meshes:
            active = context.view_layer.objects.active
            self.body_name = active.name if active in meshes else meshes[0].name
            snapshot, failure = _selection_snapshot(context)
            if failure:
                self.report({"ERROR"}, failure)
                return {"CANCELLED"}
            self.selection_snapshot = snapshot
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        self.layout.prop(self, "name")
        self.layout.prop(self, "export_target")
        self.layout.prop(self, "target_height_cm")
        meshes = [obj for obj in context.selected_objects if obj.type == "MESH"]
        if meshes:
            self.layout.label(text="Тело: %s; остальные выделенные сетки будут копиями" % self.body_name)
        else:
            self.layout.label(text="Без выделенной сетки создаётся пустой профиль")

    def execute(self, context):
        meshes = [obj for obj in context.selected_objects if obj.type == "MESH"]
        if not meshes:
            return _run(self, {"command": "profile.create", "name": self.name,
                               "export_target": self.export_target}, context)
        snapshot, failure = _selection_snapshot(context)
        if failure or snapshot != self.selection_snapshot:
            self.report({"ERROR"}, failure or "Выделение модели изменилось; открой диалог заново")
            return {"CANCELLED"}
        roles = [{"name": obj.name, "role": "body" if obj.name == self.body_name else "other"}
                 for obj in context.selected_objects]
        state = adapter.execute({"command": "profile.read"}, context)
        if not state["ok"]:
            self.report({"ERROR"}, _error_message(state))
            return {"CANCELLED"}
        response = adapter.execute({"command": "model.setup", "name": self.name,
            "export_target": self.export_target, "roles": roles,
            "target_height_m": self.target_height_cm / 100 if self.target_height_cm else None,
            "expected_scene_token": state["result"]["scene_token"]}, context)
        if not response["ok"]:
            self.report({"ERROR"}, _error_message(response))
            return {"CANCELLED"}
        context.scene.rig_studio_active_character = response["result"]["character_id"]
        self.report({"INFO"}, "Рабочая модель готова: %.1f см" %
                    (response["result"]["actual_height_m"] * 100))
        _report_model_cleanup(self, response["result"])
        return {"FINISHED"}


def _template_changed(operator, context):
    if not operator.character_id or not operator.expected_scene_token:
        return
    try:
        revision = int(operator.expected_revision)
    except ValueError:
        return
    preview = adapter.execute({"command": "module.template.preview",
        "character_id": operator.character_id, "expected_revision": revision,
        "expected_scene_token": operator.expected_scene_token,
        "template_id": operator.template_id}, context)
    operator.preview_json = core.dumps(preview["result"]) if preview["ok"] else ""


class RIGSTUDIO_OT_template(bpy.types.Operator):
    bl_idname = "rig_studio.template"
    bl_label = "Создать схему рига"
    bl_description = "Добавить дерево модулей; кости и веса пока не создаются"
    bl_options = {"REGISTER", "UNDO"}
    template_id: EnumProperty(name="Основа", items=[
        ("human", "Человек", "Две руки и две ноги"),
        ("biped_animal", "Двуногий зверь", "Две руки, две ноги и хвост"),
        ("synthetic_six_limb", "Шесть конечностей", "Четыре руки и две ноги")],
        update=_template_changed)
    character_id: StringProperty(options={"HIDDEN"})
    expected_revision: StringProperty(options={"HIDDEN"})
    expected_scene_token: StringProperty(options={"HIDDEN"})
    preview_json: StringProperty(options={"HIDDEN"})

    def invoke(self, context, event):
        response = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
        if not response["ok"] or not response["result"].get("profile"):
            self.report({"ERROR"}, "Выбери профиль персонажа")
            return {"CANCELLED"}
        profile = response["result"]["profile"]
        if profile["modules"]:
            self.report({"ERROR"}, "Схема уже существует")
            return {"CANCELLED"}
        self.character_id = profile["id"]
        self.expected_revision = str(profile["revision"])
        self.expected_scene_token = response["result"]["scene_token"]
        _template_changed(self, context)
        if not self.preview_json:
            self.report({"ERROR"}, "Не удалось показать схему")
            return {"CANCELLED"}
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "template_id", text="Основа")
        try:
            plan = core.loads(self.preview_json)
        except core.StudioError:
            layout.label(text="Предпросмотр устарел — открой заново", icon="ERROR")
            return
        if plan["template_id"] != self.template_id:
            layout.label(text="Выбор изменился — открой создание заново", icon="ERROR")
            return
        box = layout.box()
        box.label(text="Будет добавлено: %d модулей" % len(plan["tree"]))
        for row in plan["tree"]:
            box.label(text=("· " * min(row["depth"], 4)) + row["name"])
        layout.label(text="Суставы, кости и веса не создаются", icon="INFO")
        layout.label(text="Подтверди схему кнопкой OK")

    def execute(self, context):
        try:
            preview = core.loads(self.preview_json)
        except core.StudioError:
            self.report({"ERROR"}, "Предпросмотр устарел — открой создание заново")
            return {"CANCELLED"}
        if preview.get("template_id") != self.template_id:
            self.report({"ERROR"}, "Выбор изменился — открой создание заново")
            return {"CANCELLED"}
        try:
            revision = int(self.expected_revision)
        except ValueError:
            self.report({"ERROR"}, "Открой создание схемы заново")
            return {"CANCELLED"}
        return _run(self, {"command": "module.template.apply", "character_id": self.character_id,
                           "expected_revision": revision,
                           "expected_scene_token": self.expected_scene_token,
                           "template_id": self.template_id}, context)


class RIGSTUDIO_OT_bind_joint(bpy.types.Operator):
    bl_idname = "rig_studio.bind_joint"
    bl_label = "Связать сустав с модулем"
    bl_description = "Выбрать отмеченный сустав для части будущего рига; кости пока не создаются"
    bl_options = {"REGISTER", "UNDO"}
    module_id: StringProperty(options={"HIDDEN"})
    character_id: StringProperty(options={"HIDDEN"})
    expected_revision: StringProperty(options={"HIDDEN"})
    expected_scene_token: StringProperty(options={"HIDDEN"})
    slot: EnumProperty(name="Часть", description="Какой сустав модуля назначить",
                       items=_binding_slots)
    landmark_id: EnumProperty(name="Точка на модели", description="Отмеченный сустав персонажа",
                              items=_binding_points)

    def invoke(self, context, event):
        response = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
        if not response["ok"] or not response["result"].get("profile"):
            self.report({"ERROR"}, "Выбери профиль персонажа")
            return {"CANCELLED"}
        profile = response["result"]["profile"]
        module = profile["modules"].get(self.module_id)
        if not module or module.get("module_type") not in modules.SPECS:
            self.report({"ERROR"}, "Выбери модуль схемы")
            return {"CANCELLED"}
        if len(_binding_points(self, context)) <= 1:
            self.report({"ERROR"}, "Сначала отметь суставы на модели")
            return {"CANCELLED"}
        self.character_id = profile["id"]
        self.expected_revision = str(profile["revision"])
        self.expected_scene_token = response["result"]["scene_token"]
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        profile = _binding_profile(context)
        module = profile["modules"].get(self.module_id) if profile else None
        layout.label(text=module["name"] if module else "Модуль изменился", icon="BONE_DATA")
        layout.prop(self, "slot")
        layout.prop(self, "landmark_id")
        layout.label(text="Точка будет связана со слотом схемы", icon="INFO")
        layout.label(text="Кости и веса пока не создаются")

    def execute(self, context):
        try:
            revision = int(self.expected_revision)
        except ValueError:
            self.report({"ERROR"}, "Открой назначение сустава заново")
            return {"CANCELLED"}
        if self.slot in ("", "NONE") or self.landmark_id in ("", "NONE"):
            self.report({"ERROR"}, "Выбери часть модуля и точку на модели")
            return {"CANCELLED"}
        return _run(self, {"command": "module.bind", "character_id": self.character_id,
                           "expected_revision": revision,
                           "expected_scene_token": self.expected_scene_token,
                           "module_id": self.module_id, "slot": self.slot,
                           "landmark_id": self.landmark_id}, context)


class RIGSTUDIO_OT_unbind_joint(bpy.types.Operator):
    bl_idname = "rig_studio.unbind_joint"
    bl_label = "Снять связь сустава с модулем"
    bl_description = "Освободить слот модуля; точка на модели сохраняется"
    bl_options = {"REGISTER", "UNDO"}
    module_id: StringProperty(options={"HIDDEN"})
    character_id: StringProperty(options={"HIDDEN"})
    expected_revision: StringProperty(options={"HIDDEN"})
    expected_scene_token: StringProperty(options={"HIDDEN"})
    slot: EnumProperty(name="Связь", description="Заполненный слот модуля", items=_bound_slots)

    def invoke(self, context, event):
        response = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
        if not response["ok"] or not response["result"].get("profile"):
            self.report({"ERROR"}, "Выбери профиль персонажа")
            return {"CANCELLED"}
        profile = response["result"]["profile"]
        module = profile["modules"].get(self.module_id)
        if not module or module.get("module_type") not in modules.SPECS:
            self.report({"ERROR"}, "Выбери модуль схемы")
            return {"CANCELLED"}
        if not module.get("landmark_refs"):
            self.report({"ERROR"}, "В модуле нет связей с точками")
            return {"CANCELLED"}
        self.character_id = profile["id"]
        self.expected_revision = str(profile["revision"])
        self.expected_scene_token = response["result"]["scene_token"]
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        self.layout.prop(self, "slot")
        self.layout.label(text="Точка на модели сохраняется", icon="INFO")
        self.layout.label(text="Удалить её можно после снятия всех связей")

    def execute(self, context):
        try:
            revision = int(self.expected_revision)
        except ValueError:
            self.report({"ERROR"}, "Открой снятие связи заново")
            return {"CANCELLED"}
        if self.slot in ("", "NONE"):
            self.report({"ERROR"}, "Выбери существующую связь")
            return {"CANCELLED"}
        return _run(self, {"command": "module.unbind", "character_id": self.character_id,
                           "expected_revision": revision,
                           "expected_scene_token": self.expected_scene_token,
                           "module_id": self.module_id, "slot": self.slot}, context)


class RIGSTUDIO_OT_auto_bind(bpy.types.Operator):
    bl_idname = "rig_studio.auto_bind"
    bl_label = "Связать по ролям"
    bl_description = "Предложить связи для отмеченных плеч, локтей, коленей и других известных суставов"
    bl_options = {"REGISTER", "UNDO"}
    character_id: StringProperty(options={"HIDDEN"})
    expected_revision: StringProperty(options={"HIDDEN"})
    expected_scene_token: StringProperty(options={"HIDDEN"})
    preview_json: StringProperty(options={"HIDDEN"})

    def invoke(self, context, event):
        response = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
        if not response["ok"] or not response["result"].get("profile"):
            self.report({"ERROR"}, "Выбери профиль персонажа")
            return {"CANCELLED"}
        profile = response["result"]["profile"]
        self.character_id = profile["id"]
        self.expected_revision = str(profile["revision"])
        self.expected_scene_token = response["result"]["scene_token"]
        preview = adapter.execute({"command": "module.auto_bind.preview",
            "character_id": self.character_id, "expected_revision": profile["revision"],
            "expected_scene_token": self.expected_scene_token}, context)
        if not preview["ok"]:
            self.report({"ERROR"}, _error_message(preview))
            return {"CANCELLED"}
        if not preview["result"]["assigned"]:
            self.report({"INFO"}, "Подходящих свободных слотов нет")
            return {"CANCELLED"}
        self.preview_json = core.dumps(preview["result"])
        return context.window_manager.invoke_props_dialog(self, width=680)

    def draw(self, context):
        layout = self.layout
        try:
            plan = core.loads(self.preview_json)
        except core.StudioError:
            layout.label(text="Предпросмотр устарел — открой заново", icon="ERROR")
            return
        profile = _binding_profile(context)
        if profile is None or profile["id"] != self.character_id:
            layout.label(text="Профиль изменился — открой предпросмотр заново", icon="ERROR")
            return
        layout.label(text="Новые связи: %d" % len(plan["assigned"]))
        assigned = layout.box()
        for item in plan["assigned"]:
            module = profile["modules"].get(item["module_id"], {})
            point = profile["landmarks"].get(item["landmark_id"], {})
            assigned.label(text="%s · %s ← %s (%s)" % (
                module.get("name", "?"), _SLOT_LABELS.get(item["slot"], item["slot"]),
                point.get("name", "?"), item["role"]))
        if plan["skipped"]:
            skipped = layout.box()
            skipped.label(text="Без изменения: %d" % len(plan["skipped"]))
            reasons = {"point_missing": "точка не отмечена", "repeated_limb": "несколько конечностей",
                       "manual_binding": "сохранена ручная связь",
                       "duplicate_in_module": "точка уже в этом модуле"}
            for item in plan["skipped"]:
                module = profile["modules"].get(item["module_id"], {})
                skipped.label(text="%s · %s: %s" % (
                    module.get("name", "?"), _SLOT_LABELS.get(item["slot"], item["slot"]),
                    reasons.get(item["reason"], item["reason"])))
        layout.label(text="Это сопоставление подписей, не проверка анатомии", icon="INFO")
        layout.label(text="Кости и веса пока не создаются")

    def execute(self, context):
        try:
            revision = int(self.expected_revision)
            preview = core.loads(self.preview_json)
        except (ValueError, core.StudioError):
            self.report({"ERROR"}, "Открой назначение по ролям заново")
            return {"CANCELLED"}
        if not preview.get("assigned"):
            self.report({"ERROR"}, "В предпросмотре нет связей")
            return {"CANCELLED"}
        return _run(self, {"command": "module.auto_bind.apply", "character_id": self.character_id,
                           "expected_revision": revision,
                           "expected_scene_token": self.expected_scene_token}, context)


class RIGSTUDIO_OT_fit_preview(bpy.types.Operator):
    bl_idname = "rig_studio.fit_preview"
    bl_label = "Проверить подгонку"
    bl_description = "Показать готовность точек к первой сборке человека; сцену не изменяет"
    bl_options = {"REGISTER"}
    preview_json: StringProperty(options={"HIDDEN"})

    def invoke(self, context, event):
        response = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
        if not response["ok"] or not response["result"].get("profile"):
            self.report({"ERROR"}, "Выбери профиль персонажа")
            return {"CANCELLED"}
        profile = response["result"]["profile"]
        preview = adapter.execute({"command": "rig.fit.preview", "character_id": profile["id"],
            "expected_revision": profile["revision"],
            "expected_scene_token": response["result"]["scene_token"]}, context)
        if not preview["ok"]:
            self.report({"ERROR"}, _error_message(preview))
            return {"CANCELLED"}
        self.preview_json = core.dumps(preview["result"])
        return context.window_manager.invoke_props_dialog(self, width=620)

    def draw(self, context):
        layout = self.layout
        try:
            plan = core.loads(self.preview_json)
        except core.StudioError:
            layout.label(text="Предпросмотр недоступен", icon="ERROR")
            return
        if plan["missing_roles"] or plan["missing_bindings"]:
            layout.label(text="Для подгонки ещё нужны точки и связи", icon="ERROR")
            for role in plan["missing_roles"]:
                layout.label(text="Отметь сустав: " + role)
            if plan["missing_bindings"]:
                layout.label(text="Свяжи слоты: %d" % len(plan["missing_bindings"]))
                for item in plan["missing_bindings"]:
                    layout.label(text=item["role"] + " → " + item["slot"])
        else:
            layout.label(text="15 основных суставов прошли числовые проверки", icon="CHECKMARK")
            layout.label(text="Расчётные точки требуют проверки:")
            for item in plan["estimates"]:
                layout.label(text=item["name"] + " · не проверено")
        layout.label(text="Риг и веса ещё не создавались", icon="INFO")

    def execute(self, context):
        return {"FINISHED"}


class RIGSTUDIO_OT_face_inventory(bpy.types.Operator):
    bl_idname = "rig_studio.face_inventory"
    bl_label = "Исходные формы лица"
    bl_options = {"REGISTER"}
    inventory_json: StringProperty(options={"HIDDEN"})

    def invoke(self, context, event):
        response = adapter.execute({"command": "face.inspect", "character_id": _active(context)}, context)
        if not response["ok"]:
            self.report({"ERROR"}, _error_message(response))
            return {"CANCELLED"}
        self.inventory_json = core.dumps(response["result"])
        _remember_face(context, response["result"])
        return context.window_manager.invoke_props_dialog(self, width=660)

    def draw(self, context):
        report = core.loads(self.inventory_json)
        for source in report["sources"]:
            box = self.layout.box()
            box.label(text=source["name"] + " · " + source["source_uuid"][:8])
            names = report["inventory"][source["source_uuid"]]["shape_keys"]
            for name in names[:24]:
                box.label(text=name + (" · базовая" if name in {"Basis", source.get("basis_key")} else ""))
            if len(names) > 24:
                box.label(text="Ещё форм: %d (доступны в выборе назначения)" % (len(names) - 24))
            if not names:
                box.label(text="Форм пока нет")
        self.layout.label(text="Неназначенных каналов ARKit: %d" % len(report["unmapped_channels"]))
        for conflict in report["conflicts"]:
            self.layout.label(text=_error_message({"error": conflict}), icon="ERROR")
        self.layout.label(text="Риг лица, деформация и экспорт не проверены", icon="INFO")

    def execute(self, context):
        return {"FINISHED"}


class RIGSTUDIO_OT_face_mapping_save(bpy.types.Operator):
    bl_idname = "rig_studio.face_mapping_save"
    bl_label = "Предпросмотр и сохранение карты лица"
    bl_description = "Сохраняет только проверенную карту каналов в профиль"
    bl_options = {"REGISTER", "UNDO"}
    preview_json: StringProperty(options={"HIDDEN"})

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=660)

    def draw(self, context):
        plan = core.loads(self.preview_json)
        self.layout.label(text="Назначенных каналов: %d" % len(plan["mapping"]["channels"]))
        for channel, targets in list(plan["mapping"]["channels"].items())[:14]:
            self.layout.label(text=channel + " → " + ", ".join(row["shape_key_name"] for row in targets))
        if len(plan["mapping"]["channels"]) > 14:
            self.layout.label(text="Полная карта доступна в разделе «Лицо»")
        for row in plan["unsupported"][:5]:
            self.layout.label(text="Неподдерживаемые данные: " + row["path"], icon="ERROR")
        self.layout.label(text="Сохраняются назначения; исходные формы не изменяются")
        self.layout.label(text="Риг лица, деформация и экспорт не проверены", icon="INFO")

    def execute(self, context):
        plan = core.loads(self.preview_json)
        response = adapter.execute({"command": "face.mapping.apply", "character_id": plan["character_id"],
            "expected_revision": plan["profile_revision"], "expected_scene_token": plan["scene_token"],
            "mapping": plan["mapping"], "expected_plan_fingerprint": plan["plan_fingerprint"]}, context)
        if not response["ok"]:
            self.report({"ERROR"}, _error_message(response))
            return {"CANCELLED"}
        _remember_face(context, response["result"]["face"])
        self.report({"INFO"}, "Карта каналов сохранена; риг лица и деформации ещё не проверены")
        return {"FINISHED"}


class RIGSTUDIO_OT_face_mapping(bpy.types.Operator):
    bl_idname = "rig_studio.face_mapping"
    bl_label = "Назначить канал лица"
    bl_description = "Явно выбрать канал, зарегистрированный источник и исходную форму"
    bl_options = {"REGISTER"}
    inventory_json: StringProperty(default="{}", options={"HIDDEN"})
    state_json: StringProperty(options={"HIDDEN"})
    channel: EnumProperty(name="Канал", items=[(name, name, "Канал ARKit")
        for name in face_mapping.ARKIT52_CHANNELS] + [("CUSTOM", "Свой канал", "Явное имя custom:<пространство>:<канал>")])
    custom_channel: StringProperty(name="Свой канал", default="custom:rig_studio:ear_left", maxlen=144)
    source_uuid: EnumProperty(name="Источник", items=_face_sources)
    shape_key_name: EnumProperty(name="Форма", items=_face_keys)
    operation: EnumProperty(name="Действие", items=[
        ("SET", "Назначить", "Заменить все цели выбранного канала"),
        ("ADD", "Добавить цель", "Добавить форму другого источника к этому каналу"),
        ("REMOVE", "Удалить канал", "Удалить назначение канала из карты")])

    def invoke(self, context, event):
        state = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
        inventory = adapter.execute({"command": "face.inspect", "character_id": _active(context)}, context)
        if not state["ok"] or not inventory["ok"]:
            self.report({"ERROR"}, _error_message(state if not state["ok"] else inventory))
            return {"CANCELLED"}
        self.inventory_json = core.dumps(inventory["result"])
        _remember_face(context, inventory["result"])
        self.state_json = core.dumps({"character_id": state["result"]["profile"]["id"],
            "profile_revision": state["result"]["profile"]["revision"],
            "scene_token": state["result"]["scene_token"]})
        sources = inventory["result"]["sources"]
        if sources:
            self.source_uuid = sources[0]["source_uuid"]
        self.shape_key_name = "NONE"
        return context.window_manager.invoke_props_dialog(self, width=660)

    def draw(self, context):
        self.layout.prop(self, "channel")
        if self.channel == "CUSTOM":
            self.layout.prop(self, "custom_channel")
        self.layout.prop(self, "operation")
        if self.operation != "REMOVE":
            self.layout.prop(self, "source_uuid")
            self.layout.prop(self, "shape_key_name")
        self.layout.label(text="Следующий шаг покажет план перед сохранением")

    def execute(self, context):
        state = core.loads(self.state_json)
        inventory = core.loads(self.inventory_json)
        mapping = inventory.get("mapping") or {"schema_version": 1,
            "vocabulary": face_mapping.ARKIT_VOCABULARY, "channels": {}}
        channel = self.custom_channel if self.channel == "CUSTOM" else self.channel
        if self.operation == "REMOVE":
            mapping["channels"].pop(channel, None)
        else:
            if self.shape_key_name == "NONE":
                self.report({"ERROR"}, "Выбери исходную форму")
                return {"CANCELLED"}
            names = _face_key_names(inventory, self.source_uuid)
            index = int(self.shape_key_name.removeprefix("KEY_"))
            if index >= len(names):
                self.report({"ERROR"}, "Выбери форму на текущем источнике")
                return {"CANCELLED"}
            target = {"source_uuid": self.source_uuid, "shape_key_name": names[index]}
            targets = mapping["channels"].get(channel, []) if self.operation == "ADD" else []
            mapping["channels"][channel] = targets + [target]
        preview = adapter.execute({"command": "face.mapping.preview", "character_id": state["character_id"],
            "expected_revision": state["profile_revision"], "expected_scene_token": state["scene_token"],
            "mapping": mapping}, context)
        if not preview["ok"]:
            self.report({"ERROR"}, _error_message(preview))
            return {"CANCELLED"}
        bpy.ops.rig_studio.face_mapping_save("INVOKE_DEFAULT", preview_json=core.dumps(preview["result"]))
        return {"FINISHED"}


class RIGSTUDIO_OT_weights_preview(bpy.types.Operator):
    bl_idname = "rig_studio.weights_preview"
    bl_label = "Проверить план весов тела"
    bl_description = "Явный домен тела по зарегистрированным UUID; источники не изменяются"
    bl_options = {"REGISTER"}
    preview_json: StringProperty(options={"HIDDEN"})

    def invoke(self, context, event):
        response = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
        if not response["ok"] or not response["result"].get("profile"):
            self.report({"ERROR"}, "Выбери профиль персонажа")
            return {"CANCELLED"}
        profile = response["result"]["profile"]
        registered = profile["settings"].get("model", {}).get("source", {}).get("objects", [])
        domains = [{"source_uuid": row["uuid"], "domain": "body", "scope": "OBJECT"}
                   for row in registered if row["role"] == "body"]
        plan = adapter.execute({"command": "weights.preview", "character_id": profile["id"],
            "expected_revision": profile["revision"],
            "expected_scene_token": response["result"]["scene_token"],
            "domains": domains, "top_k": 4}, context)
        if not plan["ok"]:
            self.report({"ERROR"}, _error_message(plan))
            return {"CANCELLED"}
        self.preview_json = core.dumps(plan["result"])
        return context.window_manager.invoke_props_dialog(self, width=620)

    def draw(self, context):
        plan = core.loads(self.preview_json)
        self.layout.label(text="Домен: тело · каждый объект целиком")
        for domain in plan["domains"]:
            self.layout.label(text="UUID: " + domain["source_uuid"])
        self.layout.label(text="Новые копии Object/Mesh/Key, авто-веса, максимум 4 влияния")
        self.layout.label(text="Числовая проверка весов выполняется после привязки")
        self.layout.label(text="Новый план создаёт отдельного кандидата; повтор проверяет прежнего")
        self.layout.label(text="Деформация, анатомия и экспорт ещё не проверены", icon="INFO")

    def execute(self, context):
        return {"FINISHED"}


class RIGSTUDIO_OT_weights_candidate(bpy.types.Operator):
    bl_idname = "rig_studio.weights_candidate"
    bl_label = "Создать копии тела с весами"
    bl_description = "Автоматические веса только на отдельных копиях всех объектов тела"
    bl_options = {"REGISTER", "UNDO"}
    preview_json: StringProperty(options={"HIDDEN"})
    invoke = RIGSTUDIO_OT_weights_preview.invoke
    draw = RIGSTUDIO_OT_weights_preview.draw

    def execute(self, context):
        plan = core.loads(self.preview_json)
        response = adapter.execute({"command": "weights.candidate", "character_id": plan["character_id"],
            "expected_revision": plan["source_revision"], "expected_scene_token": plan["scene_token"],
            "expected_plan_fingerprint": plan["plan_fingerprint"],
            "domains": plan["domains"], "top_k": plan["top_k"]}, context)
        if not response["ok"]:
            self.report({"ERROR"}, _error_message(response))
            return {"CANCELLED"}
        self.report({"INFO"}, "Веса копий проверены численно; деформация ещё не проверена")
        return {"FINISHED"}


class RIGSTUDIO_OT_fit_candidate(bpy.types.Operator):
    bl_idname = "rig_studio.fit_candidate"
    bl_label = "Создать кандидата без весов"
    bl_description = "Изолированный Rigify-кандидат; расчётные точки ещё требуют проверки"
    bl_options = {"REGISTER", "UNDO"}
    preview_json: StringProperty(options={"HIDDEN"})
    invoke = RIGSTUDIO_OT_fit_preview.invoke

    def draw(self, context):
        RIGSTUDIO_OT_fit_preview.draw(self, context)
        self.layout.label(text="Будут созданы метариг и риг без привязки кожи")
        self.layout.label(text="Анатомия, деформация и веса не проверены")

    def execute(self, context):
        plan = core.loads(self.preview_json)
        response = adapter.execute({"command": "rig.fit.candidate",
            "character_id": plan["character_id"],
            "expected_revision": plan["profile_revision"],
            "expected_scene_token": plan["scene_token"],
            "expected_plan_fingerprint": plan["plan_fingerprint"]}, context)
        if not response["ok"]:
            self.report({"ERROR"}, _error_message(response))
            return {"CANCELLED"}
        self.report({"INFO"}, "Кандидат без весов: " + response["result"]["rig"])
        return {"FINISHED"}


def _selected_meshes(self, context):
    objects = [obj for obj in context.selected_objects if obj.type == "MESH"]
    _selected_meshes.items = [(obj.name, obj.name, "Измерять по этой сетке", "MESH_DATA", index)
                              for index, obj in enumerate(objects)]
    return _selected_meshes.items


def _selection_snapshot(context):
    inspected = adapter.execute({"command": "model.inspect"}, context)
    if not inspected["ok"]:
        return None, _error_message(inspected)
    rows = {item["name"]: item for item in inspected["result"]["selected"]}
    if len(rows) != len(context.selected_objects):
        return None, "Выделение модели неоднозначно"
    entries = []
    for obj in context.selected_objects:
        row = rows[obj.name]
        if not row["eligible"]:
            return None, "%s: %s" % (obj.name, row.get("reason") or "сетка недоступна")
        entries.append({"pointer": obj.as_pointer(), "name": obj.name, "uuid": row.get("uuid"),
                        "topology_hash": row["topology_hash"],
                        "positions_hash": row["positions_hash"], "matrix_hash": row["matrix_hash"]})
    return core.dumps(sorted(entries, key=lambda item: item["pointer"])), None


class RIGSTUDIO_OT_model(bpy.types.Operator):
    bl_idname = "rig_studio.model"
    bl_label = "Модель Rig Studio"
    bl_options = {"REGISTER", "UNDO"}
    action: EnumProperty(items=[("REGISTER", "Зарегистрировать", "Выбрать тело"),
                                ("REFRESH", "Обновить измерение", "Пересчитать источник"),
                                ("HEIGHT", "Целевой рост", "Задать целевой рост без изменения модели")])
    body_name: EnumProperty(name="Тело", items=_selected_meshes)
    target_height_cm: FloatProperty(name="Целевой рост, см (0 = не задан)", min=0,
                                    max=100000, precision=1)
    character_id: StringProperty(options={"HIDDEN"})
    expected_revision: StringProperty(options={"HIDDEN"})
    expected_scene_token: StringProperty(options={"HIDDEN"})
    selection_snapshot: StringProperty(options={"HIDDEN"})

    def invoke(self, context, event):
        response = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
        if not response["ok"]:
            self.report({"ERROR"}, _error_message(response))
            return {"CANCELLED"}
        profile = response["result"].get("profile")
        if not profile:
            self.report({"ERROR"}, "Выбери профиль персонажа")
            return {"CANCELLED"}
        self.character_id = profile["id"]
        self.expected_revision = str(profile["revision"])
        self.expected_scene_token = response["result"]["scene_token"]
        current = profile["settings"].get("model")
        self.target_height_cm = (current["target_height_m"] or 0) * 100 if current else 0
        if self.action == "REGISTER":
            meshes = [obj for obj in context.selected_objects if obj.type == "MESH"]
            if len(meshes) != len(context.selected_objects) or not meshes:
                self.report({"ERROR"}, "Выдели сетку тела и при необходимости другие сетки")
                return {"CANCELLED"}
            active = context.view_layer.objects.active
            self.body_name = active.name if active in meshes else meshes[0].name
            snapshot, failure = _selection_snapshot(context)
            if failure:
                self.report({"ERROR"}, failure)
                return {"CANCELLED"}
            self.selection_snapshot = snapshot
        if self.action == "REFRESH":
            return self.execute(context)
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        if self.action == "REGISTER":
            self.layout.prop(self, "body_name")
            self.layout.label(text="Остальные выделенные сетки: другие")
        self.layout.prop(self, "target_height_cm")
        self.layout.label(text="Исходник сохранится; изменится видимая рабочая копия")

    def execute(self, context):
        try:
            revision = int(self.expected_revision)
        except ValueError:
            self.report({"ERROR"}, "Неверная ревизия профиля")
            return {"CANCELLED"}
        base = {"character_id": self.character_id, "expected_revision": revision,
                "expected_scene_token": self.expected_scene_token}
        if self.action == "REGISTER":
            snapshot, failure = _selection_snapshot(context)
            if failure or snapshot != self.selection_snapshot:
                self.report({"ERROR"}, failure or "Выделение или геометрия изменились; открой диалог заново")
                return {"CANCELLED"}
            roles = [{"name": obj.name, "role": "body" if obj.name == self.body_name else "other"}
                     for obj in context.selected_objects]
            command = dict(base, command="model.register", roles=roles,
                           target_height_m=self.target_height_cm / 100 if self.target_height_cm else None)
        elif self.action == "REFRESH":
            command = dict(base, command="model.refresh")
        else:
            command = dict(base, command="model.set_height",
                           target_height_m=self.target_height_cm / 100 if self.target_height_cm else None)
        return _run(self, command, context)


class RIGSTUDIO_OT_workspace(bpy.types.Operator):
    bl_idname = "rig_studio.open_workspace"
    bl_label = "Открыть Rig Studio"
    bl_description = "Открыть рабочее пространство с четырьмя видами той же сцены"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        command = {"command": "workspace.open"}
        if _active(context):
            command["character_id"] = _active(context)
        return _run(self, command, context)


class RIGSTUDIO_OT_action(bpy.types.Operator):
    bl_idname = "rig_studio.action"
    bl_label = "Действие Rig Studio"
    bl_description = "Изменить выбранный профиль или запустить диагностическую проверку"
    bl_options = {"REGISTER", "UNDO"}
    action: EnumProperty(items=[("RENAME", "Переименовать", "Задать и сохранить новое имя профиля"),
                                ("RESTORE", "Восстановить", "Откатить последнее изменение профиля"),
                                ("PROBE", "Диагностика Rigify", "Проверить сборку Rigify без привязки к модели"),
                                ("TARGET", "Сохранить цель", "Задать и сохранить цель профиля")])
    name: StringProperty(name="Имя персонажа", description="Сохранённое имя выбранного профиля", maxlen=128)
    export_target: EnumProperty(name="Цель", description="Цель выбранного профиля; экспортёр пока недоступен", items=[
        ("unity", "Unity", "Настройка будущего экспорта"),
        ("unreal", "Unreal Engine", "Настройка будущего экспорта"),
        ("godot", "Godot", "Настройка будущего экспорта"),
        ("threejs", "Three.js", "Настройка будущего экспорта"),
        ("custom", "Своя", "Пользовательский договор экспорта")], default="unity")
    character_id: StringProperty(name="ID профиля", options={"HIDDEN"})
    expected_revision: StringProperty(name="Ревизия профиля", options={"HIDDEN"})
    expected_scene_token: StringProperty(name="Токен сцены", options={"HIDDEN"})

    def invoke(self, context, event):
        if self.action in {"RENAME", "TARGET"}:
            response = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
            if not response["ok"] or not response["result"].get("profile"):
                self.report({"ERROR"}, "Выбери существующего персонажа")
                return {"CANCELLED"}
            profile = response["result"]["profile"]
            self.character_id = profile["id"]
            self.expected_revision = str(profile["revision"])
            self.expected_scene_token = response["result"]["scene_token"]
            self.name = profile["name"]
            self.export_target = profile["export_target"]
            return context.window_manager.invoke_props_dialog(self)
        return self.execute(context)

    def draw(self, context):
        if self.action == "RENAME":
            self.layout.prop(self, "name")
        elif self.action == "TARGET":
            self.layout.prop(self, "export_target")

    @classmethod
    def description(cls, context, properties):
        return {
            "RENAME": "Открыть диалог с текущим именем и сохранить новое после подтверждения",
            "RESTORE": "Восстановить предыдущую версию данных выбранного профиля",
            "PROBE": "Создаёт тестовый скелет без привязки к модели и не изменяет профиль",
            "TARGET": "Открыть диалог с сохранённой целью и сохранить выбор после подтверждения",
        }.get(properties.action, cls.bl_description)

    def execute(self, context):
        if self.action in {"RENAME", "TARGET"} and self.character_id and self.expected_revision:
            character_id = self.character_id
            try:
                expected_revision = int(self.expected_revision)
            except (TypeError, ValueError):
                self.report({"ERROR"}, "Не удалось прочитать ревизию профиля")
                return {"CANCELLED"}
        else:
            response = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
            if not response["ok"] or not response["result"].get("profile"):
                self.report({"ERROR"}, "Выбери существующего персонажа")
                return {"CANCELLED"}
            profile = response["result"]["profile"]
            character_id = profile["id"]
            expected_revision = profile["revision"]
            self.expected_scene_token = response["result"]["scene_token"]
        command = {"character_id": character_id, "expected_revision": expected_revision,
                   "expected_scene_token": self.expected_scene_token}
        if self.action == "RENAME":
            command.update(command="profile.update", patch={"name": self.name})
        elif self.action == "TARGET":
            command.update(command="profile.update", patch={"export_target": self.export_target})
        else:
            command["command"] = "profile.restore" if self.action == "RESTORE" else "rig.build_probe"
        return _run(self, command, context)


class RIGSTUDIO_OT_import(bpy.types.Operator, ImportHelper):
    bl_idname = "rig_studio.import_json"
    bl_label = "Импорт JSON"
    bl_description = "Импортировать проверенный профиль из JSON в сцену"
    bl_options = {"REGISTER", "UNDO"}
    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    def execute(self, context):
        try:
            if os.path.getsize(self.filepath) > core.MAX_JSON_BYTES:
                core.fail("payload_limit", "Файл превышает 1 MiB")
            with open(self.filepath, "r", encoding="utf-8") as file:
                text = file.read(core.MAX_JSON_BYTES + 1)
            profile = core.loads(text)
            core.validate_profile(profile)
            read = adapter.execute({"command": "profile.read"}, context)
            if not read["ok"]:
                self.report({"ERROR"}, _error_message(read))
                return {"CANCELLED"}
            command = {"command": "profile.import", "profile_json": text,
                       "expected_scene_token": read["result"]["scene_token"]}
            store = core.read_store(getattr(context.scene, adapter.STORE_PROPERTY))
            if profile["id"] in store["characters"]:
                command["expected_revision"] = store["characters"][profile["id"]]["revision"]
            return _run(self, command, context)
        except (OSError, UnicodeError, core.StudioError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class RIGSTUDIO_OT_export(bpy.types.Operator, ExportHelper):
    bl_idname = "rig_studio.export_json"
    bl_label = "Экспорт JSON"
    bl_description = "Сохранить выбранный профиль в JSON-файл"
    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    def execute(self, context):
        result = adapter.execute({"command": "profile.export", "character_id": _active(context)}, context)
        if not result["ok"]:
            self.report({"ERROR"}, _error_message(result))
            return {"CANCELLED"}
        try:
            with open(self.filepath, "w", encoding="utf-8", newline="\n") as file:
                file.write(result["result"]["profile_json"] + "\n")
        except OSError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class RIGSTUDIO_OT_capture_views(bpy.types.Operator):
    """Save the visible Blender window containing Rig Studio's four views."""
    bl_idname = "rig_studio.capture_views"
    bl_label = "Снимок четырёх видов"
    bl_description = "Сохранить снимок окна Blender с четырьмя видами Rig Studio во временный каталог"

    def execute(self, context):
        from .window import runtime_id
        if context.window is None or context.area is None or context.area.type != "VIEW_3D":
            self.report({"ERROR"}, "Открой Rig Studio в окне Blender")
            return {"CANCELLED"}
        if len(context.area.spaces.active.region_quadviews) != 4:
            self.report({"ERROR"}, "Для снимка четырёх видов сначала открой Rig Studio")
            return {"CANCELLED"}
        path = os.path.join(bpy.app.tempdir or tempfile.gettempdir(),
                            "rig_studio_four_views_%s.png" % uuid.uuid4().hex)
        result = adapter.execute({"command": "view.capture", "kind": "ui_window",
                                  "window_id": runtime_id(context.window),
                                  "path": path}, context)
        if not result["ok"]:
            self.report({"ERROR"}, result["error"]["message"])
            return {"CANCELLED"}
        self.report({"INFO"}, "Снимок четырёх видов: " + path)
        return {"FINISHED"}


class RIGSTUDIO_OT_restore_window(bpy.types.Operator):
    bl_idname = "rig_studio.restore_window"
    bl_label = "Показать окно Blender"
    bl_description = "Восстановить и вывести вперёд единственное окно этого процесса Blender"
    hwnd: StringProperty(name="HWND", default="", options={"HIDDEN"})

    def execute(self, context):
        command = {"command": "window.restore"}
        if self.hwnd:
            command["hwnd"] = self.hwnd
        result = adapter.execute(command, context)
        if not result["ok"]:
            self.report({"ERROR"}, result["error"]["message"])
            return {"CANCELLED"}
        if not result["result"]["restore_succeeded"]:
            self.report({"ERROR"}, "Windows не восстановила окно Blender")
            return {"CANCELLED"}
        if not result["result"]["foreground"]:
            self.report({"WARNING"}, "Окно Blender восстановлено, но Windows не вывела его на передний план")
            return {"FINISHED"}
        self.report({"INFO"}, "Окно Blender восстановлено")
        return {"FINISHED"}


class RIGSTUDIO_PT_main(bpy.types.Panel):
    bl_label = "Rig Studio"
    bl_idname = "RIGSTUDIO_PT_main"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Rig Studio"

    def draw(self, context):
        layout = self.layout
        layout.label(text="Шаг 1 · Модель", icon="ARMATURE_DATA")
        layout.operator("rig_studio.open_workspace", text="Открыть Rig Studio", icon="WORKSPACE")
        layout.prop(context.scene, "rig_studio_active_character", text="")
        layout.operator("rig_studio.create", text="Создать профиль", icon="ADD")
        result = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
        if result["ok"] and result["result"].get("profile"):
            profile = result["result"]["profile"]
            layout.label(text="Профиль создан", icon="CHECKMARK")
            layout.label(text=profile["name"])
            layout.label(text="Для: " + _TARGET_LABELS.get(profile["export_target"], "Своя"))
            model = profile["settings"].get("model")
            if model:
                layout.label(text="Измерено: %.3f м" % model["height"]["measured_m"])
                target = model["target_height_m"]
                layout.label(text="Цель: %.3f м" % target if target else "Цель: не задана")
                layout.label(text="Тело: %d, другие: %d" % (
                    sum(item["role"] == "body" for item in model["source"]["objects"]),
                    sum(item["role"] == "other" for item in model["source"]["objects"])))
                layout.operator("rig_studio.model", text="Обновить измерение", icon="FILE_REFRESH").action = "REFRESH"
                layout.operator("rig_studio.model", text="Целевой рост", icon="DRIVER_DISTANCE").action = "HEIGHT"
            else:
                layout.label(text="Выдели тело; оно станет основой измерения")
            layout.operator("rig_studio.model", text="Выбрать выделенную модель",
                            icon="OUTLINER_OB_MESH").action = "REGISTER"
            landmark_ui.draw_panel(layout, context, profile)
            for section in extensions.panel_sections():
                try:
                    section.draw_fn(layout, context, profile)
                except Exception as exc:
                    layout.label(text=section.section_id + ": " + str(exc)[:80], icon="ERROR")
        else:
            layout.label(text="Профиль не выбран")
            layout.label(text="Создай профиль, чтобы продолжить")


class RIGSTUDIO_PT_construction(bpy.types.Panel):
    bl_label = "Шаг 3 · Конструкция"
    bl_idname = "RIGSTUDIO_PT_construction"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Rig Studio"
    bl_parent_id = "RIGSTUDIO_PT_main"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        response = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
        if not response["ok"] or not response["result"].get("profile"):
            layout.label(text="Сначала выбери профиль персонажа")
            return
        profile = response["result"]["profile"]
        report = modules.inspect(profile)
        if not profile["modules"]:
            layout.label(text="Выбери основу будущего рига")
            layout.operator("rig_studio.template", text="Создать схему", icon="OUTLINER_OB_ARMATURE")
            layout.label(text="Создаётся дерево, без костей и весов", icon="INFO")
            return
        layout.label(text="Модули: %d" % report["typed_count"])
        if report["legacy_count"]:
            layout.label(text="Старый формат: %d" % report["legacy_count"], icon="ERROR")
        if report["unsupported"]:
            layout.label(text="Неподдерживаемых: %d" % len(report["unsupported"]), icon="ERROR")
        layout.label(text="Суставов для привязки: %d" % len(report["missing_landmarks"]))
        layout.operator("rig_studio.auto_bind", text="Связать известные суставы", icon="LINKED")
        layout.operator("rig_studio.fit_preview", text="Проверить подгонку", icon="VIEWZOOM")
        layout.operator("rig_studio.fit_candidate", text="Создать кандидата без весов", icon="ARMATURE_DATA")
        layout.operator("rig_studio.weights_preview", text="Проверить план весов тела", icon="VIEWZOOM")
        layout.operator("rig_studio.weights_candidate", text="Создать копии тела с весами", icon="MOD_ARMATURE")
        if report["unmanaged_landmarks"]:
            layout.label(text="Чужих точек: %d" % len(report["unmanaged_landmarks"]), icon="ERROR")
        if report["role_conflicts"] or report["duplicate_slots"]:
            layout.label(text="Проверь привязки суставов", icon="ERROR")
        tree = layout.box()
        for row in report["tree"]:
            line = tree.row(align=True)
            line.label(text=("· " * min(row["depth"], 4)) + row["name"])
            module = profile["modules"][row["id"]]
            spec = modules.SPECS.get(module.get("module_type"))
            if spec and spec[2]:
                line.operator("rig_studio.bind_joint", text="Связать", icon="BONE_DATA").module_id = row["id"]
                if module["landmark_refs"]:
                    line.operator("rig_studio.unbind_joint", text="Снять связь", icon="UNLINKED").module_id = row["id"]
        layout.label(text="Кандидаты требуют проверки деформации и экспорта", icon="INFO")


class RIGSTUDIO_PT_face(bpy.types.Panel):
    bl_label = "Лицо"
    bl_idname = "RIGSTUDIO_PT_face"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Rig Studio"
    bl_parent_id = "RIGSTUDIO_PT_main"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        character_id = _active(context)
        response = adapter.execute({"command": "profile.read", "character_id": character_id}, context)
        if not response["ok"]:
            self.layout.label(text=_error_message(response), icon="INFO")
            return
        self.layout.operator("rig_studio.face_inventory", text="Обновить формы и карту", icon="FILE_REFRESH")
        self.layout.operator("rig_studio.face_mapping", text="Изменить назначения каналов", icon="LINKED")
        report = _FACE_SNAPSHOTS.get((context.scene.as_pointer(), character_id))
        if report is None or report["profile_revision"] != response["result"]["profile"]["revision"]:
            self.layout.label(text="Обнови данные лица для просмотра источников и назначений")
            return
        self.layout.label(text="Результат последней явной проверки", icon="INFO")
        for row in report["sources"]:
            names = report["inventory"][row["source_uuid"]]["shape_keys"]
            self.layout.label(text=row["name"] + " · форм: %d" % len(_face_key_names(report, row["source_uuid"])))
        if report["mapping_present"]:
            self.layout.label(text="Карта прошла последнюю проверку" if report["mapping_valid"] else "Карта требует проверки",
                              icon="CHECKMARK" if report["mapping_valid"] else "ERROR")
        else:
            self.layout.label(text="Карта каналов ещё не сохранена")
        self.layout.label(text="Назначено: %d · не назначено ARKit: %d" % (
            report["mapped_channel_count"], len(report["unmapped_channels"])))
        for conflict in report["conflicts"]:
            self.layout.label(text=_error_message({"error": conflict}), icon="ERROR")
        for channel, targets in (report.get("mapping") or {}).get("channels", {}).items():
            self.layout.label(text=channel + " → " + ", ".join(row["shape_key_name"] for row in targets))
        self.layout.label(text="Риг лица и деформации ещё не проверены", icon="INFO")


class RIGSTUDIO_PT_landmark_advanced(bpy.types.Panel):
    bl_label = "Суставы · Дополнительно"
    bl_idname = "RIGSTUDIO_PT_landmark_advanced"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Rig Studio"
    bl_parent_id = "RIGSTUDIO_PT_main"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        response = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
        if response["ok"] and response["result"].get("profile"):
            landmark_ui.draw_advanced(self.layout, context, response["result"]["profile"])
        else:
            self.layout.label(text="Выбери профиль персонажа")


class RIGSTUDIO_PT_additional(bpy.types.Panel):
    bl_label = "Дополнительно"
    bl_idname = "RIGSTUDIO_PT_additional"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Rig Studio"
    bl_parent_id = "RIGSTUDIO_PT_main"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        result = adapter.execute({"command": "profile.read", "character_id": _active(context)}, context)
        if result["ok"] and result["result"].get("profile"):
            profile = result["result"]["profile"]
            layout.label(text="Схема: %d" % profile["schema_version"])
            layout.label(text="Ревизия: %d" % profile["revision"])
            layout.label(text="ID: " + profile["id"][:8])
            layout.label(text="Для: " + _TARGET_LABELS.get(profile["export_target"], "Своя"))
            target = layout.operator("rig_studio.action", text="Изменить цель", icon="FILE_REFRESH")
            target.action = "TARGET"
            rename = layout.operator("rig_studio.action", text="Переименовать", icon="GREASEPENCIL")
            rename.action = "RENAME"
            restore = layout.row()
            restore.enabled = result["result"]["can_restore"]
            restore.operator("rig_studio.action", text="Откатить профиль", icon="LOOP_BACK").action = "RESTORE"
            layout.operator("rig_studio.export_json", text="Экспорт JSON", icon="EXPORT")
            probe = layout.operator("rig_studio.action", text="Проверить Rigify", icon="CHECKMARK")
            probe.action = "PROBE"
            layout.label(text="Создаёт тестовый скелет")
            layout.label(text="Не привязывает модель")
        else:
            layout.label(text="Выбери профиль или импортируй JSON")
        layout.operator("rig_studio.import_json", text="Импорт JSON", icon="IMPORT")
        layout.operator("rig_studio.capture_views", text="Снимок четырёх видов", icon="RENDER_STILL")


class RIGSTUDIO_PT_compatibility(bpy.types.Panel):
    bl_label = "Совместимость"
    bl_idname = "RIGSTUDIO_PT_compatibility"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Rig Studio"
    bl_parent_id = "RIGSTUDIO_PT_main"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        response = adapter.execute({"command": "capabilities"}, context)
        if not response["ok"]:
            layout.label(text="Статусы компонентов недоступны")
            return
        for key, title in (("rigify", "Rigify"), ("faceit", "Faceit")):
            cap = response["result"][key]
            box = layout.box()
            box.label(text=title)
            if not cap["detected"]:
                status = "Не установлен"
            elif not cap["enabled"]:
                status = "Выключен"
            elif cap["usable"]:
                status = "Готов к работе"
            elif key == "faceit":
                status = "Пока не поддерживается"
            else:
                status = "Требуется проверка"
            box.label(text=status)
            if key == "faceit" and not cap["usable"]:
                box.label(text="Адаптер Faceit в разработке", icon="INFO")


CLASSES = (RIGSTUDIO_OT_command, RIGSTUDIO_OT_create, RIGSTUDIO_OT_template,
           RIGSTUDIO_OT_bind_joint, RIGSTUDIO_OT_unbind_joint, RIGSTUDIO_OT_auto_bind, RIGSTUDIO_OT_fit_preview,
           RIGSTUDIO_OT_fit_candidate,
           RIGSTUDIO_OT_weights_preview, RIGSTUDIO_OT_weights_candidate,
           RIGSTUDIO_OT_face_inventory, RIGSTUDIO_OT_face_mapping_save, RIGSTUDIO_OT_face_mapping,
           RIGSTUDIO_OT_model,
           RIGSTUDIO_OT_workspace, RIGSTUDIO_OT_action,
           RIGSTUDIO_OT_import, RIGSTUDIO_OT_export, RIGSTUDIO_OT_capture_views,
           RIGSTUDIO_OT_restore_window, RIGSTUDIO_PT_main, RIGSTUDIO_PT_construction,
           RIGSTUDIO_PT_face,
           RIGSTUDIO_PT_landmark_advanced, RIGSTUDIO_PT_additional, RIGSTUDIO_PT_compatibility)


def register():
    landmark_ui.register()
    for cls in CLASSES:
        if not cls.is_registered:
            bpy.utils.register_class(cls)
    if not hasattr(bpy.types.Scene, adapter.STORE_PROPERTY):
        setattr(bpy.types.Scene, adapter.STORE_PROPERTY, StringProperty(name="Rig Studio profiles", default=""))
    if not hasattr(bpy.types.Scene, "rig_studio_active_character"):
        bpy.types.Scene.rig_studio_active_character = EnumProperty(name="Профиль персонажа",
                                                                 description="Выбери активный профиль персонажа",
                                                                 items=_characters,
                                                                 get=_get_character, set=_set_character)
    if not hasattr(bpy.types.Scene, "rig_studio_active_id"):
        bpy.types.Scene.rig_studio_active_id = StringProperty(name="UUID выбранного персонажа", default="")
    if not hasattr(bpy.types.Scene, "rig_studio_name"):
        bpy.types.Scene.rig_studio_name = StringProperty(name="Имя персонажа", default="Персонаж", maxlen=128)
    if not hasattr(bpy.types.Scene, "rig_studio_export_target"):
        bpy.types.Scene.rig_studio_export_target = EnumProperty(name="Цель", items=[
            ("unity", "Unity", "Настройка будущего экспорта"), ("unreal", "Unreal Engine", "Настройка будущего экспорта"),
            ("godot", "Godot", "Настройка будущего экспорта"), ("threejs", "Three.js", "Настройка будущего экспорта"),
            ("custom", "Своя", "Пользовательский договор экспорта")], default="unity")
    for handlers in (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post,
                     bpy.app.handlers.load_post):
        if adapter.invalidate_scene_sessions not in handlers:
            handlers.append(adapter.invalidate_scene_sessions)


def unregister():
    landmark_ui.unregister()
    for handlers in (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post,
                     bpy.app.handlers.load_post):
        if adapter.invalidate_scene_sessions in handlers:
            handlers.remove(adapter.invalidate_scene_sessions)
    adapter.invalidate_scene_sessions()
    for name in ("rig_studio_name", "rig_studio_active_character", "rig_studio_active_id",
                 "rig_studio_export_target", adapter.STORE_PROPERTY):
        if hasattr(bpy.types.Scene, name):
            delattr(bpy.types.Scene, name)
    for cls in reversed(CLASSES):
        if cls.is_registered:
            bpy.utils.unregister_class(cls)
    # Drop the pointer pool only after Blender no longer has the RNA property.
    _CHARACTER_ENUM_STRINGS.clear()
    _BIND_ENUM_STRINGS.clear()
    _BIND_ENUM_CACHE.clear()
    _FACE_ENUM_STRINGS.clear()
    _FACE_ENUM_CACHE.clear()
    _FACE_SNAPSHOTS.clear()
    _characters.signature = None
    _characters.items = ()
