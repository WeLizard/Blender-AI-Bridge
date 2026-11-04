# Пакеты работ для настоящей команды

Это runnable handoff-план, не отчёт о запущенных subagents. В текущей сессии аудит выполнен одним ассистентом; независимое review ещё требуется. Роли не привязаны к брендам моделей. Назначение конкретных исполнителей делает доступный orchestrator/владелец; assignee не выдумывается.

## Общий договор

Вход: PR #5 at d4a580b44bd4052d9d439701b20fa495c6de1636 и этот review; PR #2/#3/#4 — отдельные источники, не уже слитый продукт. Перед работой проверить AGENTS.md и свежие SHA. Существующий HTTP Bridge исследовать только по реальному исходнику; не подменять похожим публичным проектом.

Обязательный результат каждого пакета: изменённые файлы, принятие/отклонение findings с доказательствами, runnable tests, команда запуска, environment manifest, known limits. Никаких GitHub Actions и automatic merge. Не менять установленные аддоны/сцену/права без согласования. Source `.blend` и пользовательские правки сохраняются.

Каждая роль владеет собственными файлами. Контракты изменяет CORE после замечаний остальных; несколько агентов не коммитят один schema-файл одновременно. Проверяющий не ставит себе независимое одобрение. Не делать вложенную делегацию.

## WP-CORE — transport, контракты, identity, registry

Связанные задачи: BAIB-001,002,004–006,014, минимальная часть026.

Владеет будущими `packages/bridge_core/{contracts,protocol,identity,registry}`, `gateway/transport`, schema migrations. В текущем docs repo — только предложения контрактов и tests, не незаметное создание второго продукта.

Работа:
1. Зафиксировать source-of-truth repo/legacy endpoints и compatibility policy.
2. Разделить публичный envelope и внутренний authenticated command; principal из connection, effect из registry.
3. Сделать tool-specific schema registry с version handshake и запретом unknown command.
4. Определить snapshot/host/document/candidate refs и wire error taxonomy.
5. Определить canonical result/evidence types; C01–C08 должны иметь объяснённое место отказа, не обязательно только JSON Schema.

Приёмка: pure Python тесты всех schema/semantic transitions; Gateway запускается без bpy; неподдерживаемая версия не исполняется; один и тот же протокол пригоден MCP и CLI.
Reviewer: SECURITY для auth/effects; HOST для реалистичности state/context.

## WP-HOST — наблюдение и lifecycle

Связанные задачи: BAIB-004,006–008,010.
Владеет `host/runtime`, `host/observation`, provider boundary к existing Rig Studio, camera fixes.

Работа:
1. Удержать один main-thread dispatcher, ограничить очередь и payload.
2. Scene Inspector: immutable pages; reference graph armature/constraints/Key actions; explicit original/evaluated.
3. Camera: исправить G01–G04, описать supported geometry; context/units/visibility в observation manifest.
4. Runtime helper cleanup при load/unload/error, no authoring changes, сброс кэшей и epochs.
5. Не переписывать `rig_studio/model.py` и engine RS1–RS7; интеграция через existing API safeguards.

Приёмка: mock unit + Blender synthetic smoke + copy-of-Neyri host report. Matrix/pixel round-trip, stale snapshot after mesh/curve/units changes, helper ID leak checks, save/reopen. GLM smoke из PR #2 сохраняется как отдельное доказательство и дополняется отрицательными тестами.
Reviewer: QA, CORE; GPU/GUI нужно проверять на Windows-хосте.

## WP-SECURITY/EXECUTION — кандидаты, полномочия и recovery

Связанные задачи: BAIB-009–013,022, минимальная026.
Владеет `gateway/policy`, `gateway/tasks`, `gateway/workspaces`, `gateway/artifacts`, worker launcher и platform isolation docs.

Работа:
1. Document/process writer + scoped effects; доказать контрпример shared datablocks across scenes и его отказ.
2. Fencing generation, idempotency binding, approval digest и expiration. TTL не освобождает активную небезопасную операцию.
3. SQLite canonical task journal + outbox; immutable artifact publication и recovery scanner.
4. Один native candidate job на отдельной копии; publication нового asset revision, не live replace.
5. Подготовить доказуемый Windows isolation profile. Пока его нет, RAW_EXEC отключён; subprocess не называть sandbox.
6. Закрыть/разделить legacy bypass по согласованному dev-mode, не выключая молча работающий пользовательский мост.

Приёмка: invalid auth/effects/path/approval tests; source/candidate dependency collision; duplicate request; принудительное завершение worker после записи файла, но до journal commit; нет повторной генерации без reconciliation.
Reviewer: CORE + QA, независимый security pass обязателен до production.

## WP-ADDONS — inventory и первые adapters

Связанные задачи: BAIB-003,014–018, часть030.
Владеет `providers/native`, `providers/rig_studio`, `providers/<one_addon>`, addon registry manifests и qualification fixtures.

Работа:
1. Сверить весь [реестр](03_ADDON_REGISTER.md) с реально установленными версиями, module path/code hash и enabled state. Не отправлять секреты/пользовательские абсолютные пути в публичные отчёты.
2. native inspect + deterministic candidate transform; затем LoopTools или Magic UV — одна операция.
3. ARP/Faceit/RF/StableGen/UCUPaint получают отдельные operation descriptors, никакого «поддерживается весь аддон».
4. Проверить scene-stored custom scripts, overwrite defaults, drivers, selection/mode/UI side effects.
5. Не устанавливать потенциальные аддоны и не активировать исторические копии автоматически.

Приёмка: disabled/unknown-version/poll-failed/context-missing → явный отказ; exact supported combination host+addon+tool+configuration documented; before/after + save/reopen для write.
Reviewer: HOST по контексту, SECURITY по side effects, QA по usefulness.

## WP-LEARNING — знания, рецепты и сертификаты

Связанные задачи: BAIB-019–025,028,032–033 позднее.
Владеет `knowledge`, `skills/{recipes,certification,migrations}`, не auth и не Host execution.

Работа:
1. Сохранить чтение версионированных первоисточников, origin/license/hash, FTS5 baseline.
2. Миграция prototype PR #4 в согласованный v2 recipe; immutable ID/version и references.
3. Trusted test policies, независимый principal reviewer, artifact resolution, host/provider version qualification.
4. Revocation/quarantine и requalification; available не фильтруется только по строковым tool IDs.
5. Один skill, предложенный одним клиентом, воспроизведён другим на holdout fixture. Не утверждать, что изменились веса моделей.

Приёмка: C05/C06 отклоняются semantic service; фиктивные run IDs не сертификат; обновление addon инвалидирует доступность; последующий обязательный fail не игнорируется; stale artifact rejected.
Reviewer: QA + SECURITY. Дообучение не gate для первого продукта.

## WP-QA — независимая проверка и выпуск

Связанные задачи: BAIB-024,031, все gates E0–E7.
Владеет fixtures, failure injection, evidence reports, conformance runner; не переписывает проверяемые handlers для получения PASS.

Работа:
1. Чётко разделять schema checks, mocks, actual Blender, addon smoke, real-client integration и artistic approval.
2. Синтетические fixtures: shared mesh/material across scenes; rig+shape keys+actions; curve+mesh; instancing; negative scale; unsaved dependencies; source manual edit; wrong output path; failing external engine.
3. Сохранность исходника проверять не только file hash: unsaved datablocks, key values/deltas, pose, Actions, material graph, UV, external textures, user UI state.
4. Matrix камеры сравнивать при фиксированных settings; mesh quality по task-specific policy, не по поликаунту одному.
5. Строить local release report, включая SHA всех inputs и commands. GitHub CI не включать.

Приёмка: соответствующие negative tests действительно FAIL старую реализацию и PASS исправленную; не засчитывать diagnostic script, который воспроизводит проблему, как исправление. QA-signoff отдельного исполнителя перед снятием Draft.
Reviewer: владелец/независимый исполнитель.

## Зависимости и первая последовательность PR

```
CORE contracts ------------------+----> HOST read-only ------> QA observation gate
SECURITY semantic policy --------+----> candidate spine -----> QA recovery gate
ADDONS inventory ----------------+----> one real adapter ----> QA addon gate
LEARNING recipe migration -------------trusted certificates--> holdout transfer
```

Первый PR реализации: `bridge-core-observer` — auth-bound envelope, health/host listing, read snapshot/capture contracts, mock transport. Второй: `host-observation-conformance` — камера/инспектор с lifecycle и freshness. Третий: `candidate-execution-spine` — изолированная native операция, journal/approval/recovery. Четвёртый: `addon-one-operation`. Пятый: `shared-skill-certification`. При этом минимальный coordinator приходит с первым/третьим, не ждёт будущей многомодельной оркестрации.

## Что означает завершение текущего аудита

Пройден обзор всех слоёв архитектуры; кодовые выводы относятся только к указанным файлам/ревизиям. Не пройдены native host gates, не получены исходники HTTP Bridge, не запущена фактическая команда моделей. Эти пункты остаются открытыми, а не исчезают из отчёта из-за большого количества документации.
