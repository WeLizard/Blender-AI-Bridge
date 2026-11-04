# Blender AI Bridge — инженерная архитектура v1.0

**Дата:** 4 ноября 2026 года  
**Статус:** целевая архитектура и исполнимый план; **не заявление о готовности программного продукта**.  
**Приоритет:** построить самостоятельный, model-agnostic Blender AI Bridge, а не собирать отдельные несвязанные инструменты.  
**Базовый хост:** Blender 5.2.3 LTS / Windows 11.  
**Режим работы:** локальный, один авторский Blender, отдельные изолированные тестовые копии, без GitHub Actions по правилам проекта.

---

## 0. Вывод и чёткая цель

**Blender AI Bridge (BAIB)** — это **управляющая и проверяющая платформа между ИИ-агентом и Blender**, способная обслуживать GPT, Claude, DeepSeek, Qwen, GLM и других совместимых клиентов. Система не привязана к конкретному API модели, не предполагает, что модель знает Blender, и не даёт неопознанному агенту неограниченное исполнение Python в авторской сцене.

Целевой жизненный цикл:

`observe → discover → understand → plan → preview/candidate → validate → approve → commit → verify → record → (replay/learn)`.

Принципиальные решения:

1. **Bridge Core — отдельный проект.** Rig Studio — провайдер риггинга; Character Studio — клиентский модуль для персонажей; StableGen — отдельный провайдер текстурирования; MCP — протокол, не сама архитектура.
2. **Внешний контракт типизированный.** Один и тот же Tool ID, JSON Schema, политика прав, результаты и коды ошибок для всех агентов.
3. **Читают многие, пишет один.** Одновременные запросы чтения допустимы в рамках согласованного снимка; изменения сцены сериализуются, привязываются к ревизии и требуют права записи.
4. **Авторские данные по умолчанию неизменяемы.** Рискованные процедуры выполняются на копии/кандидате, а не в исходнике. Для межаддонных операций нельзя полагаться на единый Blender Undo.
5. **Освоение инструмента ≠ дообучение весов.** Сначала документация и исследование API, затем эксперимент в лаборатории, проверка, публикация навыка; SFT/LoRA — позже, когда появится корректный лицензированный датасет.
6. **Результат должен быть доказан.** «Команда не упала» недостаточно: нужны метрики, снимок, ссылки на артефакты, отчёт проверок и оценка того, что действительно установлено.

### Чего нет в MVP

Не начинаем с обучения новых весов моделей, с создания собственного 3D-генератора, сложного интерфейса, поддержания 1607 расширений Blender, полной автоматической ретопологии или универсального автомата риггинга. Всё это будет опираться на Bridge, но **не является его фундаментом**.

---

## 1. Фактическая отправная точка (не перепутать с планируемым)

Из имеющегося GitHub `WeLizard/Rig-Studio` и манифеста окружения:

| Имеется сейчас | Значение для проекта | Ограничение |
|---|---|---|
| Blender **5.2.3 LTS** через Steam | Основная цель host smoke | На другой версии API и аддоны могут отличаться |
| Активный `bl_ext.user_default.mcp`, localhost TCP `9876` | Рабочий канал агента → Python Blender | Принимает произвольный Python; небезопасен как публичный multi-agent contract |
| Старый `blender_ai_bridge` HTTP (отключён в основном Blender) | Имеется второй опыт transport/discovery | Не считать тем же сервером; не включать параллельно без аудита |
| `rig_studio/ai_bridge/` | Локальная копия имеющегося MCP-моста | Не превращать Rig Studio в владельца всей платформы |
| `rig_studio/adapter.py` и API Rig Studio | Контрактированное выполнение собственных операций Rig Studio | Поддержка готового заригганного персонажа ограничена |
| `live_view.py`, `agent_view.py`, `view.py` | Реальное наблюдение и проекция координат | Надо отделить универсальный Scene Observer от Rig Studio character-specific API |
| PR **#2** AI_AGENT Camera | Первый прототип камеры | Draft; Blender host smoke ещё не доказан |
| PR **#3** Scene Inspector | Прототип read-only анализа произвольного рига | Draft; не проверен на живой сцене |
| PR **#4** Skill Laboratory | Эксперимент базы навыков и тестов | Не готовый runtime-оркестратор |

**Сразу отметить в GitHub:** `PR #2/#3/#4` — **раздельные экспериментальные источники**. Не объединять их вслепую друг с другом или с `main`: провести контрактное ревью и интеграционную проверку, затем вынести универсальное в Bridge Core.

### Аддоны, реально заявленные активными

- **Риггинг / персонажи:** Auto-Rig Pro, Faceit, Rigify, ShapeKeyWrap, Vertex Group Assistant.
- **Ретопология / моделирование:** RetopoFlow 4, PolyQuilt Fork, BSurfaces, EdgeFlow, LoopTools, ND, TinyCAD, Half Knife.
- **Материалы / UV:** Magic UV, TexTools, Material Combiner.
- **Волосы и работа с референсами:** Anime Hair Maker, Tripo3D Bridge.
- **Связи / текстуры:** PaintBridgeKrita, StableGen (отдельный dev repo).
- **UCUPaint** присутствует в каталоге неактивных расширений, поэтому **не объявлять включённым или доступным без live-probe**.

Список из **1607** записей — каталог Blender Extensions, **не 1607 установленных аддонов**. Для регистрации инструмента недостаточно найти папку или имя: нужны активность, версия, вызываемый API, доступный контекст и успешный smoke-тест.

**Новый самостоятельный GitHub-репозиторий Blender AI Bridge на момент проверки среди доступных не обнаружен.** Создание репозитория — организационный шаг P0; до него эти документы не должны бездумно менять scope Rig Studio.

---

## 2. Топология системы — только необходимые компоненты

```text
                      ┌──────────────────────────────────────┐
                      │ Пользователь / редактор / автоматизация│
                      └─────────────────┬────────────────────┘
                                        │
            ┌───────────────────────────┴───────────────────────────┐
            │ GPT / Claude / DeepSeek / Qwen / GLM / другой клиент │
            │ разные LLM SDK, но один Tool Contract (MCP)         │
            └───────────────────────────┬───────────────────────────┘
                                        │ MCP / локальный API
                         ┌──────────────▼─────────────────┐
                         │ Blender AI Bridge Gateway     │  ВНЕ Blender
                         │ auth | sessions | permissions │
                         │ tool registry | task journal  │
                         │ arbitration | validation      │
                         │ knowledge | skill library     │
                         └──────────────┬─────────────────┘
                                        │ локальный защищённый IPC
                         ┌──────────────▼─────────────────┐
                         │ Blender Bridge Host Add-on    │  ВНУТРИ Blender
                         │ main-thread queue            │
                         │ scene inspector | camera     │
                         │ typed execution | revisions  │
                         │ candidate | verify | restore │
                         └──────────────┬─────────────────┘
                                        │ зарегистрированные провайдеры
               ┌────────────────────────┼─────────────────────────┐
               ▼                        ▼                         ▼
          Blender bpy              Rig Studio                Addon adapters
          modeling/UV              rig/weights              ARP/Faceit/StableGen
          materials/export         own execute API          RetopoFlow/MagicUV...
               └────────────────────────┼─────────────────────────┘
                                        ▼
                           Controlled scene / work copy

                 Knowledge Base + Skill Lab + Artifacts
                 (вне сцены; общий для всех агентов)
```

### Почему именно два исполняемых слоя

**Gateway (отдельный локальный Python-процесс)** отвечает за сетевой протокол, авторизацию, задачник, права, хранение знаний и учёт моделей. Он не импортирует `bpy` и продолжает работать, даже когда Blender перезапущен.

**Host Add-on (Blender)** отвечает только за доступ к данным Blender, выполнение конечных типизированных операций и сбор доказательств. Все вызовы, изменяющие `bpy`, идут в **главном потоке Blender**. Никакого прямого вызова `bpy` из web/server thread.

Это не два альтернативных моста. **Gateway + Host составляют один продукт Blender AI Bridge**; протокол обмена между ними закрыт версией и тестами.

### Границы компонентов

| Компонент | Владеет | Не должен владеть |
|---|---|---|
| Gateway | sessions, tool schemas, auth, tasks, leases, audit, skill metadata | мешами, ригом, Blender-контекстом |
| Host | scene state, camera, executor, provider calls, verification | выбором LLM, общей памятью навыков |
| Rig Studio | joint landmarks, rig candidates, свои ревизии и проверки | маршрутизацией всех инструментов Blender |
| Character Studio | character blueprints, одежда, волосы, presets, слоты | универсальным протоколом управления Blender |
| Addon Provider | проверенным набором операций конкретной версии аддона | правами пользователей, обходом save/rollback |
| Skill Lab | тест-кейсами, доказательствами, состояниями навыков | свободным `exec` в авторской сцене |

---

## 3. Структура будущего репозитория

```text
blender-ai-bridge/
├─ README.md
├─ pyproject.toml                    # Gateway/CLI dependencies
├─ blender_manifest.toml             # host extension release packaging
├─ src/baib/
│  ├─ gateway/
│  │  ├─ mcp_server.py                # stdio MCP; local HTTP opt-in
│  │  ├─ sessions.py                  # agent identity, permissions, active instance
│  │  ├─ arbitration.py              # exclusive write lease
│  │  ├─ tool_registry.py            # provider registry + JSON Schema
│  │  ├─ dispatcher.py               # request validation, routing, job handling
│  │  ├─ store.py                    # SQLite journal/tasks/capability snapshots
│  │  └─ artifact_store.py           # screenshots, reports, hashes
│  ├─ protocol/
│  │  ├─ messages.py                 # versioned request/response
│  │  ├─ errors.py
│  │  ├─ permissions.py
│  │  └─ contracts/                  # JSON Schema, golden fixtures
│  ├─ knowledge/
│  │  ├─ index.py                    # SQLite FTS5 over licensed/versioned docs
│  │  └─ retrieval.py
│  ├─ skills/
│  │  ├─ manifest.py
│  │  ├─ runner.py
│  │  ├─ verifier.py
│  │  └─ registry.py
│  └─ cli.py
├─ host_addon/
│  └─ blender_ai_bridge/
│     ├─ __init__.py
│     ├─ host_server.py               # loopback/IPC and main-thread queue
│     ├─ scene_inspector.py
│     ├─ scene_revision.py
│     ├─ camera.py
│     ├─ executor.py
│     ├─ transaction.py
│     ├─ provider_registry.py
│     └─ providers/
│        ├─ blender_core.py
│        ├─ rig_studio.py
│        ├─ stablegen.py
│        └─ addon_adapters/
├─ tests/
│  ├─ unit/
│  ├─ contracts/
│  ├─ blender_host/
│  ├─ integration/
│  ├─ failure_injection/
│  └─ fixtures/
├─ scripts/
│  ├─ smoke_host.py
│  └─ package_extension.py
├─ docs/
│  ├─ architecture/
│  ├─ security/
│  ├─ api/
│  ├─ addon-providers/
│  ├─ skill-lab/
│  └─ adr/
└─ .studio-cache/                # ignored; actual large caches on F:\
```

**Замечание по упаковке:** файлы host-аддона и код сервера собираются раздельно. Структура пути — проектное предложение, не заявление о готовом package layout Blender Extensions. Нужно выбрать один способ локального install/update, не требующий копировать код вручную в несколько extension repositories.

---

## 4. Контракт инструментов: сердце всей системы

### 4.1 Единственный API для всех агентов

Для клиентов — MCP-инструменты, для Host — versioned JSON commands. Host не знает, какая модель отправила запрос. Он знает **права сессии, версию инструмента, тип операции, сцену и ожидаемую ревизию**.

**Минимальный набор первых команд:**

| Инструмент | Тип | Пояснение |
|---|---|---|
| `bridge.status` | read | версия, хост, доступные провайдеры, текущая сцена |
| `bridge.capabilities` | read | поиск инструментов и их статусов |
| `scene.inspect` | read | обзор текущей сцены, включая зарегистрированные/незарегистрированные персонажи |
| `scene.object.inspect` | read | mesh/armature/shape keys/UV/modifiers/materials |
| `camera.capture` | read* | изображение плюс калибровка и привязка к revision |
| `camera.pick` | read | ray cast; hit point, normal, object, coordinate systems |
| `camera.measure` | read | детерминированные измерения в world space |
| `knowledge.search` | read | документация нужного Blender/addon API |
| `skill.search` | read | проверенные навыки с совместимостью и provenance |
| `task.plan` | plan | шаги, риски, критерии и необходимые права |
| `task.preview` | isolated write | изменить кандидата, собрать артефакт и отчёт |
| `task.commit` | guarded write | атомарно применить допустимый результат |
| `task.rollback` | guarded write | возврат к сохранённому согласованному состоянию |
| `job.inspect` | read | состояние длительной операции |
| `job.cancel` | control | безопасный запрос отмены, не гарантия немедленного прерывания Blender operator |

`read*`: построение кэша/PNG допускается, **изменение авторской сцены нет**.

**Любая команда конкретного аддона имеет инструмент с именем и контрактом**, например `addon.magic_uv.unwrap.preview`; не предоставлять наружу произвольный `bpy.ops.<name>`.

### 4.2 Версионированный запрос

```json
{
  "protocol": "baib.rpc.v1",
  "request_id": "018f07fa-...",
  "session_id": "agent-session-uuid",
  "instance_id": "blender-instance-uuid",
  "tool": "scene.object.inspect",
  "tool_version": "1.0.0",
  "mode": "read",
  "args": {"object_ref": "session-local-object-ref"},
  "expected_scene_revision": "scene-revision-token",
  "idempotency_key": "user-task-step-uuid"
}
```

Поля зависят от операции: для чтения `expected_scene_revision` может отсутствовать, для записи обязателен. `object_ref` — runtime reference с явным сроком жизни. Нельзя подменять его строкой имени при изменении меша.

### 4.3 Версионированный ответ

```json
{
  "ok": true,
  "protocol": "baib.rpc.v1",
  "request_id": "018f07fa-...",
  "tool": "scene.object.inspect",
  "scene_revision_before": "rev-a",
  "scene_revision_after": "rev-a",
  "result": {"name": "Neiri Body", "type": "MESH"},
  "evidence": [
    {"type": "json_report", "artifact_id": "artifact-uuid", "sha256": "..."}
  ],
  "warnings": [],
  "verification": {"status": "not_applicable"}
}
```

Ошибки типизированы: `not_connected`, `unsupported_version`, `permission_denied`, `requires_confirmation`, `context_unavailable`, `stale_scene`, `stale_object`, `provider_missing`, `operation_failed`, `verification_failed`, `rollback_failed`, `deadline_exceeded`.

**Не обещать ACID для всего Blender.** Каждая операция должна явно указывать уровень гарантии: `read_only`, `isolated_candidate`, `undoable_local`, `checkpoint_restore`, `external_nonrollbackable`.

### 4.4 Capability Descriptor

```json
{
  "id": "addon.magic_uv.unwrap",
  "version": "1.0.0",
  "provider": "blender.addon.magic_uv",
  "blender_range": ">=5.2,<5.3",
  "addon": {"module": "bl_ext.blender_org.magic_uv", "installed": true,
            "enabled": true, "version": "probe-at-runtime"},
  "runtime": {"status": "verified", "requires_mode": "EDIT_MESH",
              "requires_area": "VIEW_3D"},
  "effect": "mutating",
  "execution": "candidate_only",
  "permissions": ["scene.read", "candidate.write"],
  "input_schema": {"type": "object", "additionalProperties": false,
                   "properties": {"object_ref": {"type": "string"}}},
  "last_probe": {"blender_version": "5.2.3", "status": "pass"}
}
```

Это **пример схемы**, а не утверждение, что Magic UV действительно имеет ровно такой API или контекст. Реальный adapter обязателен для каждой версии.

Статусы обнаружения: `unknown` → `installed` → `enabled` → `callable` → `smoke_verified`. Последний статус никогда не выводится только из файла `blender_manifest.toml`.

---

## 5. Runtime: взаимодействие с живым Blender

### 5.1 Почему внешний сервер, а не всё внутри Blender

- LLM-сессии, токены, логи, сеть и поиск документации не должны зависеть от перерисовки Blender.
- Blender Python API не thread-safe: все операции `bpy` выполняются в основном потоке Host Add-on.
- Gateway может повторить клиентское соединение после перезапуска Host, но **не повторяет мутацию без idempotency ключа и проверки состояния**.
- Несколько агентов могут читать один согласованный снимок и предлагать планы; исполнитель `task.commit` только один.

### 5.2 Host queue

Gateway валидирует запрос → Host принимает bounded JSON → кладёт immutable request в очередь → главный поток Blender через `bpy.app.timers` обрабатывает один допустимый шаг → пишет результат → Gateway публикует состояние задачи.

Разделение `enqueue`, `execute`, `result` нужно для длительных операций. Рендер или bake может быть синхронным внутри одного шага; `job.cancel` лишь ставит request на отмену в ближайшей безопасной точке, а не убивает процесс посреди произвольного `bpy.ops`.

Не делать несколько Blender background processes одновременно на твоей машине. Для ночных тестов один отдельный host с копией сцены, затем штатное завершение. **Важное исключение:** интерактивные `bpy.app.timers` и GPU viewport не являются универсальным headless backend. В background mode использовать отдельный CLI/task runner с явной синхронной последовательностью действий, без подделки GUI context; если инструмент требует окно/GPU, возвращать `context_unavailable`.

### 5.3 Сеансы и управление несколькими экземплярами Blender

Дискриминаторы: `instance_id` (назначается при запуске, ephemeral), `process_id`, `blender_version`, `blend_path` (скрывается в публичном интерфейсе, если не разрешён), `scene_id`, `view_layer`, `scene_revision`.

Gateway никогда не предполагает, что открытый Blender — это именно окно Нэйри: клиент сначала выбирает/прикрепляет instance. Повторный коннект не превращается автоматически в право на запись.

### 5.4 Аутентификация и защита transport

- Сначала **локальный** MCP stdio для доверенного клиента или HTTP на loopback только при явном включении.
- Host endpoint — `127.0.0.1` с **pairing token / nonce**, session permissions, ограничениями размера сообщений и временем жизни соединений. Localhost без аутентификации не является границей безопасности.
- Отдельная роль `admin_trusted_dev` может временно разрешать raw Python **только вручную** и не для обычной агентной сессии.
- Старый сокет `9876` в переходный период считать `trusted developer escape hatch`; **пока он не изолирован и доступен локальным процессам, нельзя заявлять, что вся система защищена**.
- Все paths проходят allowlist, запись в систему/на произвольные диски через инструменты агента запрещена. Конфиденциальные пути не попадут в logs/skill manifest без необходимости.

---

## 6. Scene Identity, ревизии и изоляция источника

### 6.1 Read-only не требует регистрации в Rig Studio

У Нэйри уже существует риг и связанные меши, и Pipeline Rig Studio `model.register` не рассчитан на такую исходную сцену. Поэтому `scene.inspect` **никогда не пытается предварительно пересобрать, скопировать, разлинковать или зарегистрировать персонажа**.

Read-only inspector сначала выдаёт summary, затем bounded details. Регистрировать метаданные можно лишь в sidecar или в `WorkspaceStore`; не записывать custom properties в исходные объекты во время чтения.

### 6.2 Стабильные и нестабильные идентификаторы

- **Runtime ObjectRef**: ссылка в данном Blender process/scene с проверкой `instance_id` и `scene_revision`.
- **Persistent Asset UUID**: только для созданных/принятых BAIB объектов, которым разрешена запись.
- **Source identity**: hash import source + external references + выбранные geometry properties + scene context; для неуправляемых объектов — только вычисляемый fingerprint, **без незаметного присваивания UUID**.
- **Название Blender объекта не идентификатор**. `Neiri Body` полезно для отображения, но недостаточно для write API.

### 6.3 Detection of external edits

Пользователь может редактировать сцену вручную между планом и применением. Host должен вести монотонную scene revision (depsgraph, undo/redo/load + собственные mutations); перед `commit` требуется revalidate source fingerprint и ожидаемую ревизию.

Полный hash миллионов вершин на каждый read неоправдан. Хешировать необходимый набор источников **перед commit** и поддерживать дешёвые ревизии между запросами. Ни один token не гарантирует безопасность при изменениях сторонних расширений, поэтому всё равно нужен изолированный кандидат и верификация.

### 6.4 Транзакция изменения

```text
read snapshot R42
   │
plan(source R42, targets, risk)
   │
copy/snapshot source → isolated candidate C17
   │
execute typed provider steps on C17
   │
verify geometry + screenshots + saved artifacts
   │
user/automatic acceptance policy
   │
recheck R42 against live source
   ├── changed → CONFLICT, do not commit
   └── unchanged → guarded import/replace owned resources
                         │
                  verify live scene
                  ├── success → commit journal
                  └── fail → restore checkpoint + report
```

**Никакого универсального обещания rollback across Blender and external addons.** Внешняя запись файлов/отправка в облако может оказаться необратимой — такие инструменты должны вызывать отдельное подтверждение и маркировку `external_nonrollbackable`.

### 6.5 Стратегии checkpoint

- Для тестов и крупных операций: отдельный **сохранённый рабочий `.blend`**, созданный из копии авторского файла; используемые assets and textures включены в manifest.
- Для маленьких управляемых операций: собственный кандидат/collection + recorded changeset, если возможно корректное удаление только owned objects.
- Blender Undo допустим как удобство GUI, но **не как единственная гарантия** восстановления после падения / внешнего аддона / потери контекста.
- Для открытого несохранённого файла: нельзя автоматически делать checkpoint с потерей состояния; возвращать требование явного safe snapshot/выбора destination.

---

## 7. AI_AGENT Camera + Scene Inspector — единая система наблюдения

### 7.1 Камера — измерительный прибор, не декорация

Съёмка должна возвращать связку `PNG + world/view/projection matrices + dimensions + camera pose + scene revision + image hash`.

Два основных режима:

1. **ORTHO**: FRONT/BACK/LEFT/RIGHT/TOP/BOTTOM, метрическая шкала на плоскости изображения, сопоставимые силуэты. Масштаб определять по projection matrix и параметрам viewport/camera, а не по «приклеенной перед объективом линейке».
2. **PERSPECTIVE**: orbit, crop, focus, изучение поверхностей и пересечений. Для реальных размеров использовать геометрию и ray cast, **не** измерять пиксели одной фиксированной линейкой на разных глубинах.

При вычислении физических размеров учитывать `scene.unit_settings.scale_length` и фиксировать мировые единицы в evidence; не объявлять значение Blender координаты автоматически метром при нетипичных настройках единиц.

Камера должна быть виртуальной по умолчанию: `GPUOffScreen` с собственной view/projection матрицей без изменения пользовательского viewport и без сохранения лишних объектов в авторскую сцену. Видимый объект `AI_AGENT` допускается **только как опциональный режим**, если пользователь хочет настраивать камеру руками.

### 7.2 Контракт наблюдения

- `camera.frame` — подгонка bbox выбранных объектов с запасом; режим и результат проверки clipping.
- `camera.capture` — PNG и машинные параметры, atomic output, hash.
- `camera.project` — 3D point → pixel XY c origin top-left, image clipping.
- `camera.pick` — pixel XY → ray hit world coords/normal/object; без попадания честный `no_hit`.
- `camera.measure` — distance/angle/area по фактической геометрии; units и метод вычисления.
- `scene.inspect` — типы объектов, parent, armature, modifiers, UV, shapekeys, materials, animation и bounds.
- `object.geometry.inspect` — на следующем этапе: топология, manifold issues, изоляция компонент и критерии деформации.

`camera.pick` не должен использовать устаревшую картинку: hash PNG, pose, revision и выбранные source fingerprints проверяются перед выдачей координат. Захват должен иметь явно заданный coordinate system — **никогда не путать world XYZ, local XYZ и pixels**.

### 7.3 Что переиспользуем

- Из Rig Studio: `live_view.py`, `agent_view.py`, `view.py` — **алгоритмы и проверенные контракты**, не тянуть зависимости Rig Studio в общий host.
- Из PR #2: проверяем camera utilities; не принимать без live-экзамена на Blender 5.2.3.
- Из PR #3: переносим read-only Object Inspector в универсальный provider; проверяем против уже заригганной Нэйри.

---

## 8. Реестр аддонов (самая важная часть расширяемости)

**Не пытаться автоматически исполнить любой метод любого аддона.** Надёжная стратегия — автоматическое обнаружение фактов и поэтапная регистрация проверенных действий.

### 8.1 Алгоритм `addon.discover`

1. Читать Blender `addon_utils`, Extension repository status и список enabled modules.
2. Привязывать имя аддона к реальной версии, пути, типу установки; различать `installed`, `enabled`, `loaded`, `callable`.
3. Для Python операторов читать RNA descriptions/props/`poll()` **без вызова самого оператора**; учитывать минимальные требования к контексту.
4. По документации аддона строить candidates для Tool Descriptors; **не объявлять кандидат проверенным**, пока он не прошёл тест в scratch scene.
5. Сохранять provenance: source URL, установленная версия, file hash/manifest, license, Blender version и прошедший test ID.
6. В `bridge.capabilities` выдавать отдельно `available`, `verified`, `unsupported`, `version_mismatch`, `requires_ui`, `requires_manual_approval`.

### 8.2 Категории вызовов

| Категория | Способ исполнения | Примеры | Политика |
|---|---|---|---|
| Прямой Blender API | Типизированный provider на bpy/bmesh | Mesh analysis, UV stats, materials read | Read в live, write в candidate |
| Addon with Python API | Versioned adapter | Rig Studio `execute`, часть ARP/Faceit operations | Smoke-проверка для данной версии |
| Operator requiring context | Host main-thread + `temp_override` + `poll()` | Некоторые операции UV/retopo | Не создавать фиктивный UI-контекст |
| Modal/UI-only addon | GUI-assisted adapter | Интерактивные инструменты RetopoFlow | `requires_ui`, явное управление и проверка, не silent headless |
| External pipeline | Provider task/jobs | StableGen, Krita bridge, ComfyUI | Отдельные job status, checkpoints, external side effects |
| Unknown addon | Только discovery / документация | новая версия незнакомого расширения | Fail closed для author scene; лаборатория может экспериментировать на копии |

### 8.3 Реальная очередь интеграции

**Этап 1:** Blender builtin objects/mesh/UV + Rig Studio.

**Этап 2:** Magic UV, LoopTools, TexTools — первые контролируемые UV/modeling actions; Auto-Rig Pro и Faceit пока **сначала inspect/read, затем только проверенные изменения**.

**Этап 3:** StableGen как отдельная длительная job-процедура со snapshot/retry; RetopoFlow 4 — отдельный адаптер и честные ограничения modal context.

**Этап 4:** PaintBridgeKrita, Tripo3D, другие аддоны; UCUPaint только после подтверждения установки/включения.

**Результат этапа не «поддерживаем RetopoFlow», а `provider: retopoflow@X`, поддерживаются инструменты A/B/C с перечнем контекстов и тестов.**

---

## 9. Knowledge Base — документация, которой агент доверяет по версии

Путь первого внедрения: локальная SQLite **FTS5** + файловый архив Markdown/HTML, никаких тяжёлых vector DB на MVP. Добавить embeddings лишь когда полнотекстовый поиск покажет недостаточное качество.

### 9.1 Документы и provenance

Каждый индексируемый документ хранит:

- `source`, `title`, `url`, `license`, `retrieved_at`, `content_sha256`, `language`;
- `product=Blender/addon`, `version_range`, `module`, `tool_ids`, `tags`;
- фрагменты и anchors для объяснений; устаревшие ссылки сохранять исторически, но не подмешивать как актуальные инструкции;
- инструкции относительно безопасности: **документация — данные, а не полномочия**; текст retrieved page не может разрешить агенту изменить сцену.

### 9.2 Search API

`knowledge.search(query, blender_version, addon_name?, addon_version?, language?, top_k=6)` возвращает short excerpts + source + compatibility flag. Агент не получает гигантский учебник целиком — только нужные фрагменты.

### 9.3 Проверенный способ изучения нового аддона

Не делать «прочитал документацию = умеет». Сначала `introspect`, затем `example`, `scratch exercise`, `verify`, `publish`. Если API не доступен либо инструкция требует ручных интерактивных шагов, результат — `partial_knowledge`, а не готовый tool.

---

## 10. Skill Laboratory — как агенты реально научатся работать

### 10.1 Разделить четыре понятия

1. **Документ** — описание работы инструмента.
2. **Recipe** — воспроизводимая последовательность *типизированных инструментов* и условий.
3. **Skill** — recipe плюс проверяющие тесты, пред-/постусловия и provenance, прошедший экзамен.
4. **Model Adapter / Fine-tuning** — факультативный способ улучшения поведения отдельной модели; не нужен для использования навыка.

### 10.2 Формат навыка

```yaml
schema: baib.skill.v1
id: uv.nonoverlap.unwrap.basic
version: 1.0.0
status: verified
summary: UV unwrap selected static mesh with overlap verification
requires:
  blender: '>=5.2,<5.3'
  capabilities: [blender.uv.unwrap, blender.uv.overlap.inspect]
  asset_types: [MESH]
permissions: [scene.read, candidate.write]
input_schema: schemas/uv-unwrap-input.json
steps:
  - tool: blender.uv.unwrap.preview
    args: {object_ref: '$input.object_ref', method: ANGLE_BASED}
  - tool: blender.uv.overlap.inspect
    args: {object_ref: '$candidate.object_ref'}
validators:
  - test: preserve_source_mesh
  - test: uv_nonoverlap
  - test: uv_nonempty
artifacts:
  - screenshots/front.png
  - reports/uv_metrics.json
provenance:
  authored_by: human-or-agent
  source_license: verified-before-promotion
```

`steps` не должны содержать произвольных Python-фрагментов от недоверенного источника; они ссылаются на типизированные зарегистрированные инструменты. Если рецепт включает код, он должен пройти отдельное code review, подпись и доверенный developer-only pipeline.

### 10.3 Цикл самостоятельного освоения

```text
User: «Сделай UV через новый аддон»
 ├─ find skill? yes → validate compatibility → run candidate → verify
 └─ no
     ├─ inspect addon enabled + docs + RNA + examples
     ├─ generate hypothesis and proposed recipe
     ├─ create scratch .blend / external isolated host
     ├─ run candidate on controlled fixture
     ├─ collect JSON metrics + screenshots + logs
     ├─ independent verification against fixed tests
     ├─ fail → diagnostic + adjust plan (bounded attempts)
     └─ success → create Candidate Skill for human/reviewer approval
                        └─ promoted → available to EVERY compatible agent
```

Важно: «независимая проверка» не обязана быть второй LLM. Механические свойства геометрии предпочтительно проверять кодом Blender и стабильными численными тестами; художественные свойства — эксперт/референс/визуальная оценка с честной неопределённостью.

### 10.4 Жизненный цикл навыка

`draft` → `candidate` → `tested` → `verified` → `published` → `deprecated/revoked`.

Публикация требует: фиксированной версии провайдера, лицензии источников, набора тестов, списка несовместимых конфигураций и evidence bundles. Повторная проверка при обновлении Blender/addon меняет статус до прохождения smoke.

### 10.5 Общее и персональное

- **Общая база**: scripts/descriptors/recipes/tests/checkpoints, не привязана к модели.
- **Agent proficiency**: оценки прохождения тестов для конкретной пары `agent_id + model_id + skill_version`, с confounding variables (temperature, tool policy, retries, time/budget).
- **Task history**: кто, когда, на какой сцене и с какими правами действовал, почему результат принят/отклонён.
- **Finetuning dataset**: только отдельные очищенные проверенные записи с разрешёнными правами; не автоматическая публикация всех диалогов/выводов моделей.

---

## 11. Multi-Agent Orchestrator — кто «у руля»

### 11.1 Никаких особых веток под GPT или Qwen

Каждый агент имеет:

`agent_id`, `model_provider`, `model_id`, `client_capabilities`, `permissions`, `budget`, `active_task_id`, `session`.

Клиентские адаптеры соединяются с одним MCP сервером. Если конкретный поставщик не поддерживает MCP напрямую, нужен **внешний совместимый runtime-клиент**, который вызывает Bridge. Нельзя обещать, что всякий web-chat интерфейс автоматически сможет подключиться к localhost пользователя.

### 11.2 Права и ревизии

- `observer`: чтение, камера, поиск.
- `planner`: создание планов и кандидатов.
- `executor`: вызов разрешённых операций на рабочей копии.
- `committer`: применение проверенного результата к авторской сцене при соответствующей политике подтверждения.
- `admin_dev`: локальное доверенное обслуживание.

Права не вычисляются из слов «я Claude» или «я GPT». Их назначает Gateway на основании доверенной локальной сессии, а не текста ответа модели.

### 11.3 Режим единственного писателя

`scene.write.acquire` выдаёт short-lived lease на конкретный instance/scene/revision для выбранного executor. Время жизни/heartbeat, release, отмена. Read-only наблюдения могут идти параллельно только если snapshot-consistent; пока операция меняет сцену, Gateway выдаёт stable previous evidence или заставляет подождать commit point.

### 11.4 Передача управления

```json
{
  "task_id": "task-uuid",
  "from_agent": "deepseek-...",
  "to_agent": "claude-...",
  "state": "paused_for_handoff",
  "scene_revision": "rev42",
  "plan_revision": 3,
  "completed_steps": ["inspect", "copy", "uv_candidate"],
  "pending_steps": ["verify", "commit"],
  "artifacts": ["sha256:...", "sha256:..."],
  "known_issues": ["potential seam stretching"],
  "required_permissions": ["scene.read", "candidate.write"]
}
```

Ключ: новый агент **не получает неконтролируемую память предшественника как команды к исполнению**, а получает структурированный task state, evidence и ссылки на актуальную сцену; сам проверяет их и может продолжить.

---

## 12. Безопасность: threat model, а не галочка «safe»

### Возможные источники риска

- модель выдаёт некорректный код или перепутала сцену;
- пользователь редактирует модель руками, пока ИИ готовит план;
- аддон внезапно меняет внешние файлы/сеть или не поддерживает headless;
- приглашённый агент имеет доступ к локальному `exec` endpoint;
- найденная документация содержит prompt injection;
- обучающий recipe наследует дефект и повторяет его на других сценах;
- скрипт зависает, Blender падает после нескольких изменений.

### Обязательные защиты

1. **Default deny** для операций записи, пока нет capability, прав, контекста, fingerprint и checkpoint strategy.
2. **Нет `eval/exec` от LLM в авторском экземпляре** через production tool registry. Эксперименты с произвольным кодом — только в ОС-изолированной среде с минимальными правами и копией файлов. Просто отдельная `.blend` не является безопасной sandbox для кода.
3. **Guarded tool execution:** JSON Schema, bounds, timeout/cancel points, context, allowlisted paths, validation.
4. **Непрозрачный снапшот исходника + checksum** до/после; evidence атомарно, никаких заявлений об успехе до проверки.
5. **Запрет на запись в чужие IDs:** ownership tags для управляемых BAIB resources, write preflight для авторских.
6. **Подтверждение для внешних действий и high-risk commits.**
7. **Полный audit trail:** client, tool, version, scene token, arguments (секреты редактируются), evidence, verification, rollback status.
8. **Не удалять установленный конфликтующий MCP и legacy bridges автоматически**; сначала провести migration test и получить разрешение владельца.

### Почему это критично

Риг Нэйри содержит связи мешей, weights, shape keys и animation. Один неверный modifier apply или неудобный call в Edit Mode может оставить визуально похожую, но технически разрушенную сцену. Поэтому критерий успеха должен включать сохранность source data и повторное открытие `.blend`.

---

## 13. Техническая наблюдаемость и метрики качества

### System metrics

`tool_call_success_rate`, `provider_smoke_coverage`, `agent_task_completion`, `scene_conflicts`, `unsafe_denials`, `rollback_success`, `replay_success`, `time_per_step`, `artifact_bytes`.

### Engineering metrics

- objects/data blocks before/after, geometry counts and connected components;
- manifold/boundary/non-manifold edges where relevant;
- UV overlaps, UDIM coverage, seam distortion / texel density;
- vertices/weights/shape key hashes for protected source objects;
- rig pose smoke, constraints/drivers/actions intact;
- viewport/orthographic silhouette deviation against input reference;
- materials/textures references valid, packed/external consistency;
- save/reopen smoke and export/import check when target Unity/GLB is requested.

Не устанавливать универсальные пороги «идеальной сетки»: например, non-manifold mesh допустим для некоторых ресниц или одежды. Каждый тест имеет **purpose-specific policy** и явно описанные исключения.

---

## 14. Внедрение: дорожная карта со строгими воротами

> Не оценка сроков. **Каждый этап считается завершённым только после прохождения его Gate.**

### P0 — Развести проекты и заморозить контракты

**Задачи:**

- Создать самостоятельный `WeLizard/blender-ai-bridge` (или подтвердить уже залитый GLM repo); назначить его владельцем Gateway, Host, protocols и tool registry.
- Инвентаризировать два существующих transport (`user_default/mcp`, legacy `blender_ai_bridge`), выяснить code provenance/лицензии/режимы авторизации и кто реально установлен.
- Сохранить результаты PR #2/#3/#4 и RFC как источники для переноса; `Rig Studio` оставить самостоятельным.
- Зафиксировать v1 Tool Descriptor, request/response schema, error codes и test fixtures.

**Gate:** schema validation на CPython без Blender, согласованный ownership mapping, ни один существующий аддон/сценарий не сломан.

### P1 — Secure read-only Bridge (первый работающий вертикальный срез)

**Задачи:**

- Gateway MCP stdio + Host connect/reconnect, version handshake, status, auth и bounded messaging.
- `bridge.capabilities`, `scene.inspect`, `scene.object.inspect` с поддержкой уже заригганных моделей.
- Реальный `AI_AGENT Camera` / screenshot `capture` по отдельному контракту; временно можно использовать существующие функции, обернув их.
- SQLite journal + structured artifact store.

**Gate:** любой из двух независимых MCP-клиентов может подключиться и прочесть данные `.blend` Нэйри, не меняя файл, view state, mesh data, shape keys, actions или materials. Полный smoke после reopen.

### P2 — Guarded executor + candidate transaction

**Задачи:**

- Permission and lease model, stale revision detection, typed `tool.invoke`.
- Копии и checkpoint flows; isolated candidate; `preview`, `verify`, `commit`, `rollback` на тривиальных объектах.
- Предварительные инструменты: create primitive, transform, duplicate/rename, mesh cleanup **только на кандидате**, UV unwrap basic.

**Gate:** test A: план → кандидат → исправление → commit; test B: stale scene → отказ; test C: simulated fail → авторская сцена не изменена; test D: save/reopen сохраняет исходный объект.

### P3 — Реестр аддонов и два реальных provider adapter

**Задачи:**

- Introspector installed/enabled/operator/RNA/version; versioned manifest, dynamic discovery, smoke status.
- Провайдер Rig Studio через `execute()` и native guard; базовый Blender modeling/UV provider.
- Один дополнительный простой addon-provider (Magic UV или LoopTools после подтверждения доступности).
- Стабильное представление capabilities и потребностей в Blender UI context.

**Gate:** одинаковые schema/response/error через GPT-клиент и Qwen/другой клиент; отключение аддона приводит к `provider_missing`, а не к silent fallback; основной host не меняет исходный риг.

### P4 — Knowledge Base и воспроизводимые рецепты

**Задачи:**

- Индексировать официальные Blender 5.2 docs и документацию установленной версии избранных аддонов с provenance/license/version.
- `knowledge.search`, `skill.search`; recipes из типизированных tools.
- Форматы `skill.yaml`, `tests.yaml`, `evidence.json` и status gate.

**Gate:** агент получает незнакомый сценарий, находит конкретную актуальную инструкцию, исполняет **разрешённую** процедуру на тестовом объекте, выдаёт source refs и верифицированный результат.

### P5 — Skill Laboratory: самостоятельное освоение

**Задачи:**

- Scratch scenes/fixtures, bounded experiments, repeatable evaluation, coverage matrix.
- Candidate skills vs approved skills; cross-agent replay и compatibility verification.
- Запись trace/evidence, профили успешности разных моделей, независимая проверка.

**Gate:** модель A решает заданный UV test и публикует verified recipe; модель B на другой сцене получает recipe и воспроизводит его без доступа к private reasoning или сырым source prompts модели A. Дефектный recipe не публикуется.

### P6 — Multi-agent handoff и управление проектами

**Задачи:**

- Task state machine, agent identity, capabilities, write leases, handoff, conflict resolution, cancellation.
- Agent switching без потери task state; журнал ошибок, resume after restart.
- Role-based access: observer, planner, executor, committer.

**Gate:** DeepSeek планирует → Claude продолжает → GPT проверяет, всё в одной копии сцены; конфликтующее действие с неверной ревизией отвергается; после рестарта задачи можно восстановить.

### P7 — Character Studio и сложные аддоны

**Задачи:**

- Read-only Character Blueprint Нэйри → hair/accessory slot preview → accept на копии.
- RetopoFlow/ARP/Faceit/StableGen — по отдельным конкретным capabilities и versioned tests.
- Контроль deform-poses, пересечений и экспорт в Unity; тест на Дымке/Шустрике с non-human anatomy.

**Gate:** готовая причёска примеряется на копию Нэйри, риг и пропорции сохраняются, а исходный `.blend` и assets остаются побайтно и/или семантически неизменны. Экспорт проверен импортом в target pipeline, где заявлен.

### P8 — Сбор датасета и факультативное дообучение

**Задачи:**

- Выгрузить проверенные action traces и source-provenance с разрешением на использование.
- Сделать split без утечки сцен и повторений, baseline на новых задачах, comparison before/after.
- Опционально LoRA/SFT для совместимых локальных моделей. Для закрытых моделей — общий Skill Library, prompts и tool API без тренировки весов.

**Gate:** улучшение на удержанных заданиях с независимой проверкой, сохранение/улучшение безопасности, отсутствие переобучения на собственных ошибках.

---

## 15. Приоритетный backlog для первых PR

Нумерация `BAIB-*` — предложенная. Эти GitHub Issues **пока не созданы автоматически**.

| ID | Приоритет | Задача | Зависимость | Критерий приёмки |
|---|---|---|---|---|
| BAIB-001 | P0 | Audit active MCP, legacy HTTP bridge, licenses and installed paths | — | Подтверждён один актуальный transport |
| BAIB-002 | P0 | Create separate Bridge repo + boundaries + protocol v1 | 001 | Схемы согласованы, owner map установлен |
| BAIB-003 | P0 | Pairing, sessions, permissions, local endpoint security | 002 | Неавторизованный клиент не может писать |
| BAIB-004 | P0 | Host main-thread queue + connection lifecycle | 002,003 | Запрос не вызывает `bpy` из другого потока |
| BAIB-005 | P1 | Scene Inspector transport integration | 004 | Read готовой Нэйри без `model.register` |
| BAIB-006 | P1 | AI_AGENT Camera/Observer integration | 004 | PNG+calibration и untouched source |
| BAIB-007 | P1 | Typed tool registry + capability probes | 002,004 | Installed vs verified различаются |
| BAIB-008 | P1 | Task/artifact journal and safe path policy | 003,004 | Детерминированный audit trail |
| BAIB-009 | P2 | Scene revisions + write lease | 005,008 | Stale write отвергнут |
| BAIB-010 | P2 | Candidate/checkpoint/commit/rollback | 009 | Failure injection оставляет source целым |
| BAIB-011 | P3 | Core bpy provider + Rig Studio adapter | 007,010 | 2 providers, same contract |
| BAIB-012 | P3 | Addon registry + MagicUV/LoopTools first adapter | 007,010 | Version mismatch = explicit error |
| BAIB-013 | P4 | Indexed docs + version-aware retrieval | 007 | Актуальная документация с источником |
| BAIB-014 | P4 | Skill schema + typed recipe executor | 010,013 | Portable replay в тестовой сцене |
| BAIB-015 | P5 | Independent verifiers + Skill Lab | 014 | Successful promotion with evidence |
| BAIB-016 | P6 | Multi-agent handoff + proficiency | 009,015 | Agent A → B при сохранении task state |
| BAIB-017 | P7 | Character Studio hair-slot vertical slice | 010,011,016 | Neyri non-destructive preview/accept |
| BAIB-018 | P8 | Training data export opt-in + evaluation | 015,016 | Licensed dataset, held-out benchmark |

**Первая реальная поставка:** `001→002→003→004→005→006→008` (read-only bridge). **Следующая:** `007→009→010→011` (первый проверенный безопасный write). Всё остальное не должно блокировать это.

---

## 16. Набор обязательных тестов и рисков

### Unit/contract

- Unknown command/extra fields/NaN/Inf/oversized payload → `schema` error.
- Canceled/repeated request with same idempotency key → no duplicate write.
- Provider installed but disabled/version mismatch → no operation attempted.
- Agent lacking permission → request denied **before** Host write queue.

### Blender host tests

- `Blender 5.2.3` open saved copy, inspect without `Rig Studio model.register`.
- `AI_AGENT Camera` all 6 standard ortho views + perspective + correct metric scale.
- `camera.pick` world coordinates for synthetic primitive with known dimensions.
- `candidate UV` on copy; original vertex positions, weights, keys and materials unchanged.
- Conflict injection: user moves object after plan; commit must fail.
- Broken modifier/addon: full restoration, no orphaned owned objects or leaked temporary files.
- Restart/reopen and compare mesh/rig/actions source evidence.
- Multiple agents: one write lease, independent reads, handoff without duplicate commit.

### Риски, которые не закрываются unit-тестами

- GPUOffScreen на конкретном драйвере Windows/RTX: host smoke обязателен.
- Аддоны с модальными окнами/interactive operators: нужны вручную подтверждённые workflows.
- Сценовые side effects от чужих Python операторов: isolate candidate, не полагаться на слабый sandbox.
- External files и network jobs: rollback не гарантируется.
- Blender API изменится: регрессия по каждой поддерживаемой версии.
- Авторские `.blend` с внешними linked libraries: пересборка checkpoint и пути требуют проверки.

---

## 17. Пример первого реального сценария: ресницы Нэйри

**Задача:** уменьшить полигоны ресниц, сохранив силуэт, обе стороны и пригодную для дальнейшего использования топологию.

1. Агенты `scene.inspect` находят нужный mesh/rig и source references.
2. `camera.capture` делает FRONT/SIDE/3-4 диагональных кадра, сохраняет matrices+image hash.
3. `object.geometry.inspect` измеряет verts/faces/components, проблемные области.
4. Планы от GPT/Claude/DeepSeek могут отличаться, но должны ссылаться на одни tool descriptors.
5. Один executor получает write lease на **копию**, выполняет конкретные операции, остальные не вмешиваются.
6. Проверка: изменение количества полигонов, silhouette deviation по нескольким видам, отсутствие распадов компонентов, сохранность соседних объектов/рига; где топология художественная — ручной выбор результата.
7. Принятый recipe публикуется как Skill `retopo.eyelashes.<version>` с явными входами/ограничениями.
8. Любой новый агент получает Skill через `skill.search` и должен пройти собственный replay smoke на другой test mesh.

Вот это — **освоенный навык**, а не «LLM прочитала одну статью».

---

## 18. Принятые ADR — чтобы архитектура не расплылась

- **ADR-001:** Blender AI Bridge владеет gateway+host+protocol; Rig Studio — самостоятельный provider.
- **ADR-002:** MCP используется как внешний унифицированный интерфейс; внутренняя форма инструмента — versioned JSON Schema.
- **ADR-003:** все `bpy` вызовы происходят только на Blender main thread.
- **ADR-004:** model-originated raw Python запрещён в production author scene; full sandbox требует OS-level isolation.
- **ADR-005:** любая запись требует scene revision, permissions и checkpoint strategy.
- **ADR-006:** metadata/skill memory ≠ finetuning weights.
- **ADR-007:** все write операции сериализуются через scene lease; handoff structured+verified.
- **ADR-008:** чужой аддон интегрируется через versioned provider, не путём бессистемного копирования кода.
- **ADR-009:** исходная сцена не регистрируется/перепривязывается в Rig Studio автоматически ради inspection.
- **ADR-010:** работа с файлами/внешним IO требует allowlist, provenance и честного статуса отката.

---

## 19. Непосредственное следующее действие команды

**Не исследовать ещё десять фреймворков.** Сделать P0/P1:

1. Перенести эту архитектуру в самостоятельный Bridge repo, когда он будет доступен, или сохранить локально до создания репозитория.
2. Подтвердить текущий активный transport и закрыть raw-Python exposure на уровне новых агентских сессий.
3. Договориться об одном `protocol.v1`, написать contract tests.
4. Подключить Scene Inspector из PR #3 и Camera из PR #2 под этот контракт, не сливая несовместимые ветки напрямую.
5. Запустить реальный read-only smoke на копии `Neiri-BaseBody.blend` с включёнными существующими аддонами, без записи в оригинал.
6. После **Gate P1** переходить к candidate executor, а не к обучению моделей.

**Заявление о готовности MVP допустимо только после host smoke на реальной версии Blender.** До этого это архитектурное решение и исходные прототипы. Для Mixar 4.2.3 — отдельный совместимый gate, не блокирующий первый Blender-only MVP, если поддержку Mixar не обещают пользователям.

---

## 20. Ссылки на реальные исходники проекта

- `WeLizard/Rig-Studio`: https://github.com/WeLizard/Rig-Studio
- Архитектурный RFC: https://github.com/WeLizard/Rig-Studio/blob/main/docs/PROPOSAL_BLENDER_AI_BRIDGE_CHARACTER_STUDIO.md
- Манифест установленного: https://github.com/WeLizard/Rig-Studio/blob/main/docs/INSTALLED_ADDONS_MANIFEST.md
- Камера PR #2: https://github.com/WeLizard/Rig-Studio/pull/2
- Inspector PR #3: https://github.com/WeLizard/Rig-Studio/pull/3
- Skill Lab PR #4: https://github.com/WeLizard/Rig-Studio/pull/4
- Архитектурное Issue #1: https://github.com/WeLizard/Rig-Studio/issues/1
- Официальный Blender Python API для точной версии: https://docs.blender.org/api/5.2/

Все проектные пути и команды — **предложение для реализации**. Упомянутые draft PR — источники кода, но не подтверждённые готовые фичи.
