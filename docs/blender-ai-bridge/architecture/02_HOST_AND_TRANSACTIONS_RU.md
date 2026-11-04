# Bridge Host, идентичность сцены, транзакции и измерения

Здесь находятся наиболее опасные механизмы — то, что отличает настоящий AI Bridge от MCP-обёртки над `exec`.

## 1. Host как «ядро детерминированных возможностей»

Host не общается с языковой моделью напрямую. Он получает **полностью валидированную** команду от Gateway и выдаёт **строгий структурированный результат**. Host не исполняет в production произвольные Python-строки из сети. Все зарегистрированные операции имеют фиксированную семантику и понятные последствия.

Внутри Host ровно пять обязательных пакетов:

```text
blender_ai_bridge_host/
  __init__.py                    registration lifecycle
  runtime/
    main_queue.py               bounded request queue + cancellation
    target_resolver.py          scene/object reference resolution
    state_tracker.py            generation/epoch/revision/dirtiness
    dispatcher.py               explicit ops, preconditions, context
    snapshot.py                 immutable snapshot manifest
  observation/
    scene_inspector.py          authoring/evaluated reports
    camera.py                   camera state, project/pick/measure
    capture.py                  GUI offscreen + batch renders
  editing/
    candidate.py                isolated candidate construction
    native_ops.py               bounded non-destructive primitives
    guards.py                   permissions, source checks, invariants
    verify.py                   topology/UV/weights/material evidence
  providers/
    registry.py                 discovered probes and metadata
    rig_studio.py               typed adapter to existing execute API
    addon_adapters/             version-specific safe wrappers
  ui/
    indicator.py                visible read/write/preview status
    approvals.py                local operator approval
```

### Main-thread execution

- Gateway network/background workers never touch `bpy`.
- In Blender use one `bpy.app.timers` queue-poll callback or one Blender-recognized host scheduling mechanism. No direct mutation from arbitrary network threads. Starting another Python thread *inside Blender* should be avoided; Python threading is explicitly called unsafe by Blender docs.
- All requests carry `deadline`, `max_steps`, `priority`, `op_id`, `host_epoch`, `scene_revision`.
- Long operations must support progress/cancellation **between steps**. Do not promise forcibly interrupting a blocking C operator, modal operator or GPU kernel mid-call. For such tasks use an isolated worker process that may be terminated.
- Cancel does NOT automatically mean rollback succeeded; response includes actual post-cancel state and recovery instructions.
- Queue is bounded by count and bytes, with TTL; stale `expected_revision` rejected immediately before mutation, not only when task was queued.
- GUI object editing and user viewport never commandeered silently. Operations requiring a specific `context` use a verified exact Window/Area/Region or run in a dedicated worker.

## 2. Настоящая идентичность. Три уровня ссылок

Нельзя использовать объектное имя как глобальный ID и нельзя путать `ID.session_uid` с постоянным ID между разными `.blend`-ревизиями.

1. `host_id` — UUID конкретного Blender-процесса, рождается при старте, не переиспользуется после crash/restart.
2. `scene_ref` — `{host_id, file_id, scene_id, scene_epoch, revision}`. `file_id` указывает на конкретный asset manifest, `scene_id` — на сцену в рамках файла/проекта. `scene_epoch` меняется на load/undo/redo и при несогласованном переходе.
3. `object_ref` — `{scene_ref, object_uuid, data_uuid?, source_fingerprint?}`. У объектов без наших ID агент получает `ephemeral_ref`, который действителен только в рамках snapshot + ревизии, и **не может служить целью опасного commit**.

**Как хранить UUID:** для локальных объектов, где разрешена модификация метаданных, в отдельной подготовительной операции дописываем namespaced custom property `baib_uuid`. Операция маркируется как WRITE и не происходит во время read-only inspect. Для linked/read-only объектов используем внешний sidecar mapping по `(library_path, id_type, name_full, content hash)` с диагностикой неоднозначности, без обещания идеальной устойчивости к переносу/переименованию.

`ID.session_uid` из Blender применяем лишь как вспомогательный идентификатор текущего runtime. После reload проверяем identity заново, никогда не полагаемся на один числовой указатель `as_pointer()`.

### Система ревизий, которая не врёт

- `document_epoch` — новый UUID при открытии файла / полном reload, согласованный с Host.
- `scene_revision` — монотонный счётчик наблюдаемых изменений сцены, данные хранит Host/Gateway; `depsgraph_update_post`, `load_post`, `undo_post`, `redo_post` используются для *инвалидации*.
- `target_fingerprint` — стабильный digest выбранных source-ID/геометрии/весов/shape keys/драйверов и необходимых зависимостей; собирается при prepare/commit для конкретных целей.
- `source_blob_sha256` — хэш реально сохранённого исходного `.blend`, если файл есть на диске. Сам по себе не включает несохранённые изменения GUI.
- `snapshot_token` — короткоживущий opaque handle на видимый кадр с `scene_epoch`, `scene_revision`, камерой, шириной/высотой, матрицами, render settings, хэшем изображения.

Важно: считать SHA256 *всего evaluated mesh* при каждом перемещении мыши неприемлемо по стоимости. Используем быструю инвалидацию, а полный fingerprint — только для scoped targets перед мутацией/принятием и в QA. Драйверы, внешние image files, sims и Geometry Nodes усложняют отслеживание: такие зависимости должны входить в манифест операции, а не замалчиваться.

## 3. Источники и копии: раздельные жизненные циклы

Три типа сцены:

| Тип | Использование | Гарантии |
|---|---|---|
| `AUTHORING` | пользовательская Нэйри, настоящая рабочая сцена | read-only пока не согласована операция; не экспортировать сторонним агентам без разрешения |
| `CANDIDATE` | preview и профессиональные правки | источник неизменен, собственный директориальный namespace, ограниченные side effects |
| `LAB` | неизвестные аддоны и код, обучение | **отдельный процесс и профиль Blender** с изоляцией файлов и сети на уровне ОС |

Для сохранённого исходного файла создаём копию во временном workspace на F:. Если сцена несохранённая / с unsaved changes, только с разрешением пользователя получаем снимок текущего состояния в копию (`save_as_mainfile(copy=True)`) и **проверяем поведение на Blender 5.2.3** (особенно путь active file, ремап относительных ссылок, packed/unpacked images и внешние ассеты). Никаких утверждений, что копия «совершенно независима», пока не проверены зависимости внешних изображений, кэшей и библиотек.

Рекомендуемый layout candidate:

```text
F:/Blender-Extensions/.studio-cache/baib/
  projects/<project_id>/
    source-manifest.json
    runs/<run_id>/
      input/scene.blend
      working/candidate.blend
      artifacts/before.png
      artifacts/after.png
      artifacts/verification.json
      operation-log.jsonl
      result.json
```

Данные с абсолютными пользовательскими путями не должны попадать во внешние telemetry/traces без редактирования.

### Транзакция (контракт, а не название функции)

```text
PLAN
  - scopes, selected objects, expected effects, unsupported conditions
PREPARE
  - snapshot, target fingerprints, dependency manifest, lease
CANDIDATE
  - run deterministic tool in independent working copy
VALIDATE
  - geometry/material/rig/UV + visual evidence; unverified != passed
PRESENT
  - preview diff, warnings, file sizes, provenance, artifacts
APPROVE
  - explicit user/operator approval for high-risk or destructive tasks
COMMIT
  - recheck source revision; produce new asset revision, not blind overwrite
VERIFY_COMMIT
  - reopen/read back, compare invariants
ROLLBACK/REJECT
  - discard candidate; if partial commit, perform declared compensation
```

**Сильное правило:** если между PREPARE и COMMIT пользователь поправил Нэйри, задача переходит в `CONFLICT`. Никакой force commit по слову агента. Повторный `op_id` выдаёт сохранённый результат/состояние либо `REPLAY_CONFLICT`, а не вторично запускает операцию.

**Безопасный commit для MVP:** принимаем результат как новый файл/объект в отдельном namespace или экспортируем кандидат отдельным ассетом. Заменять существующие исходные datablocks в открытом авторском Blender — более поздний этап, только с точной проверкой ссылок, depsgraph, Undo/redo, linked libraries и fallback restore.

### Проблема «Undo недостаточно»

При интеграции StableGen, Krita и внешних путей работа может затронуть одновременно `.blend`, PNG, внешнюю модель и кэш. Один Blender Undo не откатывает изменения всех этих файлов. Поэтому каждый provider объявляет `external_effects`, а транзакционный координатор хранит список компенсирующих действий. Для недетерминированных длительных операций применяем **saga с компенсацией**, а не обещаем ACID-транзакцию, которой на практике нет.

**Fail-close:** неизвестная версия аддона, `poll()` неудачен, отсутствует контекст, небезопасный путь, неверные версии входов, ограничение размера или timeout → операция не исполняется; возвращается чёткий `error.code`.

## 4. AI_AGENT Camera: наблюдение vs измерения

Не помещать физическую масштабную линейку в 3D перед камерой и не полагаться на декоративную разметку. Камера — **виртуальный измерительный инструмент** с фиксированной конфигурацией и доказуемым отношением пикселей к сцене.

Обязательные режимы:

- `ORTHO_FRONT`, `ORTHO_BACK`, `ORTHO_LEFT`, `ORTHO_RIGHT`, `ORTHO_TOP`, `ORTHO_BOTTOM`. Точная ориентация камеры определена convention проекта (`front` согласован с направлением осей, не по слову агента).
- `PERSPECTIVE_ORBIT`: нормальный 3D-обзор, разная глубина объектов, без глобальных «мм на пиксель».
- `DETAIL`: прицельный крупный план с контролируемыми клиппингом/поворотом, привязанный к объекту или bbox.
- `COMPARE`: две картинки с одинаковым projection/pose/resolution/render settings для объективного визуального сравнения.

**Снимки должны содержать sidecar JSON:** `scene_ref`, `snapshot_token`, `camera_world_matrix`, `view_matrix`, `projection_matrix`, `projection_type`, `ortho_scale`/`lens`, `resolution`, `unit_scale`, `render_backend`, `color_management`, `depth_basis`, `timestamp`, `png_sha256`, `source_fingerprint` (если полный пересчитан), `valid_until_revision`.

### Три честных варианта съёмки

1. GUI real-time: `gpu.types.GPUOffScreen.draw_view3d(...)`, используя контекст реального `SpaceView3D` и `Region`. Надо проверять рендер и `free()` ресурсов; GPUOffScreen сам по себе не гарантирует доступность headless.
2. Headless/offline: отдельный Blender process на рабочем `.blend`, управляемые camera/render settings, стандартный render/output. Не трогать viewport человека.
3. Быстрый `view.observe` существующей области для точной фиксации того, что видит пользователь, но **этот вид нельзя смешивать** с калиброванным виртуальным `AI_AGENT` без отдельного контракта и матриц.

**`project`:** `world XYZ → 2D pixel`, с корректным NDC и origin top-left для PNG, clipping/visibility flags, `NaN/inf` запрещены. Blender `world_to_camera_view()` может использоваться в camera-world path; для GPUOffscreen матрицы снимка — источник истины.

**`pick`:** 2D пиксель + snapshot → world ray → `Scene.ray_cast(depsgraph, ...)` и возврат original object + evaluated surface hit. Index face и нормаль относятся к evaluated geometry, нельзя автоматически выдавать этот индекс за face исходной сетки.

**`measure`:** двух выбранных 3D точек, расстояние в метрах по `unit_settings.scale_length`, измерение объектного bbox в world-space, геодезические/поверхностные расстояния — отдельная capability. Если пиксель не попал в геометрию или картинка устарела — явный отказ, не «измерено на глаз».

### Матрица ошибок для камеры

| Ошибка | Правильное поведение |
|---|---|
| Камера смотрит вдоль линии вверх / `up` параллелен view direction | детерминированно выбрать ортонормальный basis и предупреждение |
| Объект помещается в кадр, но попадает за clip plane | dynamic clip и повторная проверка всех bbox corners |
| Источник изменился после PNG | `stale_snapshot`, новый кадр обязателен |
| Изменились настройки render backend/цвета/разрешения | снимки нельзя сравнивать как эквивалентные |
| Нулевые/бесконечные размеры bbox | `invalid_geometry`, не запускать поиск масштаба |
| Несколько объектов под курсором | вернуть top hit + разрешить фильтрацию по target scope, не выбирать скрытый объект по догадке |
| Нет GPU context | offscreen unavailable; использовать отдельный render worker либо сообщить отсутствие capability |

## 5. Scene Inspector: структурный API, а не дамп 200 МБ

`scene.inspect` / `scene.object.inspect` — без требования `model.register`. Для уже заригганной Нэйри это критично: текущий Rig Studio отказывается регистрировать привязанный меш как статическую копию.

**Профили выборки:** `summary` (сцены, типы, размеры, связи), `rig` (armature, constraints, pose mode, actions, bone hierarchy, vertex-group topology), `mesh` (оригинальная и evaluated топология), `materials`, `uv`, `images`, `dependencies`, `animation`, `scene_history`.

**Постраничность:** курсор на `snapshot_token` и hash состава IDs. Не выдавать устаревшую следующую страницу после изменения состава сцены. Если клиент хочет больший дамп, создаём отдельный артефакт с bounded local path, не отправляем миллионы вершин в tool result.

**Два слоя mesh:** original authoring data (`obj.data`) vs evaluated deform stack (`obj.evaluated_get(depsgraph)`), причём временный `to_mesh()` надо освобождать `to_mesh_clear()`; нельзя сохранять ссылку на evaluated mesh как на основной datablock.

**Проверка нулевого изменения после read:** снимок важных ID/data после/до, не только факт, что код не вызывает `bpy.ops`. Некоторые скрытые операции в сторонних аддонах могут иметь побочные эффекты, поэтому read-only adapter никогда не вызывает их без подтверждённого поведения.

## 6. Критерии готовности Host

- Read-only inspector работает на синтетической сцене с rig/shape keys и на копии оригинальной Нэйри; исходный `.blend` побайтно не переписывается.
- Любая WRITE команда без lease и `expected_revision` отклонена до модификации.
- Concurrent request двух моделей сериализуется по целевой сцене; вторая пишет только после переосмотра состояния.
- Выполнение API из фонового потока блокируется или перенаправляется в main-thread queue.
- Нарушение timeout, crash, offline addon, неполный external commit приводит к диагностике и неизменности исходника.
- Save/reopen сравнивает shape key names/values, armature/weights, actions, material graph, UV и идентичность исходника.

**Ссылки:** https://docs.blender.org/api/5.2/bpy.types.Depsgraph.html , https://docs.blender.org/api/5.2/bpy.types.Scene.html , https://docs.blender.org/api/5.2/bpy.types.ID.html , https://docs.blender.org/api/5.2/gpu.types.html , https://docs.blender.org/api/5.2/bpy.ops.wm.html , https://docs.blender.org/api/main/info_gotchas_threading.html .
