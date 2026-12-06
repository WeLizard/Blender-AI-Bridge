# Журнал ошибок, замеченных в работе

Сюда агент записывает каждую замеченную ошибку сразу, как увидел. Формат записи: дата, источник, что вызвали, что вернулось, причина (подтверждена или нет), что сделать.

Источник важен: ошибки моста (`blender_bridge`, этот репозиторий) отделены от ошибок других инструментов, чтобы не искать в аддоне чужие дефекты.

---

## Ошибки моста (`blender_bridge`)

### B-001. `inspect_uv_metrics` падает с IndexError, если объект в Edit Mode
- **Дата:** 2026-11-06, около 22:05.
- **Вызов:** `inspect_uv_metrics(object_id="Neiri_Body")`, пока владелец держал `Neiri_Body` в Edit Mode.
- **Ответ:** `tool_failed`, `IndexError: bpy_prop_collection[index]: index 0 out of range, size 0`.
- **Где:** `addon/blender_ai_bridge/tools/uv_metrics.py`, строка 104 в `_triangles` (`layer.data[loop_index].uv`), вызов со строки 161.
- **Причина (подтверждена трассировкой):** в Edit Mode у слоя UV в `mesh.uv_layers[...].data` нет данных (они в bmesh), коллекция пустая.
- **Что сделать:** перед чтением проверить, что объект в Object Mode, и если нет, вернуть понятную ошибку («объект в Edit Mode, выйдите из него»), а не трассировку. Проверить те же места в `uv_overlap.py`, `mesh_inspect.py`, `inspection.py`: у них вероятен тот же дефект (не проверялось).
- **Статус:** исправлено 2026-11-20: `inspect_uv_metrics`, `inspect_uv_overlap`, `inspect_uv_map` и `inspect_mesh_seams` в Edit Mode возвращают `CAPABILITY_UNAVAILABLE` (`_authored_uv_edit_mode_error`), проверка в `tests/uv_metrics_blender.py`.

### B-002. `LEASE_REQUIRED` без подсказки, что делать
- **Дата:** 2026-11-06, около 22:15.
- **Вызов:** `viewport_frame(max_width=1100)`.
- **Ответ:** `Error: LEASE_REQUIRED`, больше ничего.
- **Где:** `authority_guard.py:11`, `write_leases.py:95` (`raise ValueError('LEASE_REQUIRED')`).
- **Причина:** поведение задумано (документ `proposals/2026-11-04_AGENT_SLOTS_RU.md`: мутирующие инструменты без аренды получают `LEASE_REQUIRED`). Неподтверждено: считается ли `viewport_frame` мутирующим. По описанию это снимок вьюпорта, и требовать для него аренду записи странно.
- **Что сделать:** (1) в тексте ошибки назвать следующий шаг: «вызовите `observe_write_context`, затем `write_lease_acquire(scene_id, expected_revision)`»; (2) проверить в `effect_manifest`, должен ли `viewport_frame` требовать аренду.
- **Статус:** (1) исправлено 2026-11-20: прокси добавляет к `LEASE_REQUIRED` подсказку `observe_write_context` → `write_lease_acquire` (`tests/test_s3_authority.py`). (2) `viewport_frame` по-прежнему требует аренду: он меняет вид окна (`transient_live_write`), это задумано.
- **Возврат 2026-12-06 (0.4.102):** подсказка жила только в `error.data.hint`, а клиент Qoder показывает лишь `error.message` — агент снова получает голое `LEASE_REQUIRED`. Теперь короткий следующий шаг дублируется в `message` (`LEASE_REQUIRED: call observe_write_context, then write_lease_acquire(...); reads need execute_bpy_script(read_only=true)`), длинный `data.hint` сохранён. Проверка усилена в `tests/test_s3_authority.py`: 36 тестов пройдены.

---

## Ошибки не моста (для сведения, чтобы не путать)

### X-001. Старый MCP `blender` отвергает вывод со значением `-0.0`
- **Дата:** повторялось с 2026-11-06, около 22:10, всего 7 раз за сессию.
- **Источник:** расширение `bl_ext.user_default.mcp` (127.0.0.1:9876), инструмент `execute_blender_code`. Не мост.
- **Ответ:** `tool "mcp__blender__execute_blender_code" returned invalid output: value is not lossless JSON`. Сам скрипт при этом выполняется до конца, меняется только ответ.
- **Причина (подтверждена):** `result = {"a": -0.0}` воспроизводит ошибку. `NaN` проходит, `float(np.float32(0.25))` проходит. Отрицательный ноль возникает при `round(x, 3)` для малых отрицательных чисел и в UV/координатах (например, `-0.000` в UV зубов после `smart_project`).
- **Обход:** возвращать числа строками (`"%.3f" % x`) или прибавлять `+ 0.0` (`-0.0 + 0.0 == 0.0`) перед записью в `result`.
- **Статус:** обход применяется, сам инструмент не чинился.

### X-002. `execute_blender_code`: `result` должен быть dict
- **Дата:** 2026-11-06, около 22:40.
- **Ответ:** `The result variable must be a dict, not str`.
- **Причина:** требование инструмента. Не дефект.

### X-003. `execute_blender_code_for_cli` по таймауту на копиях `.blend` 64 и 135 МБ
- **Дата:** 2026-11-06, около 22:25, три вызова подряд (`Neiri_before_head_bind.blend`, `Neiri_before_body_v3.blend`, `Neiri_before_apply_transforms.blend`).
- **Ответ:** `Request timed out`.
- **Причина (не подтверждена):** фоновый Blender загружает файл с 95 ключами формы и 42 включёнными аддонами; два вызова запускались параллельно. Зависших процессов `blender.exe` после этого не осталось (проверено: один процесс, интерактивный).
- **Что сделать при повторении:** один файл за раз, `--factory-startup`.
- **Статус:** открыто, причина не измерена.

### X-004. Рендер в сцене Нейри молча отменяется при включённых компоситинге и секвенсоре
- **Дата:** 2026-11-07, около 00:50.
- **Источник:** сцена NEIRI_CLEAN_WIP, не мост. py.ops.render.render(write_still=True) возвращает FINISHED, но «Render Result» размером 0×0 и файл не пишется. Никакого текста ошибки.
- **Причина (подтверждена):** с ender.use_compositing = False и ender.use_sequencer = False рендер идёт и пишет файл.
- **Обход:** Focus Projection Studio временно выключает оба флага на время эталонного рендера и возвращает. Сам дефект сцены (нодовое дерево компоситора или секвенсор) не искала.

### X-005. Workbench показывает материал головы M_Head_v3 чёрным
- **Дата:** 2026-11-07, около 01:00.
- **Причина (вероятная, не проверялась по нодам):** в режиме текстур Workbench берёт активный узел-картинку материала, у M_Head_v3 его нет.
- **Следствие:** эталонные рендеры лица из Workbench чёрные. Для лица нужны картинки из нейросети или от владельца.

### X-006. Моя ошибка при написании аддона: EnumProperty с функцией вариантов и строковым default
- **Дата:** 2026-11-07, около 00:50. TypeError: 'default' can only be an integer when 'items' is a function. Исправлено: варианты стали статичным списком.
---

## Локальный статус исправлений (2026-11-07)

### B-001. Edit Mode для authored UV/mesh readers

- **Статус:** локально исправлено: `inspect_uv_metrics`, `inspect_uv_overlap`, `inspect_uv_map` и `inspect_mesh_seams` возвращают `CAPABILITY_UNAVAILABLE` в Edit Mode, в том числе для shared mesh; режим и данные не меняются. Evaluated reader продолжает видеть несохранённые UV-правки.
- **Проверки:** Blender 5.2.3 native metrics 12/12; overlap 7/7 и mesh_inspect 19/19 через disposable local-auth wrapper; `docs_check.py` и `skill_check.py` пройдены.
- **Ограничение:** локальные изменения; проверка на рабочем профиле ещё не выполнена.

### B-002. Подсказка для `LEASE_REQUIRED`

- **Статус:** исправлено и проверено на живом профиле 2026-12-06 (0.4.102): stdio пишет короткий следующий шаг в `message`, а не только в `data.hint`; код ошибки сохранён. `viewport_state` и `ui_context` доступны без аренды; `viewport_frame` и `ui_observe` по-прежнему требуют аренду.
- **Проверки:** 36 S3 тестов пройдены. Живое подтверждение: `execute_bpy_script` без аренды вернул `LEASE_REQUIRED: call observe_write_context, then write_lease_acquire(scene_id, expected_revision=revision); reads need execute_bpy_script(read_only=true)`.
- **Ограничение:** релизный ZIP не собран и `extension validate` не запускались (прямой запрет владельца на `--factory-startup`), поэтому README и `dist/` описывают 0.4.101.
