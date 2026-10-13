# Rig Studio 0.2.1 — модель и рабочее пространство

Самостоятельный репозиторий: [WeLizard/Rig-Studio](https://github.com/WeLizard/Rig-Studio).
[Полная спецификация](docs/SPECIFICATION.md) · [Этапы разработки](TASKS.md) ·
[Происхождение и лицензия](docs/PROVENANCE.md).

Локальный Blender extension. Профиль хранит явный состав модели, измеренный рост,
отдельный целевой рост и отпечаток исходной геометрии. Кнопка открывает собственное
рабочее пространство с четырьмя видами одной сцены. Разметка суставов, сборка
рига по модели, binding, веса, лицо и экспорт пока не реализованы. Диагностика
Rigify по-прежнему создаёт только штатный тестовый риг.

## Установка

```powershell
python scripts/build_extension.py
```

ZIP: `.studio-cache/rig_studio-0.2.1.zip`. В Blender:
Preferences → Get Extensions → Install from Disk. ZIP содержит manifest и собственный
пакет; репозиторий, сеть и внешние Python-библиотеки не нужны. Требуется Blender 4.2+;
целевые host gates проекта — Blender 5.2.2 и Mixar 4.2.3, каждый отдельно.

View3D → Sidebar → **Rig Studio**: нажми **Открыть Rig Studio**, создай или выбери
профиль, выдели тело и при необходимости дополнительные сетки, затем нажми
**Зарегистрировать выделенную модель**. В диалоге явно выбери сетку тела.
Остальные выделенные сетки получают роль `other` и не входят в измерение роста.
В API можно назначить роль `body` нескольким сеткам. Рост измеряется по signed
up axis профиля в локальных координатах первой body-сетки и переводится в метры
через `scene.unit_settings.scale_length`. Transform, вершины, веса, материалы,
shape keys и Actions источника не изменяются. Целевой рост задаётся отдельно,
не масштабирует источник и по умолчанию не задан. Если модель или единицы сцены
изменились, нажми **Обновить измерение**; сборка диагностики с ранее
зарегистрированной моделью откажет до обновления отпечатка.

Рабочее пространство создаётся явно один раз, повторное открытие использует тот
же tagged Workspace. Blender Quad View показывает front, side, perspective и top;
виды разделяют сцену и настройки отображения. Кнопка требует интерактивный View3D;
в background Blender возвращает `context`. Она не клонирует модель или сцену.
Blender применяет переход вкладки после возврата оператора. Ответ API
`activation_pending: true` означает запрошенный переход; следующий вызов после
обработки событий подтверждает активную вкладку. Это не ошибка создания.
Точки суставов в панели обозначены как следующий, ещё не готовый шаг.

Панель **Дополнительно** (закрыта по умолчанию) содержит схему, ревизию, ID,
импорт/экспорт JSON, смену цели, переименование, откат и диагностику Rigify.
Диагностика не меняет профиль или модель. **Совместимость** (также закрыта)
показывает для каждого компонента одну итоговую строку: «Не установлен», «Выключен»,
«Готов к работе», «Пока не поддерживается» или «Требуется проверка». Для Faceit
поясняется, что адаптер в разработке.
`Откатить профиль` восстанавливает только профиль;
сценовые объекты диагностики не удаляет. Если последней операцией профиля было
создание/первый импорт, откат удаляет только этот новый профиль.

`Диагностика Rigify (без привязки)` штатно включает установленный Rigify, создаёт
Basic Human metarig и generated rig стандартного размера в отдельной
owned collection. Источники не привязываются и не меняются. Повтор возвращает тот же
диагностический риг. Незнакомый/неполный owned результат не заменяется автоматически.
Чужие одноимённые объекты не удаляются. Сбой удаляет только свежие datablocks этой
операции и возвращает selection/cursor. Это проверка API Rigify, а не подгонка под модель.
Включение создаёт запись Rigify в настройках аддонов, необходимую самому Rigify.
Rig Studio не вызывает сохранение preferences; включённое автосохранение Blender
может сохранить эту настройку. При ошибке исходное состояние включения восстанавливается.

Faceit: найден/включён проверяются отдельно; **доступен = нет** в RS1, поскольку
его адаптер ещё не реализован. Capability probe сам ничего не генерирует и не включает.

Цель профиля выбирается и явно сохраняется: Unity / Unreal Engine / Godot /
Three.js / своя. Для стабильного ID роли можно записать своё имя кости через API/JSON.
Эти настройки сохраняются в профиле и JSON. RS1 не перестраивает под них кости,
иерархию, axes/rest pose и не экспортирует: реальные presets/exporters относятся
к следующим пакетам. Идентификаторы ролей/модулей не переименовываются вместе с костями.

## API v1

Python imports ядра не требуют `bpy`: `from rig_studio import core`. В установленном
extension точный модуль зависит от repository, обычно
`from bl_ext.user_default.rig_studio import execute`.

`execute(command: dict, context=None) -> dict` исполняется только в главном потоке.
Ответ: `{"ok": true, "api_version": 1, "result": {...}}` либо
`{"ok": false, "api_version": 1, "error": {"code": "stale_revision", "message": "...", "path": "expected_revision"}}`.
Нет opaque exec/eval, автоматического исполнения profile/script и фоновых timers.

```python
created = execute({"command": "profile.create", "name": "Нейри"})
character_id = created["result"]["character_id"]
execute({"command": "profile.read", "character_id": character_id})
execute({"command": "profile.update", "character_id": character_id,
         "expected_revision": 0, "patch": {"name": "Нейри — вариант"}})
execute({"command": "profile.restore", "character_id": character_id,
         "expected_revision": 1})
execute({"command": "profile.export", "character_id": character_id})
execute({"command": "profile.validate", "character_id": character_id})
execute({"command": "capabilities"})
execute({"command": "rig.build_probe", "character_id": character_id,
         "expected_revision": 2})
```

Commands:

| Command | Fields / result |
|---|---|
| `capabilities` | Commands, limits, host version; Rigify/Faceit detected/enabled/usable |
| `profile.create` | `name`, optional `frame`, `export_target` (default unity); generated stable UUID, revision 0 |
| `profile.read` | Optional `character_id`; absent lists characters and bounded journal |
| `profile.update` | `character_id`, `expected_revision`, `patch`; editable top fields replaced atomically |
| `profile.import` | `profile_json` string; existing UUID requires current `expected_revision`; optional `character_id` must match imported UUID |
| `profile.export` | `character_id`; returns `profile_json`, no implicit file write |
| `profile.validate` | Exactly one of `character_id` or `profile_json`; no writes |
| `profile.restore` | `character_id`, `expected_revision`; consumes one previous snapshot |
| `rig.build_probe` | `character_id`, `expected_revision`, optional installed `rigify_module`; diagnostic only |
| `model.inspect` | Read-only selected meshes and hashes; optional `character_id` verifies registered source or returns `stale_source` |
| `model.register` | `character_id`, `expected_revision`, `expected_scene_token`, `roles: [{name, role: body/other}]`, optional `target_height_m`; assigns UUID tags only on success |
| `model.refresh` | `character_id`, `expected_revision`, `expected_scene_token`; rehashes the same UUID identities and preserves target height |
| `workspace.open` | Explicit, idempotent owned four-view Workspace in the same scene |
| `window.inspect` | Read-only runtime Blender window IDs and, on Windows, top-level GHOST HWNDs owned by this process; reports PID, visibility, minimized and foreground state |
| `window.restore` | Windows only; optional `hwnd` from `window.inspect`. Restores/shows a verified current-process Blender window and requests foreground focus; reports restore success, whether the focus request was accepted, and actual foreground state separately |
| `view.inspect` | Read-only current runtime window/workspace/scene/screen/area inventory, with View3D region IDs and dimensions and one or four view states |
| `view.capture` | `window_id`, `path` (absolute `.png`), optional `kind` (`ui_area`, default; `ui_window`; `viewport_area`), `area_id` except for `ui_window`, and `overwrite` (default `false`). Saves UI or a single View3D area and returns SHA-256, dimensions, sampled image evidence and view metadata |

Window and area IDs are ephemeral Blender runtime handles, not saved identifiers.
Get current IDs from `window.inspect` / `view.inspect` and inspect again after a
window or screen change; stale IDs are rejected. `ui_window` captures the whole
selected Blender window, including all four Quad View regions. `ui_area` captures
one selected Blender area, including its four Quad View regions when it is a Quad
View. `viewport_area` renders one ordinary View3D region; it rejects Quad View
because it contains four views. A nearly black UI capture returns
`low_information` as an error; a nearly black viewport render succeeds with
`image.low_information: true` so the caller can judge the evidence. Capture never
replaces an existing path unless `overwrite: true` is explicit. The output directory
must already exist. `window.restore` verifies that an HWND is a current top-level
Blender window owned by this process before acting; `foreground: false` means Windows
did not actually focus it, even if the window was successfully restored.

Example for a GUI-connected Python/MCP caller (run on Blender's main thread):

```python
inventory = execute({"command": "view.inspect"})["result"]
window_id = inventory["windows"][0]["window_id"]
execute({"command": "view.capture", "kind": "ui_window",
         "window_id": window_id,
         "path": r"C:\Users\me\AppData\Local\Temp\rig-studio.png"})
```

The UI button also saves a four-view window capture to Blender's temporary
directory. A temporary destination is intentional for a standalone installed
extension: capture does not require a repository checkout or write into the add-on.
For GUI acceptance, final 0.2.1 was reinstalled and checked in Blender 5.2.2.
`window.inspect` reported the Blender window as visible and minimized; `window.restore`
changed minimized `true` to `false`, with `focus_requested`,
`focus_request_accepted` and actual `foreground` all `true`. Both `ui_window`
(2560×1017) and `ui_area` (2100×896) captures succeeded. The `ui_area` image with
all four views of Нейри was personally inspected. Object/image counts and the
current `.blend` filepath remained unchanged. `viewport_area`, native GUI Ctrl+Z
and Mixar GUI remain unverified.

The final installed 0.2.1 also passed 32 unit tests and the native install smoke
on Blender 5.2.2. The smoke report is
`.studio-cache/acceptance-021/rs1_smoke.json`; it confirms registration,
transactions, Rigify diagnostic rollback and save/reopen. It explicitly records
that native GUI undo was not run in background mode. These checks do not establish
that RS1/RS2 or the complete autorigger is finished.

`profile.read` returns `scene_token`. Pass it as `expected_scene_token` to model writes
and GUI profile edits. A changed/undone scene invalidates the token; reread first.
The adapter rejects duplicate source UUIDs rather than choosing one by name.
Renaming a source keeps its identity; manual topology, vertex, transform or unit
changes alter its fingerprint. Rigify diagnostic widgets/probe meshes cannot be
registered as a model. A profile's `settings.model` is a strict v1 record with
roles, object UUIDs, topology/position/matrix SHA-256 values, source fingerprint,
measured meters and nullable target meters. Profile JSON alone does not certify
that the current scene still has the same source: call `model.inspect` with the
character ID to check.

Existing import increments **current local** revision; an identity never seen in this
scene starts at 0. Reimport of a deleted identity starts above its durable revision
high-water mark; the imported JSON revision cannot reset it. Import cannot change
another character ID. Restore increments current revision
and consumes the snapshot, so a stale writer cannot accidentally overwrite restored data.
The diagnostic logs its command without changing profile revision or replacing its snapshot.

GUI mutation operators have `REGISTER, UNDO`. For an agent using native **GUI Ctrl+Z**,
call `bpy.ops.rig_studio.command(command_json=json.dumps(command))`; it invokes the same
`execute`. Direct `execute` returns a structured response but does not push a native
GUI undo step. `profile.restore` works through either entry point, including background.
Actual Ctrl+Z cannot be tested in background Blender; a GUI acceptance pass is required.

## Schema v1

Scene property `scene.rig_studio_profiles` is one JSON StringProperty, saved in `.blend`:

```json
{"schema_version":1,"characters":{},"revision_high_water":{},"previous":{},"journal":[]}
```

`characters` maps canonical UUID to profile. `previous` has at most one full previous
profile per character (or `null` for creation). History never nests. `journal` stores
last 100 successful mutation summaries with command, character_id, from/to revision;
no user payload/scripts. Inspect/validation/error paths never change the scene string.

`revision_high_water` maps every known character UUID to its latest consumed revision,
including deleted profiles. An active profile's revision must equal this mark. Deleting
a newly created/imported profile consumes the next revision and preserves a tombstone;
reimport consumes another revision. Old writers are rejected after delete/reimport,
JSON store reload and `.blend` save/reopen independently of the last-100 journal.
At most 1024 identities are retained; tombstones are never evicted. At that limit new
identity creation/import is rejected without writes, while existing identities remain
editable/reimportable. This prevents unbounded growth without permitting revision reuse.

Profile example (`id` is generated, not this fixed sample):

```json
{
  "schema_version": 1,
  "id": "581ca73a-4bdc-497a-b290-c48b78a6f62a",
  "name": "Нейри",
  "revision": 0,
  "export_target": "unity",
  "frame": {"units":"meters","up_axis":"Z","forward_axis":"-Y","symmetry_axis":"X"},
  "modules": {"arm.L":{"id":"arm.L","type":"arm","version":1,"landmark_ids":["elbow.L"]}},
  "landmarks": {"elbow.L":{"id":"elbow.L","type":"joint","version":1,"position":[0.2,0,1.2],"locked":false}},
  "regions": {},
  "settings": {}
}
```

All ten top fields are required; unknown top fields fail validation. Editable fields:
name, frame, export_target, modules, landmarks, regions, settings. Map records require `id` equal
to key, nonempty `type`, positive integer `version`; IDs are unique across maps.
Record keys/IDs are stable strings ≤128 characters; character IDs are canonical UUIDs.
Additional per-record JSON fields and settings are extension data, never executable.
Landmarks require finite XYZ `position`. Optional frame follows the same frame schema.
Known reference fields: `parent_id`, `depends_on` refer within the same domain;
`module_ids`, `landmark_ids`, `region_ids` refer to those typed maps;
`mirror_id` must be a reciprocal pair in the same map. Parent/dependency cycles fail.
Regions currently store definitions only: they do not evaluate geometry or create masks.
Future module-specific typed port validation belongs to RS3.

`export_target`: unity/unreal/godot/threejs/custom. `settings.bone_names` is an optional
role_id → nonempty custom bone name map (≤128 characters); IDs remain stable regardless
of target engine or custom name. Both are settings only in RS1, with no runtime mapping.

Frame units: meters/centimeters/millimeters. Signed up/forward axes: X/-X/Y/-Y/Z/-Z,
must be perpendicular. Symmetry axis: X/Y/Z or null. Revision: nonnegative safe integer.
Limits: profile/command/import JSON 1 MiB, scene store 8 MiB, 64 active characters,
1024 known character identities including tombstones,
2048 records per map, depth 32, 50000 JSON nodes, command journal 100 entries.
Malformed JSON, duplicate JSON keys/record IDs, unknown schema, NaN/Infinity,
dangling references, cycles and stale revision are rejected before scene writes.

## Проверки

```powershell
python -m unittest discover -s tests -v
python scripts/build_extension.py
```

Отдельный синтетический smoke для модели (после распаковки ZIP в отдельную папку):

```powershell
blender --background --factory-startup --python-exit-code 1 --python scripts/smoke_model_blender.py -- --addon-root <unpacked-zip-root>
```

Он проверяет поворот, единицы, исключение волос из роста, переименование,
дублированный UUID, ручную правку сетки, обновление, отказ и rollback.
Quad View и повторное открытие проверяются отдельно в интерактивном Blender:
нажать кнопку дважды, убедиться, что Workspace один, видны четыре ракурса
одной сцены, количество объектов и данные модели не изменились. Background
режим не может проверять экранный layout и native Ctrl+Z.

Распакуй ZIP в отдельную папку, затем **последовательно**, один процесс:

```powershell
blender --background --factory-startup --python-exit-code 1 --python scripts/smoke_blender.py -- --addon-root <unpacked-zip-root> --outdir <host-output-dir>
```

Для реально установленного extension вместо `--addon-root` используй
`--module bl_ext.user_default.rig_studio`. Не запускай два Blender одновременно.

Полная проверка штатной установки ZIP в отдельный локальный репозиторий расширений:

```powershell
blender --background --factory-startup --python-exit-code 1 --python scripts/install_smoke_blender.py -- --zip <absolute-zip-path> --outdir <separate-host-output-dir> --smoke scripts/smoke_blender.py
```

Репозиторий создаётся только для проверочного процесса, preferences не сохраняются;
результат установки записывается в `installation.json`. Для Mixar замени бинарник.

Smoke проверяет регистрацию/флаги undo, shared operator API, multi-character,
stale/invalid import без записи, stale props-dialog rename после смены профиля и
конкурентного обновления, настоящий Rigify rollback после metarig,
delete/reimport stale write после save/reopen с сохранённым revision high-water,
чужую именную коллизию, повтор без дублей, сохранение/reopen `.blend` и snapshot restore.
Выходы: `rs1_smoke.blend`, `rs1_smoke.json`, строка `RS1_RESULT` и exit code.
Готовность конкретного host определяется его реальным отчётом; этот README
сам по себе не утверждает успешные host/GUI прогоны или качество будущего рига.

GitHub CI не используется. Перед публикацией проверки выполняются локально.
