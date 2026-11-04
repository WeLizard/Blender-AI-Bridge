# Уточнение v2: исполнимые границы и последовательность

Статус: предложения по итогам аудита, не реализованный Gateway. Не переписываем всю v2: сохраняем model-neutral Gateway + Blender Host + providers, добавляем недостающие обязательства.

## D01. Владение данными шире scene_id

Blender-сцены не являются изолированными базами: разные сцены/объекты могут ссылаться на общие Mesh, Material, Image, Action, NodeTree. Поэтому два разных per-scene lease могут разрешить запись в один datablock. Это архитектурный контрпример, не проведённый здесь host-тест.

Для MVP: один mutation executor на Blender-процесс/document epoch, scoped write-set как дополнительное ограничение. Источник AUTHORING обслуживает наблюдение; CANDIDATE/LAB — отдельные процессы/файловые рабочие области. Позднее возможны упорядоченные resource locks по замыканию зависимостей, но не до доказательства independence. Внешние изображения/кэши имеют file-level ownership и content hashes, независимо от сцены.

Ручной ввод человека не блокируем. Любое его затрагивающее зависимость изменение инвалидирует source expectation. Candidate может продолжить вычисление, но устаревший результат нельзя принять без нового plan/review.

## D02. Session/target references и снимки

`principal` получается из доверенного подключения, `agent_id` — метаданные; `host_instance_id` меняется на перезапуск; `document_epoch` меняется на load/undo/redo согласно контракту; snapshot_id адресует immutable manifest. Источники и кандидаты имеют РАЗНЫЕ scene_ref/revision.

До регистрации UUID использовать ephemeral object refs, связанные со snapshot, без изменения исходника. Назначение persistent UUID — явная write-операция. Ссылки связанного файла и переносимые refs должны иметь область разрешения, digest и честную диагностику неоднозначности.

Observation manifest включает: host/document/snapshot, target refs, original/evaluated basis, dependency fingerprint, frame+subframe, view layer/visibility, geometry representation, units, camera matrices, pixel convention, backend/color config, artifact hash. PNG и manifest публикуются одной логической операцией: неполная пара не считается валидным наблюдением.

## D03. Где проверяются запросы

```
transport credentials
  -> authenticated principal + scopes (не поле JSON)
  -> envelope parsing + size/depth/number budget
  -> trusted registry lookup: tool ID + provider/schema version
  -> validate tool-specific args
  -> resolve host/source/candidate refs without ambiguity
  -> derive read/write/files/network/UI effects from descriptor AND source config
  -> authorization + budget reservation
  -> persistent task + fencing lease + idempotency binding
  -> host main-thread preflight rechecks epoch/revision/fingerprint/lease
  -> fixed handler in allowed context
  -> independent result/evidence verification
  -> durable result publication
```

Host не должен принимать любую команду только потому, что она пришла от Gateway: проверяет instance/epoch, разрешённый handler, срок и generation lease, последнюю ревизию. Gateway не импортирует bpy. Capabilities не регистрируются по тексту LLM и не предоставляют `operator_name` для произвольного bpy.ops dispatch.

`mode` можно оставить как пожелание клиента, но безопасный эффективный режим вычисляется сервером. Несовместимое пожелание отклонять, а не понижать операции до read. Поля principal/approved/verified нельзя считать доказательствами.

## D04. Approval и fencing

Разрешение связывается с digest: principal, task, exact plan, tool/provider versions, input snapshots, source dependencies, candidate hash, effects, output scope, expiry, policy version. Меняется любой элемент — старое разрешение не действует. Токен хранится в доверенном approval store, одноразовое использование фиксируется транзакционно.

Lease имеет монотонную generation/fencing token. Истечение TTL не означает завершение уже начатого C/GPU/modal действия. Не выдавать другому writer право конфликтующего исполнения, пока старое действие не завершено/проверено/процесс не изолирован и не остановлен. Deadlines ограничивают ожидание/новые шаги; не обещать прерывание произвольного Blender C-оператора.

## D05. Минимальный coordinator нужен раньше мультиагентности

Перенести минимальный task state/journal из E6 в E1–E2. В E6 остаются роли, handoff и удобная оркестрация многих клиентов.

```
RECEIVED -> VALIDATED -> QUEUED -> RUNNING -> VERIFYING -> SUCCEEDED
                           |         |           |
                        CANCELLED    FAILED      INCONCLUSIVE
                                     |
                              RECOVERY_REQUIRED
```

Изменение исходного ассета проходит отдельные PREPARED/CANDIDATE_READY/APPROVAL_PENDING/APPROVED/PUBLISHING/PUBLISHED состояния. Даже read capture может быть job, если долго рендерится.

SQLite — канонический журнал task state и transactional outbox; JSONL — производная audit-проекция, а не второй независимо обновляемый источник истины. Файлы: write temporary -> hash/verify -> publish immutable artifact -> transaction references. При сбое между шагами scanner согласовывает orphan/incomplete artifacts. Возобновление не означает повтор внешнего side effect.

Idempotency key связан с principal+tool version+canonical payload+input revision. Тот же ключ с другим payload — REPLAY_CONFLICT. Для внешнего генератора хранить его job_id. «Exactly once» нельзя гарантировать для неизвестного внешнего процесса; после неоднозначного сбоя RECOVERY_REQUIRED и reconciliation, не автоматический duplicate submit.

## D06. Источник, кандидат и публикация

MVP принимает новый `.blend`/asset version, а не подменяет mesh/rig исходника в живом GUI. Это не мешает полезному результату: пользователь видит comparison и может открыть принятую новую ревизию.

Workspace snapshot обязан учитывать несохранённую сцену, packed/external images, linked libraries, drivers/custom scripts, simulations, cache paths, relative paths. `obj.copy()` или копия .blend без remap зависимостей не доказывает независимость. Для доверенных собственных ассетов допустим контролируемый snapshot; для неизвестных файлов/кода LAB должен иметь ограниченные ОС-права и сеть.

Candidate service возвращает собственный manifest. До/после проверять только заявленный allowed diff. Полный asset digest может быть дорогим, поэтому использовать versioned invalidation и scoped fingerprint перед publication. Не оптимизировать незаметно до «hash только имени».

## D07. Capability как единица совместимости

Каждая операция содержит: provider/module identity, installed code hash, version range, operation kind (read/candidate/export/modal), input/output schema, read-set/write-set policy, context requirements, UI ownership, file/network effects, configuration guards, validation policy, retry/cancel/compensation contract, qualification results.

Не делать один tier на весь аддон. RetopoFlow может иметь operator-level Relax/Cleanup и modal strokes; ARP Check и Fix — разные операции. Свойства сцены/аддона с custom Python hooks входят в preflight/config digest. GUI/selection/mode restore — эффект операции, а не необязательная косметика.

Discovery читает подтверждённую информацию загруженных модулей; не включает неизвестные аддоны, не запускает register и не вызывает все poll ради каталога в авторской сцене. Даже poll — исполняемый Python. Неясная операция получает NOT_QUALIFIED, не SUPPORTED.

## D08. Skill как рецепт плюс независимый сертификат

Skill имеет immutable recipe hash; certificate ссылается на policy/test-suite version, реальные run/artifact hashes, principal reviewer, host/provider fingerprint, applicability limits и expiry/revocation reason. Автор может предложить дополнительные тесты, но не заменить обязательные тесты проверяющей политики.

`available` должен пересекать совместимость и доверие, а не только имена tools. Новый addon fingerprint переводит skill в NEEDS_REQUALIFICATION. Провал обязательного регрессионного теста даёт quarantine; прежний success не должен навсегда побеждать последующие failures. Отдельно хранить конкретную успешную попытку, сертификат процедуры и статистику агента.

Общая библиотека — основной механизм обучения любых клиентов. Автоматическое изменение весов не требуется. Agent Skills/SKILL.md — переносимая инструкция, не право исполнить произвольный Python.

## D09. Интерфейс человека и остановка

Host UI показывает подключённый principal/agent, точный target, read/candidate/unsafe mode, текущий job, зарезервированные ресурсы и кнопку STOP. STOP прекращает выдачу новых команд, запрашивает cooperative cancel и честно показывает CANCELLING/RECOVERY_REQUIRED. Не обещает мгновенного прерывания заблокированного render/kernel.

Preview: одинаковые камеры и настройки до/после, разрешённые изменения, неизменённые инварианты, предупреждения, failed/unknown checks. Approval UI не берёт summary агента как единственный источник доказательств.

Наблюдение может отправляться облачной модели только в рамках consent/policy. Не передавать абсолютные пути, токены, содержимое сторонних assets по умолчанию. Text-only агент получает структурные измерения и статус «изображение не просмотрено», а не фиктивную визуальную оценку.

## D10. Тестируемый первый рабочий срез

Сначала пять адресных операций, имена пока проектные: bridge.health; host.inspect; scene.snapshot; camera.capture; candidate.translate_mesh. Последняя работает только на синтетическом меше в отдельном candidate worker, выдаёт новый артефакт и измеряемый allowed diff. UV/риг пока не нужны для доказательства execution spine.

На двух клиентах одного протокола проверить один snapshot и result; затем 1 candidate job, idempotent retry, invalid principal/mode/target, manual source change conflict, crash recovery. После этого один LoopTools/Magic UV adapter и один переиспользованный skill.

Два клиентских процесса доказывают transport interop, не автоматически качество двух моделей. Для заявления о реальных агентах отдельно приложить прогоны двух используемых модельных клиентов.

## Дельта к BAIB-001…033

- 001–003 остаются E0, но отсутствие отдельного repo не блокирует schema/probe work; нельзя объявлять миграцию завершённой.
- 004–008 включают runtime side effects и camera lifecycle/freshness; 007 — dependency-aware inspector.
- 009–013 включают source/candidate refs, document writer, fencing, approval binding и reconciliation.
- 014/018 operation-level registry и source config hooks; 017 только одна квалифицированная операция.
- 019–021 versioned provenance/recipe migration, search без навязывания vector DB.
- 022–025 OS isolation, trusted holdout policies, certificates/revocation.
- 026 разделить: minimal jobs/journal E1–E2; multi-agent orchestration E6.
- 027/028 handoff references без полномочий; локальный/cloud клиент не одно и то же подключение.
- 029–031 зависимые production flows, generic bridge не требует Character Studio.
- 032–033 оставляем опциональными после независимой оценки.
