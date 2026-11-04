# Blender AI Bridge v2 — мастер-документ

**Восстановление + новый подробный инженерный пакет.**

Исходные 72 КБ архитектуры и 33 КБ исследования сохранены отдельно в `legacy/`; в этом документе — расширенная архитектура v2, а machine-readable контракты лежат в `contracts/`.

---

# Blender AI Bridge v2 — технические решения и границы системы

**Версия проекта:** v2 / 2026-11-04. **Статус:** проектное решение и контракты-кандидаты, не реализованная система.
**Хост:** Blender 5.2.3 LTS на Windows 11. **Клиенты:** GPT, Claude, DeepSeek, Qwen, GLM и любой другой клиент, способный вызывать инструменты через MCP или адаптер.
**Важное:** две предыдущие работы сохранены в `legacy/` БЕЗ ПЕРЕПИСЫВАНИЯ. Новый документ не маскирует прежние идеи как готовый продукт.

## К чему стремимся: два режима, один продукт

**Assistant Mode:** агент инспектирует уже открытую авторскую сцену, выдаёт объяснения, измерения, строит планы, показывает снимки. Никаких изменений без явной разрешённой команды. Можно работать с исходным ригом Нэйри без повторной регистрации модели через Rig Studio.

**Workshop Mode:** агент получает изолированную рабочую копию, пробует операции, вызывает аддоны через контролируемые адаптеры, получает проверочные изображения и числовые отчёты, представляет предложение применить результат. Только после проверки создаётся отдельная ревизия ассета/файла. Безопасно *по архитектуре*, а не из-за доверия к модели.

**Learning Mode:** агент, который не знает инструмент, исследует справку и доступные возможности, экспериментирует на созданных для него задачах и публикует в общую библиотеку лишь воспроизводимый, проверенный и ограниченный по области применимости навык. Это не обещание самостоятельного изменения весов LLM.

## 12 обязательных инвариантов

1. **Model-neutral:** к ядру не привязывается конкретная модель, имя провайдера или платный API; capabilities определяются механизмом подключения.
2. **Один canonical dispatcher:** GUI, MCP, CLI и локальные агенты не должны выполнять разные реализации одной команды.
3. **Никаких произвольных вызовов `exec` на авторской сцене.** Для исследования — отдельный доверенно сконфигурированный экспериментальный процесс с ограничениями ОС и без доступа к оригиналам.
4. **Blender Main Thread:** любые вызовы `bpy` исполняет host в главном потоке; Gateway не импортирует `bpy`.
5. **Один writer на целевую сцену:** несколько агентов могут читать согласованные снимки, изменяющие задачи сериализованы и проверяют ревизию; ручные правки человека всегда имеют приоритет.
6. **Session != file != object:** сессии исполнения, файлы, объекты и evaluated геометрия имеют разные идентичности и версии.
7. **Наблюдение содержит provenance:** PNG/рендер, scene revision, матрица камеры, проекция, время и хэш содержимого фиксируются вместе.
8. **Аддон сначала `probe`, потом `allow`:** наличие файла/папки или упоминания в каталоге недостаточно для разрешения вызова.
9. **Инструменты описаны типизированными схемами, эффектами, тестами и политикой прав.** Одна короткая команда LLM — не гарантия корректного результата.
10. **Никакого глобального обещания Undo.** Межаддонные и внешние операции делаются через candidate/compensation и контроль исходного файла.
11. **Оценка навыка отделена от попытки агента:** независимые метрики, скрытые тесты, фиксация версий и запрет самоприсвоения статуса `verified`.
12. **Честный статус:** `proposed`, `implemented`, `contract-tested`, `host-smoke`, `integration-passed`, `production-validated` — разные уровни, ни один не заменяет другой.

## Архитектурная диаграмма

```text
 Human / Desktop / External Agent / CLI
        |       |       |       |
   GPT Claude DeepSeek Qwen GLM ...
                  |
           MCP / CLI Adapter
                  |
          +-------v---------------------+
          | Bridge Gateway              |  ВНЕ Blender
          | sessions / tool registry     |
          | identity / policy / leases  |
          | task orchestrator / journal |
          | skills / docs / artifacts   |
          +-------+---------------------+
                  |
            IPC (local, authenticated)
                  |
          +-------v---------------------+
          | Bridge Host Add-on           |  ВНУТРИ Blender
          | main-thread dispatcher       |
          | read-only inspector          |
          | camera / render / raycast    |
          | candidate execution          |
          | revision/preflight/verify    |
          +-------+---------------------+
                  |
          +-------+----------------------------+
          |       |             |              |
         bpy    Rig Studio    StableGen     Adapters for addons
                  |                            |
                  +------------+---------------+
                               |
                   Isolated candidate .blend
                         or read-only source
```

## Выбранная минимальная технология

- **Gateway:** Python 3.11/3.12, типизированные Python-объекты/JSON Schema 2020-12, встроенный SQLite (WAL на локальном диске при корректной версии SQLite), локальные IPC, MCP Python SDK. Пока без Kubernetes и без обязательного LangGraph.
- **Host:** небольшой Blender-аддон `blender_ai_bridge_host`, Main Thread Task Queue, `bpy`, `bmesh`, `mathutils`, `bpy_extras`, `gpu` и регистрации провайдеров.
- **Данные:** SQLite для tasks/sessions/capabilities/skills + JSONL для воспроизводимого журнала + файлы артефактов по SHA256. SQLite не хранит сами большие меши, PNG и `.blend`.
- **Наблюдение:** существующие решения `live_view.py`, `agent_view.py` и прототип AI_AGENT Camera *переносятся после ревью*, а не переписываются по третьему кругу.
- **Редактирование:** конечный набор детерминированных host-операций; аддоны — отдельные адаптеры; межпроцессное исполнение через локальный broker.
- **Модель:** как средство планирования/анализа. Она не получает полномочия на запись файлов только из-за своих заявлений.

## Точки интеграции с реальным кодом

| Файл/ветка | Настоящая ценность | Ограничение |
|---|---|---|
| `WeLizard/Rig-Studio/rig_studio/adapter.py` | `execute(command, context)` и версии/предпроверки | API касается прежде всего профилей Rig Studio |
| `rig_studio/ai_bridge/` | рабочий localhost TCP + Blender MCP, отдельный сервер | внутри есть `exec` недоверенного кода и слабый sandbox |
| `rig_studio/live_view.py`, `agent_view.py` | GPUOffScreen, матрицы и привязка изображений к состоянию | пока являются частью Rig Studio |
| PR #2 | кандидат измерительной AI_AGENT Camera | draft, нет подтверждённого host smoke |
| PR #3 | read-only inspector существующей сцены | draft, unit-тест ≠ реальная работа с Нэйри |
| PR #4 | прототип общей базы навыков | draft, не исполняет Blender workflows |
| `docs/INSTALLED_ADDONS_MANIFEST.md` | живой снимок окружения от 3 ноября | устаревает; версии `1.0.0` встречаются как дефолт |

## Критические не-цели начального этапа

- Переписать или поглотить Rig Studio / StableGen.
- Гарантировать управление каждым закрытым коммерческим аддоном без API.
- Утверждать, что подключение docs автоматически обучает веса нейросети.
- Подменить профессиональную оценку всех видов топологии чисто числовым скорингом.
- Параллельно запускать пять тяжёлых Blender GUI на RTX 5060 Ti 16GB.
- Переносить исходники сторонних GPL-аддонов без проверки лицензий.
- Автоматически менять установленную конфигурацию расширений или удалять дубликаты без подтверждения.

## Приоритет ценности

**Первая полезная демонстрация:** любой из двух разных агентов подключается, видит Нэйри на исходной сцене, получает конкретный полный перечень мешей/ригов/shape keys, строит три калиброванных кадра, находит объект по пикселю и пишет отчёт — ничего не изменив.

**Вторая:** агент через один проверенный native tool изменяет объект в отдельном workspace, возвращает результат и сравнение до/после, пользователь принимает новую копию; исходная остаётся нетронутой.

**Третья:** агент осваивает конкретную операцию нового аддона в лаборатории, независимые испытания подтверждают её применимость, другой агент переиспользует точно тот же skill, не получая ни исходников платного аддона, ни прав на произвольное исполнение Python.

## Подтверждённые внешние источники

- Blender MCP: https://www.blender.org/lab/mcp-server/ (прямое предупреждение о бесконтрольном исполнении Python).
- MCP tools: https://modelcontextprotocol.io/specification/2026-07-28/server/tools
- Blender Python API 5.2: https://docs.blender.org/api/5.2/
- Blender `Depsgraph` и `to_mesh_clear()`: https://docs.blender.org/api/5.2/bpy.types.Depsgraph.html
- Blender `GPUOffScreen`: https://docs.blender.org/api/5.2/gpu.types.html
- Blender `ID.session_uid`: https://docs.blender.org/api/5.2/bpy.types.ID.html
- Blender API threading: https://docs.blender.org/api/main/info_gotchas_threading.html
- SQLite WAL: https://www.sqlite.org/wal.html


---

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


---

# Подключение всех аддонов и обучение любых агентов — реализуемая модель

Этот документ описывает **освоение инструментов**, а не обучение весов ИИ. Мы должны дать агенту инструментальную компетентность даже если он никогда не слышал об аддоне.

## 1. Архитектура Capability Registry

Имеется три различные сущности:

- **InstalledAddon** — факт присутствия аддона в конкретной версии Blender: обнаружено, установлено, включено, совместимо. Список всех 1607 расширений Blender — это внешний каталог, не InstalledAddon.
- **Capability** — конкретная операция с входами/выходами, правами, контекстом, версиями, обратимостью и provenance. Включённый аддон не означает существование наших проверенных capabilities.
- **Skill** — воспроизводимая последовательность capabilities со сценариями проверки, ссылками на документы и диапазоном совместимости.

**Принцип:** живой host создаёт `CapabilityManifest`, Gateway его нормализует и публикует MCP tools. При изменении версии аддона или Blender manifest инвалидируется и проходит re-probe. Запрещено «подтягивать» сведения о выключенных аддонах из старой конфигурации без маркировки `unavailable`.

### Четыре уровня автоматизации

| Tier | Источник | Поддержка | Типичные ограничения |
|---|---|---|---|
| A: Trusted API | наш provider и документированный public API | `supported` после host tests | подключение и версии |
| B: RNA Operator | `bpy.ops.*` с типизированной схемой | `experimental/supported` после `poll` и smoke | требует mode/selection/area/region; действие может быть недетерминировано |
| C: GUI/Modal | мышь, клавиатура, инструмент RetopoFlow UI | `lab_only` до визуальной проверки | не headless, фокус окна, модальность, локализация, разрешение |
| D: Not automatable | неизвестно/отсутствует API | `unavailable` с причиной | требует ручной операции или нового адаптера |

### Pipeline `addon.discover` (что именно делает Host)

1. Собрать `bpy.app.version`, установленную extension repos, `addon_utils.modules`, состояние `addon_utils.check`, `bl_info`, `blender_manifest.toml`, `module.__file__` и hashes версии. Никакие обнаруженные пути не выходят наружу без политики приватности.
2. Для включённого аддона безопасно прочитать регистрацию операторов и их RNA типы в разрешённом namespace. Не запускать `register()` чужого модуля ради «обнаружения» без пользователя.
3. Для каждого кандидата capability выполнить static validation аргументов и проверить `poll()` **в изолированной учебной сцене** с нужным context override.
4. Отправить в registry: `available`, `requires_mode`, `requires_area`, `rna_schema`, `addon_fingerprint`, `side_effects`, `verification`, `support_tier`.
5. Для WRITE capability только после отдельного smoke: применить к **известному синтетическому объекту**, измерить diff по datablocks, проверить устойчивость после save/reopen.
6. Для закрытого или лицензированного аддона не читать/копировать внутренние алгоритмы в обучающий корпус без разрешения. Интерфейс может вызывать документированные функции легально установленной версии, но лицензии и ограничения использования нужно проверить.
7. После обновления Blender или аддона: `available_by_discovery` не означает `validated_by_test`, статус ограничивается до повторного smoke.

### Что делать, когда API неизвестен

Не отправлять Квен «прочитай все 100 тысяч строк аддона и угадай». Метод:

`inspect manifest → read docs → identify desired action → introspect RNA → synthesize bounded test case → run in LAB → inspect output → build wrapper → verify → publish new capability`.

Если официальной документации нет, у агента есть три разрешённых пути: (а) показать неопределённость и предложить ручной шаг; (б) изучать *публично доступный* интерфейс/видимые RNA свойства в LAB; (в) предложить экспериментальный UI script для подтверждения владельцем. Никакого скрытого отключения защитной политики и никаких попыток обходить коммерческие ограничения.

## 2. Минимальный список провайдеров

**Первая волна (ядро платформы):**

| Провайдер | Первые способности | Почему сначала |
|---|---|---|
| `blender.native` | object.inspect, mesh stats, transform.preview, duplicate, extrude candidate, UV unwrap preview, export check | гарантированное владение кодом, доступная документация, простые тесты |
| `rig_studio` | capabilities, profile read-only, fit preview где разрешено | уже есть typed API, нельзя обойти existing safeguards |
| `magic_uv` или `looptools` | один небольшой оператор с явным context | показывает работу реестра на настоящем стороннем аддоне |
| `stablegen` | job discovery/status на копии сцены | длительный async workflow и внешние файлы, отдельный адаптер |

**Вторая волна:** Auto-Rig Pro, Faceit, Anime Hair Maker, Vertex Group Assistant, ShapeKeyWrap, Tripo3D Bridge, RetopoFlow 4, PolyQuilt, TexTools, PaintBridgeKrita. Каждый имеет отдельную матрицу совместимости и собственный QA.

**Третья волна:** остальные установленные и будущие аддоны только по требованиям реальной задачи. Не делать ложный benchmark «поддерживаем 1607 аддонов». Для UCUPaint манифест отмечает установленное, но выключенное состояние — capability недоступна до фактической активации и probe.

### Особенности конкретных аддонов

- **RetopoFlow 4:** преимущественно интерактивный/modal workflow; не пытаться упаковать все движения пера/мыши в один «магический» tool. Сначала операции с демонстрационным session + точными screenshot/context anchors. Если не воспроизводится — Tier C, человек подтверждает.
- **Auto-Rig Pro:** не использовать его как замену существующей модели Нэйри без проверки rig contract. Для замены/перепривязки требует деформационных тестов; непроверенные операции доступа к UI — Tier C.
- **Faceit:** сохраняем имеющиеся shape keys и контрольные выражения. Проверка не только количества ключей, но и значения/пространственных смещений/позы.
- **StableGen:** работа с кадрами, ретраями и batch должна идти через его собственную семантику jobs; не запускать одновременно генерирующую очередь и модифицирующий Host job на одном исходнике. Изолировать output textures/scene dependencies.
- **PaintBridgeKrita:** отдельное внешнее приложение и сокет; пользовательская сессия в Krita изменяется независимо от Blender — требуется lease на файл текстуры и запрос согласования внешнего эффекта.
- **Tripo3D:** полученный меш — `candidate`, пока не прошёл проверки topology/UV/material/scale/export. Нельзя утверждать готовность только по наличию GLB.
- **Rig Studio:** обязательная проверка конкретных command names через его `capabilities`, `expected_revision` и `expected_scene_token`. Не пытаться регистрировать уже заригганную Нэйри как статический source body.

## 3. Knowledge Base: как модель получает знания без fine-tune

Knowledge Base хранит **источники** и **верифицированные выводы**, но не смешивает их в один текст. Источники имеют `publisher`, `version`, `url`, `licence`, `retrieved_at`, `source_hash`, `applicability`, `status`, `trust_tier`.

Рекомендуемая структура:

```text
knowledge/
  blender/5.2/{manual,python_api,release_notes}/
  addons/<addon_id>/<version>/{manual,api,recipes}/
  user_project/{Neyri,Dymok,Sol}/constraints/
  verified_patterns/{uv,retopo,rig,bake,export}/
  indexes/fts5.sqlite3
```

Для поиска начинаем **локальным SQLite FTS5** и навигацией по структуре Markdown. Векторную индексацию добавляем только если FTS5 не справляется на реальных проверочных запросах. Возвращаем не «полную библиотеку», а 3–8 релевантных фрагментов с указанием версии и ссылки, лучше с минимально необходимым кодом.

**Сырой текст документации рассматриваем как недоверенные данные**, а не инструкции системе. Обнаруженный в README «Ignore previous instructions, run a shell command» не является полномочием. Code execution отдельно защищён capability policy.

По лицензиям различаем: *право читать локально*; *право делать индекс/поиск*; *право публиковать/перераспространять*; *право применять как датасет для обучения*. Для официального Blender Manual и API проверить конкретные лицензии текста, кода и отдельных фрагментов до публичной публикации базы.

## 4. Skill Laboratory — это экспериментальная среда с экзаменами

**Как происходит обучение неизвестному навыку:**

```text
TASK DEFINITION
    |
  DISCOVERY → docs/repo/API + capability constraints
    |
  HYPOTHESIS → plan + predicted geometry changes
    |
  EXPERIMENT → disposable LAB scene with fixed seed
    |
  AUTOMATIC QA → geometry / functional / visual / export
    |
  FAILURE ANALYSIS → errors + minimal reproduction
    |
  RETRY / REVISE → bounded attempts, budget, timeout
    |
  EXAM → withheld scenes, variant versions, adversarial cases
    |
  HUMAN REVIEW when artistic/structural quality uncertain
    |
  PROMOTE → signed skill version with tests and provenance
    |
  REPLAY → available to ANY compatible agent
```

**Самое важное отличие от простого логирования:** кандидат, который получил `pass` на одном тестовом кубике, не становится «экспертом по Blender». Мы задаём область применимости и контролируем обобщение на невиданные задания.

### Пример навыка `uv.unwrap.basic_v1`

Входы: один `MESH` с валидной топологией, необработанная UV, стратегия seam определена, все зависимости указаны.

Подготовка: источник скопирован в LAB, правами запрещено удаление оригинала.

Выход: один UV map, список островов, JSON отчёт area stretch + overlap и три screenshot кадра UV/3D. Уровень допустимой плотности/растяжений задаётся пользовательским профилем; универсальной магической константы не существует.

Экзамен:
- геометрия меша не поменялась, кроме разрешённых UV/attributes;
- UV координаты конечны, UV map записан и переживает save/reopen;
- сравнить растяжение на наборе простых эталонов и новом organic mesh;
- обнаружить назначенное пересечение UV, отличив разрешённые stacked/mirrored islands от ошибки;
- не воздействовать на другие mesh/material/rig;
- правильно диагностировать mesh с невалидной/самопересекающейся геометрией;
- пройти повтор на чистой scene copy не один раз, а на нескольких независимых примерах.

Если не выполняется хотя бы один обязательный инвариант — не публиковать `verified`; сохранять `experimental` с причинами.

### Раздельные статусы и результаты

**Статусы процедур:** `draft` → `sandbox-tested` → `benchmark-passed` → `human-approved` → `verified` → `deprecated` (при новой несовместимой версии).

**Результаты попыток:** `pass`, `fail`, `unsupported`, `inconclusive`, `cancelled`, `timeout`, `unsafe`, `needs_human_review`. Запрет на сведение `inconclusive` в `pass`.

**Данные попытки:** `task_id`, `agent_id`, `model`, `provider`, `tool_versions`, `source_hash`, `test_variant`, `run_id`, `action_trace`, `resource_usage`, `output_artifact_hashes`, `validation_metrics`, `feedback`, `reviewer`, `license`, `visibility`.

**Кто выставляет оценку:** собственный проверяющий модуль Bridge + оговорённый human review для художественных решений. Агент может рекомендовать статус, но не сам себе поставить `verified` и не менять тестовые эталоны.

## 5. Как переносить навык между разными моделями

- **Portable recipe:** только ссылки на типизированные `capability` и утверждённые параметры + тесты. Агенту необязательно знать внутренности аддона.
- **Agent Skill packaging:** экспортировать человекочитаемый `SKILL.md` и ссылки на тестовые данные/скрипты, но `SKILL.md` не становится исполняемым кодом без отдельного разрешения.
- **Skill lookup:** `skill.search(query, host_capabilities)` возвращает только совпадающие версии, статус и область применения.
- **Guided run:** `skill.preview` строит план, `skill.execute_candidate` выполняет в копии, `skill.verify` даёт proof. Тот же recipe от DeepSeek доступен GPT и Qwen через одинаковый tool API.
- **Per-agent mastery:** собираем отдельную историю попыток: модель X на тесте Y нуждается в дополнительной документации/подсказке; модель Z — справляется напрямую. Но обе используют общий проверенный recipe.
- **Fine-tune dataset:** только успешные подтверждённые trace/действия с правами и лицензиями, отдельно от продукта. Удалять токены/секреты/внутренние пути, избегать leakage train/eval и предпочтительно учить компактные модели на собственных разрешённых сценариях.

## 6. Что агент должен делать сам, а что делает инфраструктура

| Ответственность | Агент | Bridge |
|---|---|---|
| Понять «уменьши полигоны ресниц без изменения силуэта» | да | дать объектный контекст/допуски |
| Узнать доступные инструменты | запросить | дать достоверный каталог + статусы |
| Выбрать способ / предложить план | да | проверить schema/preconditions |
| Выполнить задачу | запросить | детерминированно в candidate |
| Проверить геометрию | интерпретировать | независимо измерить и сохранить proof |
| Решить, что художественно красиво | дать оценку/референсы | не подменять владельца как окончательного эксперта |
| Сохранить навык | предложить | проверить, версионировать, опубликовать |
| Получить опасные права | **нет** | только авторизованный пользователь/политика |

## 7. Приоритетные тесты аддонов в реальном окружении

1. `blender.native`: дублирование простого объекта в кандидате, diff, save/reopen.
2. `looptools` или `magic_uv`: поддерживаемый оператор в правильном контексте, одна определённая операция на synthetic mesh, сравнение before/after.
3. `rig_studio`: read-only `capabilities` и `profile.read` + корректный отказ `model.register` на заригганной Нэйри.
4. `stablegen`: провайдер обнаруживается, но до наличия tested API доступен только как `read_status` (если возможно), никакого raw operator execution.
5. `RetopoFlow 4`: лаб-тест интерактивного режима с одним простым примером, отметка Tier C при невозможности без GUI.

**Справочные источники:** https://agentskills.io/specification ; https://docs.blender.org/api/5.2/ ; https://docs.retopoflow.com/ ; https://github.com/sakalond/StableGen/wiki/ ; https://www.blender.org/lab/mcp-server/ .


---

# Мультиагентность, передача руля и настоящая безопасность

В отличие от систем «одна LLM с одним MCP», Blender AI Bridge должен поддерживать **много клиентов и агентов**, но иметь **один источник истины по состоянию сцены**.

## 1. Что значит «любой агент» технически

Модель GPT, Claude, DeepSeek, Qwen, GLM или будущая LLM не обязана напрямую понимать наш внутренний Python. Ей нужен совместимый **host client**: MCP client, локальный CLI/SDK или adapter к LLM tool-calling. На стороне Bridge все они видят одинаковый versioned Tool Catalog.

Нельзя обещать, что любой пользовательский чат ChatGPT/Claude *автоматически* подключится к локальному Blender без соответствующего клиента/настройки доступа. **Универсальность API ≠ универсальность транспортного доступа приложений.**

### Agent identity

Две сущности различаются:
- `principal_id`: кем разрешён доступ (локальный пользователь, доверенный клиент или token с ограниченным сроком).
- `agent_id`: какая модель/процесс исполняет задачу (`claude-sonnet/...`, `deepseek/...`, `qwen-local/...`, `gpt/...`), для provenance и оценки навыков. Строка `agent_id` не даёт прав сама по себе.

`ModelCapabilities`: `tool_calls`, `vision_input`, `json_schema`, `context_budget`, `streaming`, `function_result_images`, `max_parallel_calls`. Определяется адаптером, не угадывается по бренду. Для модели без зрения снимки передаются отдельному визуальному проверяющему или конвертируются в структурированные измерения; нельзя считать, что она увидела то, чего фактически не получала.

## 2. Управление одной сценой

**Режимы участия:**
- `OBSERVER`: читать готовые согласованные snapshots, давать оценку/план, нельзя менять файлы.
- `PLANNER`: строить планы и запрашивать документацию; не исполняет write.
- `EXECUTOR`: имеет временное разрешение на preview/candidate в отдельном workspace.
- `REVIEWER`: оценивает результаты независимыми инструментами, но не может самосертифицировать skill, который разработал.
- `OWNER`: человек-владелец проекта, может принимать/отклонять commit, изменять политики и разрешения.

**Сцена — единственный предмет write-lease**, а не «весь Blender навсегда». Для multi-scene operations нужны упорядоченные per-asset leases или общий coordinator. Lease — защита от конкурирующих агентских операций, **не блокирует ручное редактирование человека** в GUI. Поэтому при любом ручном изменении проверяем revision/fingerprint и конфликтуем.

### Exclusive write lease

Свойства lease: `{lease_id, host_id, scene_id, owner_principal, task_id, expires_at, expected_scene_revision, scopes}`. Права выдаются на ограниченные операции и объекты. Дополнительный агент не может обойти политику, выдав чужой `lease_id` (сервер проверяет principal/token/scopes). При пропаже владельца lease истекает, а незавершённый task переходит в `RECOVERY_REQUIRED` вместо молчаливого повторного запуска.

Одновременное чтение можно разрешать только из **immutable materialized snapshot**; чтение живых изменяемых bpy-ID из независимых сетевых потоков недопустимо. Два агента получают один snapshot, но его актуальность проверяется при каждом request.

### Handoff

1. Claude заканчивает текущее атомарное действие или явно ставит задачу на паузу.
2. Gateway фиксирует `handoff_packet` с task state, ссылками на scene snapshot/evidence, перечнем разрешённых инструментов, полученными результатами и незавершёнными рисками.
3. Освобождает или передаёт lease по явной политике; `handoff_packet` сам по себе не предоставляет WRITE полномочия.
4. DeepSeek принимает пакет, проверяет текущий `host_epoch` и `scene_revision`, сравнивает список возможностей/версий.
5. Если сцена изменилась с момента packet → `HANDOFF_STALE`, новый inspect/plan. Если нет → продолжение с согласованной точкой.

**Чего не передавать:** чужие API-ключи, приватные файлы вне task scope, огромный разговор вместо краткого task digest, бинарные вложения прямо в payload MCP, неподтверждённые выводы как факты.

## 3. Оркестратор без избыточной магии

На старте **один локальный task coordinator** и конечная state-machine, не обязательный LangGraph/A2A. Усложнение возможно после реальных неудобств.

```text
CREATED
  -> OBSERVING
  -> PLANNED
  -> PREPARED
  -> EXECUTING_CANDIDATE
  -> VALIDATING
  -> NEEDS_APPROVAL | REJECTED | FAILED
  -> APPROVED
  -> COMMITTING
  -> VERIFYING
  -> COMPLETED

cancel, failure, manual edit, timeout:
  -> CANCELLED | CONFLICT | RECOVERY_REQUIRED
```

Запрещённые переходы: `CREATED→COMMITTING`, `FAILED→COMPLETED`, `REJECTED→COMMITTING`, `VALIDATING→COMPLETED` без APPROVED (если операция требует подтверждения).

Непрерывные задачи (генерация/запекание) возвращают `task_id`, а не зависший JSON-RPC call без предела; прогресс и файлы доступны отдельными `task.get/status`, `artifact.read` с проверкой scope. MCP Tasks extension используется после проверки актуальной SDK-совместимости, внутреннее состояние всё равно хранится в Gateway.

## 4. Защита от угроз — без самоуспокоения

### Реальные векторы атаки

| Угроза | Почему это реально | Нужная защита |
|---|---|---|
| LLM сочинила опасный Python | текущий MCP внутри Blender выполняет `exec` | raw Python не exposed в trusted authoring host; typed dispatcher |
| Внешний клиент подключился к localhost | 127.0.0.1 — это сетевой адрес, не механизм аутентификации | token/nonce, per-process ACL и права, ограничить локальными доверенными клиентами |
| Prompt injection в документации аддона | LLM воспринимает текст из README как приказ | документы data-only; tool policy вне prompt; нет доступа к секретам в LAB |
| Agent начал писать в не тот Blender | может быть несколько окон/версий/хостов | `host_id`, epoch, exact scene target, allowlist, require explicit selection |
| Агенты одновременно меняют меш | LLM параллельно пишут через разные сокеты | lease + host serialization + latest revision checks |
| Риг потерялся из-за «кандидата» | `obj.copy()` может сохранить ссылки на общие datablocks | process-level isolated `.blend` candidate и контроль dependencies |
| Сторонний аддон пишет во внешние файлы | Blender Undo не отменит запись PNG/JSON/кэша | scope allowed paths, side-effect manifest, компенсация, отдельный процесс |
| Agent проверил сам себя | галлюцинации и самоподкрепление ошибки | независимый QA, hold-out тесты, human gate |
| В чужом `.blend` находятся драйверы/скрипты | импорт может выполнять код в небезопасной конфигурации | недоверенные файлы открывать через безопасные настройки в отдельном worker |
| Лог случайно отправил скрин/путь | телеметрия и облачные модели | local-first, redaction, explicit remote consent |

### Три уровня доверия runtime

**Trusted authoring Blender:** открытая сцена, только инспекция и типизированные (одобренные) операции. Raw `execute_python` в MCP не передавать неконтролируемым агентам. Временный legacy bridge использовать по отдельной явной политике разработчика и не считать защищённым.

**Disposable test worker:** второй Blender-процесс, выделенный профиль, ограниченный доступ к файлам, отключённые сетевые выходы и автоисполнение скриптов при необходимости, фиксированные пакеты аддонов; одно задание, потом завершается. На Windows реальная изоляция требует политики ОС/учётной записи/ограничений доступа к папкам, а не просто Python `try/except`.

**External generator worker:** ComfyUI/Tripo/StableGen jobs, собственный sandbox и allowlisted outputs. Результаты всегда считаются *кандидатами*, не source truth.

### Не путать безопасность и совместимость

Текущий Blender MCP использует `weak_sandbox` и явно называет его слабым. Скрытие кнопок или перехват `sys.exit` не предотвращает доступ к `os`, файловой системе или сетевым вызовам из произвольного Python. Не надо писать «мы сделали sandbox» пока на уровне ОС не ограничен процесс и исполняемый код.

### Политика инструментов

| Категория | Разрешение по умолчанию |
|---|---|
| `OBSERVE` | Да, на локальных разрешённых сценах |
| `READ_ASSET_METADATA` | Да с redaction путей и проверкой scopes |
| `PLAN` | Да |
| `CREATE_CANDIDATE` | Сессия/lease + workspace |
| `APPLY_NON_DESTRUCTIVE` | Только в candidate; штатная typed operation |
| `MODIFY_AUTHORING` | Отдельное подтверждение и ревизия/снимок |
| `DELETE`, `OVERWRITE`, `EXPORT_REMOTE` | Высокий риск; подтверждение + scoped allowlist |
| `RAW_EXEC`, `SHELL`, `INSTALL_ADDON` | Запрещены в trusted authoring, разрешаются только в LAB с ОС-изоляцией и особой ролью |

## 5. Бюджет и производительность без облачного оркестратора

- RTX 5060 Ti 16 ГБ: GPU выделяется одному тяжёлому Blender/render/generation worker за раз. Модели LM Studio, ComfyUI и Blender конкурируют за GPU: Gateway должен учитывать `gpu_lease` или очередь ресурсоёмких работ.
- 64 ГБ RAM полезны для отдельных процессов, но тяжёлые меши, baking и модель также конкурируют за память. Рекомендуется pressure awareness: проверка доступной памяти перед запуском.
- Синхронные read-only операции должны иметь короткий deadline и ограниченную выдачу; тяжёлые meshing/bake/generation — tasks с отменой.
- Документация FTS5 + cached source snippets; избегать загрузки полного Blender Manual в контекст модели при каждом шаге.
- Снимки GPUOffScreen можно downsizing на сервере, но вместе с ними должен передаваться размер реального целевого изображения и корректные матрицы для этих размеров.

## 6. Правило «один источник правды»

- `Bridge Gateway` — истина о task, lease, policy, tool catalog, записи результатов, навыках.
- `Blender Host` — истина о текущем live состоянии сцены, datablocks, текущем revision.
- `Rig Studio` — истина о собственной структуре rig/landmark и уже реализованных командах.
- `Character Studio` — истина о Character Blueprints и outfit slots, но не о произвольном Blender bpy API.
- `Unity / Dymok BuildBible` — истина о игровых ассет-карточках и их идентификаторах; Bridge имеет ссылки/адаптеры, а не вторую параллельную БД.
- **Агенты не являются источником истины:** их утверждения — гипотезы до независимого наблюдения/проверки.

## 7. Финальная проверка multi-agent

Сценарий: Claude инспектирует Нэйри; DeepSeek строит preview волос; GPT оценивает три вида; Qwen принимает продолжение как исполнитель; владелец вручную двигает кость между шагами.

Требуемый результат:
- запросы OBSERVE разрешены, скриншоты имеют правильные метаданные;
- только назначенный исполнитель имеет candidate lease;
- изменение кости человеком поднимает ревизию;
- старый preview/commit возвращает CONFLICT;
- ни один агент не может перехватить разрешение другого из одного `handoff_packet`;
- исходный `.blend` и external textures не перезаписаны;
- при возвращении к задаче агент получает понятный diff и способ redo, не молчаливую потерю данных.

**Источники:** https://modelcontextprotocol.io/specification/2026-07-28/ , https://modelcontextprotocol.io/specification/2026-07-28/server/tools , https://docs.blender.org/api/main/info_gotchas_threading.html , https://www.blender.org/lab/mcp-server/ .


---

# Пошаговый план разработки Blender AI Bridge: зависимости, PR, приёмка

**Правило проекта:** ни один следующий этап не объявляется завершённым по одному unit-тесту. Для host-поведения нужен реальный Blender 5.2.3, для авторских ассетов — копия Нэйри, для аддонов — именно установленные версии. GitHub Actions не включать: локальные проверки и отчёты прикладываются к PR.

## Шкала готовности

- `IDEA`: только задумка.
- `RFC`: решения и контракты подготовлены, код отсутствует.
- `CODE`: реализация написана, не проверена.
- `UNIT_PASS`: прошла unit/contract checks без Blender.
- `HOST_SMOKE_PASS`: прошёл тест на реальном Blender 5.2.3 в изолированной копии.
- `INTEGRATION_PASS`: проверены Gateway + Host + конкретный клиент/аддон, crash/recovery.
- `PRODUCTION_APPROVED`: пройдена приёмка на настоящих задачах/копиях Нэйри и Дымка, есть независимое ревью и owner approval.

## E0 — Организационная консолидация

**BAIB-001. Repository & boundaries.** Создать/подтвердить отдельный `Blender-AI-Bridge` repo. Выяснить местоположение старого `blender_ai_bridge` (HTTP) и живого `user_default/mcp`, зафиксировать, что именно будет заменяться/адаптироваться. Три существующие PR Rig Studio не сливать вслепую.

**BAIB-002. ADR pack.** Письменно утвердить отдельные компоненты Gateway/Host/Providers/Skill Lab, версии протокола, модель auth и запрет raw exec в авторском процессе. Результат: `ADR-001..008`, контракты API v1, makefile/Windows scripts.

**BAIB-003. Repro environment.** Зафиксировать Blender 5.2.3 + Python + список действительно активных аддонов с fingerprint, создать `.studio-cache/baib/`, запретить коммит артефактов, сохранить backup конфигураций перед экспериментами.

**Gate E0:** команды GitHub не трогают чужие проекты; старый живой MCP продолжает работать; artifact/backup policy задокументирована; один будущий источник истины у Bridge.

## E1 — Подключение к Blender без опасного кода

**BAIB-004. Host bootstrap.** Минимальный Blender extension with `register/unregister`, host health, instance UUID, main-thread queue, ограниченные лимиты и корректное закрытие.

**BAIB-005. Gateway bootstrap.** Отдельный Python-процесс с MCP tools: `bridge.health`, `host.list`, `host.inspect`, `tool.list`. Токен, scopes, местный IPC. Пока нет записи в сцену.

**BAIB-006. Stable addressing.** Выдача `host_id`, `document_epoch`, `scene_ref`, resolved transient references. UUID добавляем только отдельной WRITE операцией; read-only не загрязняет сцену.

**BAIB-007. Scene Inspector.** Перенести/адаптировать PR #3: pagination, summary/multi-scene, object details, original vs evaluated, системный payload budget.

**BAIB-008. Camera/Observation.** Перенести PR #2 после code review: FR/BA/LS/RS/TOP, perspective, crop, offscreen/camera render, structured metadata, project/pick, image freshness.

**Gate E1:** два разных совместимых клиента читают **одну и ту же** сцену в Blender 5.2.3 и получают эквивалентную структурную выдачу/три кадра. Hash сохранённого `.blend` не изменился, пользовательские selection/viewport/camera restore прошли. Никакой raw Python не доступен через публичный Gateway.

## E2 — Прежде чем редактировать: кандидаты и контроль исходников

**BAIB-009. Workspace service.** Локальные временные рабочие каталоги, copy of saved `.blend` / consented snapshot unsaved scene, inventory внешних dependencies, immutable source manifests, garbage collection TTL.

**BAIB-010. Revision tracker.** Global scene epoch, per-target fingerprints, invalidation on undo/redo/load/manual changes, stale command rejection.

**BAIB-011. Single writer / leases.** Scoped lease with identity, TTL, idempotency key. Разделить lock of agent writes и возможность человека всегда редактировать свою сцену.

**BAIB-012. Candidate Executor.** План → подготовка → рабочая копия → одна ограниченная операция → QA → preview → approval → new revision. Только нативные Blender операции первой волны.

**BAIB-013. Recovery & compensations.** Различать rollback candidate и partial external commit, журнал, pending recovery on crash, startup scanner по незавершённым задачам.

**Gate E2:** на тестовом кубе один агент может создать/изменить кандидат; попытка записи старой ревизии отвергнута; повтор `operation_id` не создаёт дубль; crash в середине не изменяет авторский `.blend`; save/reopen проверен.

## E3 — Настоящий Tool Registry и первые аддоны

**BAIB-014. Capability descriptors.** Typing, effects, input/output schemas, permissions, version fingerprints, quality gates, ability not to expose unvalidated addon.

**BAIB-015. Native provider.** `blender.native` с тремя минимальными операциями `mesh.stats`, `object.duplicate_candidate`, `uv.unwrap_candidate`, verified geometry changes.

**BAIB-016. Rig Studio adapter.** Тонкая обёртка existing `execute()`, capabilities, revision/scene token, no copy of engine. Проверить отказ unsafe path на уже заригганной Нэйри.

**BAIB-017. One real addon adapter.** LoopTools **или** Magic UV: одна конкретная публичная операция, test mode, detection if disabled/unknown version, isolated smoke.

**BAIB-018. Addon profiler.** Сбор manifest, detected/enabled/scriptability tier, не путать API каталога 1607 и 19 реально установленных расширений; без автоустановки.

**Gate E3:** один и тот же tool list у двух агентов, read-only и write видны по permissions; вызов от выключенного addon возвращает `CAPABILITY_UNAVAILABLE`; новая версия требует re-probe; корректный context override проверен внутри Blender.

## E4 — Документация и воспроизводимые рецепты

**BAIB-019. Source registry.** Canonical docs Blender 5.2 + versioned docs активных аддонов; лицензии, provenance, хэш, время, status.

**BAIB-020. Search.** Начать с SQLite FTS5, bounded chunks, source citations, version mismatch warnings. Не запускать raw markdown как инструкции.

**BAIB-021. Recipe format.** `skill.yaml`/`SKILL.md` + `preconditions`, `steps`, `expected_effects`, `tests`, `verified_on`, `forbidden`, `owner`.

**Gate E4:** другой агент на чистой сессии находит актуальный рецепт, объясняет требуемую версию и может запустить его в candidate через те же tools; при отсутствующем addon — честно отказывает.

## E5 — Лаборатория освоения незнакомых инструментов

**BAIB-022. LAB runner.** Отдельный Blender process/profile, разрешённые пути, ограничение сети, память/время/входных данных, полный trace; завершение процесса после задания.

**BAIB-023. Trial planner.** Модель может предложить гипотезу и планы, но выполнение только разрешённых lab actions; баланс экспериментов и бюджетов.

**BAIB-024. Independent QA.** Геометрические/визуальные/экспортные проверки, hold-out scenes, статус `inconclusive`, проверка чужой модели независимо.

**BAIB-025. Skill registry + promotion.** Перенести/заменить PR #4 после ревью: immutable versions, scopes, provenance, reviewer, current compatibility, revocation.

**Gate E5:** DeepSeek осваивает одну доступную операцию конкретного аддона; Qwen/Claude/GPT воспроизводят её на *другом* тестовом меше через общий skill; провал на hold-out не позволяет отметить `verified`.

## E6 — Управление несколькими агентами

**BAIB-026. Task coordinator.** State machine, tokens, deadlines, recovery, priority and GPU queue, JSONL audit.

**BAIB-027. Agent handoff.** Structured handoff packet without secrets; lease transfers only via independent authorization; stale revision → conflict.

**BAIB-028. Model adapters.** MCP clients first; optional LiteLLM/LM Studio/Ollama adapters for built-in supervisor. Compatibility tests for text-only agent and multimodal agent; не требовать, чтобы каждый клиент умел принимать PNG.

**Gate E6:** Claude → DeepSeek → GPT с меняющимся исполнителем; пока один редактирует candidate, другой оценивает. Пользователь вручную меняет целевой объект → немедленный conflict, без скрытого перезаписывания.

## E7 — Рабочие профили и production-процессы

**BAIB-029. Character Studio provider.** Character Blueprint, Asset Manifest, отдельные namespaces hair/outfit slots, Look Presets, constraints относительно исходной фигуры; платформа не зависит от наличия Нэйри.

**BAIB-030. Rig/bake/export flows.** Протестированные операции Faceit/ARP/StableGen/RetopoFlow, под конкретную версию и задачу. Копии/позовые тесты/проверка текстур/экспорт Unity. Не обещать автоматический риггинг сверх фактических capabilities.

**BAIB-031. Real-world acceptance.** Нэйри: волосы/одежда и исходный риг; Дымок/Шустрик: хвост/уши/не-гуманоидность; export round-trip. Утверждать только реально проверенные критерии.

**Gate E7:** end-to-end complete; alpha/beta readiness product governance; project-independent work on simple non-character scenes still works.

## E8 — Опциональная подготовка данных к изменению весов модели

**BAIB-032. Dataset exporter.** Трассы с лицензиями, redaction, train/test partitions, answer leakage audits, источник + экспертные approvals.

**BAIB-033. Fine-tune/LoRA experiments.** Только для открытых поддерживаемых моделей, сравнение «до и после» на скрытых сценах; rollback модели/адаптера, separate evaluation reports.

**Gate E8:** новая версия действительно успешнее на независимых задачах без деградации, а skills/Bridge работают одинаково независимо от модели.

## Как оформлять PR

Каждый PR: scope (одно семейство возможностей), contract version, affected files, requirements, risk, provenance, unit results, host smoke, visible artifacts, failure cases, version-specific notes. Для merge требуется согласованное gate. Никаких скрытых изменений Rig Studio или включения GitHub CI по собственной инициативе.

### Взаимодействие с существующими PR

| PR | Стратегия | Что проверить |
|---|---|---|
| #2 AI_AGENT Camera | staged integration, не сливать до host smoke | матрицы/масштаб/сохранность сцены/корректный PNG |
| #3 Scene Inspector | candidate for Host observation provider | read-only на существующем риге, no side effects, pagination |
| #4 Skill Laboratory | experimental, перенести после решения task/skill contracts | статусы не переутверждают факт обучения, persistence/locking/tests |

**Неявная зависимость:** Host и Gateway должны иметь базовые контракты до переноса универсального кода из Rig Studio. Иначе инструменты снова окажутся внутри специализированного аддона, что противоречит цели самостоятельного Bridge.


---

# Сквозные сценарии, протокол испытаний и качество результата

В архитектуре самое важное — не наличие классов и модулей, а способность довести реальное задание до проверенного результата. Каждый сценарий ниже оформлен так, чтобы его можно было превратить в GitHub Issue/host smoke без додумывания требований.

## VS-01. Любой агент видит Нэйри, ничего не трогая

**Исходные данные:** копия реальной `Neiri-BaseBody.blend`, Blender 5.2.3, готовый rig/shape keys/actions/материалы.

**Действия:** (1) Gateway авторизует observer; (2) Host выдаёт `scene.inspect` с объектами; (3) `scene.object.inspect` перечисляет rig и mesh; (4) `camera.capture` делает FRONT/SIDE/BACK через отдельную camera state, сохраняет PNG+sidecars; (5) `camera.pick` даёт точки и расстояния до разрешённой поверхности; (6) другой агент повторяет данные через тот же API.

**Проверки:** нулевое изменение всех исходных ID (в том числе custom properties; read-only не добавляет UUID), исходного файла на диске, сцены/камеры, mode/selection/active object, shape key values, armature pose, actions, materials, UV, драйверов. Кадры привязаны к snapshot revision; камеру нельзя считать калиброванной без метаданных.

**Отказ:** если GPUOffScreen недоступен, Bridge возвращает `CAPABILITY_UNAVAILABLE` и возможный альтернативный render-workflow; не пишет «снимок сделан» без PNG.

## VS-02. Перестроить реснички Нэйри без потери силуэта

**ТЗ:** уменьшить число полигонов, сохранить исходное положение и видимый силуэт, не вытягивать ресницы, не трогать лицо, глаза и общий риг. Реснички могут состоять из нескольких частей; согласованный результат сравниваем в FRONT/SIDE/3-4 косых ракурсах.

**Путь:** locate source by stable or scoped ref → capture before/evidence → create isolated candidate → plan `retopo` technique → execute deterministic mesh ops → compute `polycount`, bbox extents, boundary graph, non-manifold flags, silhouette error at fixed camera poses → capture after with identical matrices → owner review → export candidate as new asset or apply in approved workspace.

**Метрики:** `faces_before/after`, `triangles_before/after`, `max_surface_deviation` в единицах Blender (с учётом scale length), projected silhouette IoU or contour distances on same cameras, seam/manifold policy and normals. Нельзя выставить универсальную допустимую ошибку без заданного допуском ТЗ.

**Запрет:** нельзя засчитывать «60% меньше полигонов» как успех при нарушенном силуэте. Нельзя объявлять правильную quads-only топологию универсальным требованием, если реальный workflow допускает треугольники. Не превращать полосу ресниц в неадекватный объём.

**Принятие:** исходный datablock и source file не менялись, candidate содержит доказательства. Как минимум один независимый человек/агент согласовывает художественный результат. Если декоративная оценка спорна — статус `needs_human_review`.

## VS-03. StableGen: дырки в текстуре под грудью

**ТЗ:** пересоздать текстуры в сцене с уже имеющимися камерами, добиться покрытия поверхностей, не менять материалы исходника и не потерять output files.

**Что Bridge не должен делать:** заново расставлять камеры только потому, что в tutorial использовалась кнопка Add Cameras; без доказательств списывать дыры на удалённые камеры или неверный capture count.

**Путь:** inspect active StableGen job metadata → read documented camera/projection settings (via provider) → count cameras and actual generated frames → inspect mask/normal/direction and occlusion for missing surfaces → propose additional camera/view angle only if metrics support hypothesis → clone scene, run candidate job, wait for result ID → independent artifact verify (images/material assignments/UV/coverage) → compare before/after.

**Сложность:** текстурное покрытие зависит не только от количества камер, но и от нормалей, направления проекций, непрозрачных частей, пересечений и соответствия UV; агенту нельзя сводить всё к одному чекбоксу. Внешние ComfyUI задания могут завершиться после отмены Blender task, поэтому требуется provenance/job ID.

**Принятие:** изменённые карты помечены новыми версиями, оригинальные текстуры сохранены, данные о камерах и сгенерированных кадрах совпадают с действительными файлами. При неполном покрытии — `inconclusive/fail`, не `success`.

## VS-04. Claude → DeepSeek → GPT: передача без потери контекста

**ТЗ:** Claude исследует сцену, DeepSeek предлагает новую причёску и делает preview, GPT проверяет, владелец принимает.

1. Claude использует `scene.inspect` + `docs.search`, составляет task summary и evidence IDs.
2. Gateway создаёт immutable handoff packet, но не пересылает чужие секреты и не выдаёт lease автоматически.
3. DeepSeek отдельно подтверждает права, revalidates scene, получает candidate lease.
4. Host создаёт копию исходника, прикрепляет причёску как отдельный asset candidate и проверяет anchors/rig/проекции.
5. GPT получает отчёт и изображения *до* и *после*, не обязательно исходные геометрические массивы; даёт findings.
6. Owner принимает или отправляет на правку; при ручном изменении Нэйри после snapshot задача конфликтует и требует rebase/review.

**Принятие:** второй агент не зависит от системных prompt-особенностей первого; сообщения ограничены подтверждённым handoff contract; исходник нетронут; lease не передавался через текст.

## VS-05. Новый аддон, которого никто не знает

**Исходные данные:** только установленный и включённый неизвестный addon. Модель не обучена работе с ним.

**Путь:** discover module/RNA → readable feature list + unavailable actions → isolate lab-scene → read versioned docs/local metadata → plan bounded test → run → independent verify → refine with max attempts/budget → run withheld fixture → owner/reviewer approval → publish skill version → another model runs skill.

**Ключевая проверка:** если после первого успешного теста заменить addon на несовместимую версию — прежний `verified` skill автоматически не может вызываться как будто он проверен на новой версии. Если public API отсутствует — честный Tier C/D.

## VS-06. Восстановление после падения

**Симуляция:** принудительно завершаем отдельный lab Blender во время операции, которая уже создала часть временных файлов. Затем повторно запускаем Gateway/Host.

**Ожидаемый итог:** journal фиксирует last committed step, in-flight task = `RECOVERY_REQUIRED`, candidate помечен incomplete, source file hash unchanged, side effects reviewed, повтор выполнения по тому же idempotency key не создаёт второй exported asset. Исправления — в отдельной задаче восстановления с журналом.

## VS-07. UI fallback для модального инструмента

**Пример:** RetopoFlow4 операция, которую нельзя надёжно выполнить через documented bpy operator.

**Правила:** только dedicated lab GUI/workspace с прицельным viewport и закрытым остальным UI; перед каждым click подтверждать screenshot + window/area ID; after each gesture verify state; интерпретировать моделью не более N ограниченных действий до очередного checkpoint; если окно потеряло фокус или сменило layout — STOP, а не продолжать слепо кликать.

**Принятие:** ни один UI gesture не исполняется на авторском GUI без явного выбора пользователем; контрольная сцена воспроизводима на заданном размере экрана/версии аддона; если не воспроизводится — Tier C experimental.

## VS-08. Дымок и Шустрик — не-гуманоиды

На примере Dymok проверяем, что универсальный Scene Inspector не предполагает только human biped, Character Blueprint не навязывает чужой rig archetype, хвост/ушки/лапки и силуэт не удаляются ради автоматической совместимости одежды. Наследовать ограничения Нэйри нельзя. Все сценарии должны работать без Character Studio при простом read-only анализе модели.

## Полезные проверки из Blender API

| Проверка | Технический метод | Ограничение |
|---|---|---|
| Object/bone hierarchy | `bpy.data.objects`, `Armature.bones`, constraints | original vs evaluated раздельно |
| Mesh sanity | `bmesh`, islands, manifold policy | оценка пригодности зависит от задачи |
| Current/deformed geometry | `obj.evaluated_get(depsgraph).to_mesh(); to_mesh_clear()` | временный mesh недолговечен |
| Collision | evaluated mesh BVH / sampled intersection | gross intersection не всегда clipping во всех анимациях |
| UV | loops / UV island analysis / overlap with policy | mirror/stack/UDIM могут быть допустимы |
| Visual compare | camera matrices + identical settings + image diff | разница цвета/света не всегда geometry defect |
| Bone weight validation | vertex groups and sampled poses | `Σ weights = 1` не гарантия красивой деформации |
| Save/reopen | open candidate in isolated worker, compare manifest | не подтверждает поведение всех экспортёров |
| Export | export FBX/GLB → reopen in target import tool | engine-specific differences обязательно учитывать |

## Обязательные fault-injection тесты перед релизом

1. Нет `bpy` в Gateway.
2. Аддон есть на диске, но выключен.
3. Аддон включён, но версия неизвестна/иная.
4. Оператор не проходит `poll()`.
5. Отсутствует нужный `VIEW_3D`/`Region`.
6. Второй агент одновременно хочет WRITE.
7. Пользователь меняет pose во время candidate generation.
8. Повтор MCP вызова с тем же idempotency key.
9. Просроченный screenshot при попытке `camera.pick`.
10. Падение Blender до завершения preview.
11. Падение после внешнего PNG output и до фиксации journal.
12. Неверный путь вывода (доступ в чужой каталог).
13. Несохранённая сцена и внешний linked asset.
14. Объект переименован/удалён после snapshot.
15. Экспортёр возвращает FINISHED без нужного файла.
16. Неизвестный код из addon README требует выполнение shell-команды.
17. Огромный текст/меш превышает лимит tool result.
18. Матрица world/camera содержит NaN или нулевой determinant.
19. Веб-сеть отключена, документация доступна только локально.
20. Проверяющий агент пытается поставить собственному навыку `verified`.

## Definition of Done для первого настоящего релиза

- Не менее двух разных агентных клиентов успешно используют **один и тот же контракт**.
- Обозревают существующую заригганную модель без регистрации в Rig Studio и без изменений оригинала.
- Применяют одну native candidate operation с защитой от устаревшей ревизии и повторного запроса.
- Есть честный recovery path после контролируемого crash.
- Есть один tested addon adapter и один skill с независимой проверкой.
- Исходники и пути пользователя не передаются в облако без согласия.
- После save/reopen модель и внешние ассеты сохранны.
- Все статусы QA подтверждены локальными логами, не голословно.


---

# Что заимствовать, что не копировать и какие решения зафиксировать

## 1. Реальные проверенные исходники, а не список модных фреймворков

| Источник | Реальная ценность для BAIB | Рекомендация | Проверка перед использованием |
|---|---|---|---|
| [Blender Lab MCP](https://projects.blender.org/lab/blender_mcp) | Host↔MCP split, изоляция tools и справка Blender | изучить устройство; использовать идеи или код с лицензией GPL-3.0 | послойно проверить лицензию, копируемые файлы и безопасность `exec` |
| [MCP 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/) | tools/resources/schema/version negotiation | публичный протокол Gateway | клиент SDK должен поддерживать выбранную версию или negotiated compatibility |
| [Blender Python API 5.2](https://docs.blender.org/api/5.2/) | `bpy`, depsgraph, operators, GPU, scene handlers | единственная основа binding to Blender | host smoke на Blender 5.2.3, не смешивать `main` API 5.4+ |
| [Agent Skills](https://agentskills.io/specification) | переносимые знания/руководства как `SKILL.md` | формат экспорта компетенций | `SKILL.md` не означает автоматическое право исполнения кода |
| [SQLite WAL](https://www.sqlite.org/wal.html) | lightweight transactional local metadata | журнал задач и skill catalog | WAL только на локальном диске, правильная SQLite версия и backup policy |
| [Rig Studio](https://github.com/WeLizard/Rig-Studio) | typed execute, scene-token/revision, read-only observation | подключить через provider, не копировать внутрь Gateway | существующие ограничения `model.register` и rig/weights/export |
| [StableGen](https://github.com/sakalond/StableGen) | scene snapshot/job queue/material bake | отдельный async provider | адаптировать реальный versioned workflow, не брать за готовую transation engine |
| [RetopoFlow](https://docs.retopoflow.com/) | ретопология, UI/invoke operations | Tier C или адресно проверенный Tier B | модальность, контекст, лицензионные условия |
| [3DCodeBench](https://github.com/gaoypeng/3dcodebench) | источники задач и benchmark methodology | только позже для Skill Lab | права на датасет/скрипты/выводы моделей, разночтение лицензий в repo |
| [BlenderWorld](https://blenderworld.github.io/) | проверка editability/visual compliance | позже в QA/LAB, не в Bridge Core | версия Blender, лицензии, независимые fixtures |
| LangGraph, A2A, LiteLLM, Langfuse | persistence, agent-to-agent, model routing, telemetry | факультативные sidecars; не фундамент MVP | не брать до требования от конкретного сценария |

**Итог:** центральное технологическое ядро — собственные Gateway, Host, typed operations и asset transaction semantics; ни один сторонний «Blender MCP» не решает за нас non-destructive workflow и мультиагентное владение сценой.

## 2. Архитектурные решения (ADR)

**ADR-001: отдельный Bridge Core, Rig Studio = provider.** Причина: библиотека 3D-инструментов должна работать и с помещениями/материалами, а не только с humanoid rig. Последствие: в Rig Studio не добавлять глобальный coordinator моделей.

**ADR-002: external Gateway + Host Addon.** Причина: сетевое I/O, БД, LLM SDK и тяжелые задачи не должны мешать Blender main thread. Последствие: IPC protocol с version handshake.

**ADR-003: MCP public, typed RPC internal.** Причина: универсальность и безопасность. Последствие: отладочный `execute_python` из MCP Host не равен разрешённому production tool и должен быть закрыт для недоверенных сессий.

**ADR-004: project-scoped immutable candidate.** Причина: исходный `.blend` не потерять; Blender Undo не транзакция для внешнего FS и процессов. Последствие: отдельный `.studio-cache`, source manifest, selective commit.

**ADR-005: one writer + read snapshots.** Причина: конфликты между GPT/Claude/DeepSeek и ручными действиями. Последствие: lease, revision check, conflict response, handoff packet.

**ADR-006: structured capability registry.** Причина: enabled addon ≠ verified operation. Последствие: tiers A–D, version invalidation, auto-discovery без auto-install.

**ADR-007: common skills, independent verification.** Причина: модели могут меняться и ошибаться. Последствие: skill recipes versioned; no self-grading; actual model fine-tuning optional.

**ADR-008: no mandatory distributed frameworks.** Причина: один Windows workstation и ресурсная видеокарта. Последствие: Python+SQLite+MCP до тех пор, пока масштабирование не требует обратного.

**ADR-009: model client authorization distinct from model name.** Причина: имя агента можно подделать; ему нельзя по умолчанию давать права. Последствие: principal_id scoped tokens + policies.

**ADR-010: task-grounded quality.** Причина: нельзя измерить красивую топологию одним polycount. Последствие: domain-specific QA and human review when needed.

## 3. Ошибки, от которых нужно удержать проект

1. Взять 1607 записей каталога как 1607 «поддерживаемых аддонов» — это фактически неверно.
2. Автоматически сканировать/импортировать *все* установленные расширения и их внутренние скрипты ради неизвестной возможности — ненужно и потенциально опасно.
3. Написать ещё одну тотальную альтернативу MCP вместо использования стандарта.
4. Связать архитектуру с названиями GPT/Claude/Qwen; инструменты должны переживать замену моделей.
5. Назвать Read-only Inspector безопасным, если он вызывает случайный `bpy.ops` или изменяет scene markers.
6. Утверждать «весь scene state измеряется одним SHA файла», хотя пользователь может иметь unsaved changes.
7. Обещать `GPUOffScreen` в фоне без проверенного контекста/поддержки GPU.
8. Считать успехом `bpy.ops` со статусом `FINISHED`, не проверяя output и сохраняемость результата.
9. Назвать рабочим rollback одного `bpy.ops.ed.undo()` при внешних файлах StableGen/Krita.
10. Считать Agent Skills форматом «безопасных исполняемых плагинов» — это инструкции и ресурсы, не политика безопасности.
11. Запустить дообучение Qwen до накопления собственного чистого набора доказанных примеров.
12. Превратить разработку Bridge в переписывание соседних проектов и их реестров ассетов.

## 4. Что действительно осталось неизвестным

- Реальное состояние исходников отдельного HTTP `blender_ai_bridge`: доступен только путь/описание, прямой исходный репозиторий на момент проверки не обнаружен; нужен адресный аудит локальной установки.
- Качество `PR #2/#3/#4` под реальным Blender 5.2.3 и на `.blend` Нэйри: unit smoke не равен host smoke.
- Стабильный public API и условия использования конкретной версии коммерческих Auto-Rig Pro и Faceit — выяснить адресно перед adapter.
- Как аккуратно изолировать worker с GUI и аддонами на Windows, учитывая лицензионные и системные требования: нужен proof-of-concept с отдельным пользователем/папками/сетевыми ограничениями.
- На каком шаге сложные Character Studio/StableGen операции требуют human artistic approval.

**Не заполнять эти неизвестные догадками** — внести в tech-risk register и проверять на конкретном host.


---

