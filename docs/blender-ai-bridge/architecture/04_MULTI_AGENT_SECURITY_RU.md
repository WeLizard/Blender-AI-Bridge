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
