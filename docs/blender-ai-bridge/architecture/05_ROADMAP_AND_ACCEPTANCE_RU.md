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
