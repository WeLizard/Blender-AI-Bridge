"""Small Russian N-panel; every visible action uses the shared command API."""
import os
import tempfile
import uuid
import bpy
from bpy.props import StringProperty, EnumProperty, FloatProperty
from bpy_extras.io_utils import ImportHelper, ExportHelper
from . import core, adapter

_TARGET_LABELS = {"unity": "Unity", "unreal": "Unreal Engine", "godot": "Godot",
                  "threejs": "Three.js", "custom": "Своя"}


def _characters(self, context):
    try:
        store = core.read_store(getattr(self, adapter.STORE_PROPERTY, ""))
        items = [(p["id"], p["name"], "Ревизия " + str(p["revision"]), "NONE", i)
                 for i, p in enumerate(store["characters"].values(), 1)]
    except core.StudioError:
        items = []
    # Blender's dynamic enum strings need persistent references.
    _characters.items = [("NONE", "Не выбран", "Создай, выбери или импортируй профиль", "NONE", 0)] + items
    return _characters.items


def _get_character(self):
    for item in _characters(self, None):
        if item[0] == self.rig_studio_active_id:
            return item[4]
    return 0


def _set_character(self, value):
    self.rig_studio_active_id = next((item[0] for item in _characters(self, None)
                                     if item[4] == value and item[0] != "NONE"), "")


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
                "build_failed": "Rigify не завершил диагностическую сборку"}
    messages.update({"source_invalid": "Модель не подходит: " + response["error"]["message"],
                     "source_missing": "Исходная модель отсутствует в сцене",
                     "stale_source": "Геометрия, положение или единицы изменились: обнови модель",
                     "stale_session": "Сцена изменилась или был откат: перечитай профиль"})
    return messages.get(code, "Операция Rig Studio не выполнена: " + code)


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
    operator.report({"INFO"}, "Rig Studio: операция выполнена")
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

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        return _run(self, {"command": "profile.create", "name": self.name,
                           "export_target": self.export_target}, context)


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
    target_height_m: FloatProperty(name="Целевой рост, м (0 = не задан)", min=0, max=1000, precision=3)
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
        self.target_height_m = current["target_height_m"] or 0 if current else 0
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
        self.layout.prop(self, "target_height_m")
        self.layout.label(text="Исходная геометрия не масштабируется")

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
                           target_height_m=self.target_height_m or None)
        elif self.action == "REFRESH":
            command = dict(base, command="model.refresh")
        else:
            read = adapter.execute({"command": "profile.read", "character_id": self.character_id}, context)
            if not read["ok"]:
                self.report({"ERROR"}, _error_message(read))
                return {"CANCELLED"}
            profile = read["result"]["profile"]
            current = profile["settings"].get("model")
            if current is None:
                self.report({"ERROR"}, "Сначала зарегистрируй модель")
                return {"CANCELLED"}
            current = dict(current, target_height_m=self.target_height_m or None)
            settings = dict(profile["settings"], model=current)
            command = dict(base, command="profile.update", patch={"settings": settings})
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
            command = {"command": "profile.import", "profile_json": text}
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
        layout.operator("rig_studio.capture_views", text="Снимок четырёх видов", icon="RENDER_STILL")
        layout.operator("rig_studio.restore_window", text="Показать окно Blender")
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
            layout.operator("rig_studio.model", text="Зарегистрировать выделенную модель",
                            icon="OUTLINER_OB_MESH").action = "REGISTER"
            layout.label(text="Шаг 2 · Точки — в разработке", icon="INFO")
        else:
            layout.label(text="Профиль не выбран")
            layout.label(text="Создай профиль, чтобы продолжить")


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


CLASSES = (RIGSTUDIO_OT_command, RIGSTUDIO_OT_create, RIGSTUDIO_OT_model,
           RIGSTUDIO_OT_workspace, RIGSTUDIO_OT_action,
           RIGSTUDIO_OT_import, RIGSTUDIO_OT_export, RIGSTUDIO_OT_capture_views,
           RIGSTUDIO_OT_restore_window, RIGSTUDIO_PT_main,
           RIGSTUDIO_PT_additional, RIGSTUDIO_PT_compatibility)


def register():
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
