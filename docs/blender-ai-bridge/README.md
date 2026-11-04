# Blender AI Bridge — единая документация и передача проекта (2026-11-04)

> **Контекст:** архитектура полноценного **модель-независимого** Blender AI Bridge для GPT, Claude, DeepSeek, Qwen, GLM и будущих клиентов. Целевая установка владельца — **Blender 5.2.3 LTS / Windows 11**. Материалы размещены **временно в Rig Studio**, пока отдельный репозиторий Bridge не подтверждён. Никаких автоматических merge и замен текущих аддонов.
>
> **Статус:** инженерная архитектура и проверяемые схемы — документированы; сам Bridge Gateway/Host **не реализован** как интегрированный продукт. См. [LIVE_STATUS_AND_GLM_REVIEW.md](LIVE_STATUS_AND_GLM_REVIEW.md) для актуального на момент публикации статуса.

## Чтение для Astra: правильный порядок

1. **[ASTRA_HANDOFF.md](ASTRA_HANDOFF.md)** — факты, приоритеты, ограничения, что проверить и чего не делать.
2. **[LIVE_STATUS_AND_GLM_REVIEW.md](LIVE_STATUS_AND_GLM_REVIEW.md)** — реальный GitHub, PR #2/#3/#4, подробности host smoke для камеры, проведённого в окружении владельца.
3. **[architecture/01_EXECUTIVE_DESIGN_RU.md](architecture/01_EXECUTIVE_DESIGN_RU.md)** — инварианты системы, boundaries и минимальная технологическая схема.
4. **[architecture/02_HOST_AND_TRANSACTIONS_RU.md](architecture/02_HOST_AND_TRANSACTIONS_RU.md)** — Blender main thread, состояние сцены, транзакции, render/camera.
5. **[architecture/03_ADDONS_AND_SKILL_LAB_RU.md](architecture/03_ADDONS_AND_SKILL_LAB_RU.md)** — динамическое обнаружение аддонов, доступ к документации, проверенные навыки.
6. **[architecture/04_MULTI_AGENT_SECURITY_RU.md](architecture/04_MULTI_AGENT_SECURITY_RU.md)** — безопасность, scopes, leases, handoff, восстановление.
7. **[architecture/05_ROADMAP_AND_ACCEPTANCE_RU.md](architecture/05_ROADMAP_AND_ACCEPTANCE_RU.md)** — E0–E8 и BAIB-001…033: фактический backlog, зависимости, критерии закрытия.
8. **[architecture/06_VERTICAL_SLICES_AND_QA_RU.md](architecture/06_VERTICAL_SLICES_AND_QA_RU.md)** — 8 сквозных тестов: Нэйри, ресницы, StableGen, мультиагентный handoff, Дымок.
9. **[architecture/07_REUSE_AUDIT_AND_ADRS_RU.md](architecture/07_REUSE_AUDIT_AND_ADRS_RU.md)** — решения ADR и что заимствовать/не тянуть в ядро.
10. **[DECISIONS_AND_GATES.md](DECISIONS_AND_GATES.md)** и **[TEST_RUNBOOK.md](TEST_RUNBOOK.md)** — вопросы на утверждение и реальные шаги проверки.

## Полный архив знания в этом репозитории

- **[MASTER_ARCHITECTURE_RU.md](MASTER_ARCHITECTURE_RU.md)** — единый большой текст v2, объединяющий семь тематических глав; для удобства читать целиком. Исторические статусы в нём являются снимком на момент написания — при конфликте доверять `LIVE_STATUS_AND_GLM_REVIEW.md`.
- **[legacy/ARCHITECTURE_V1_RU.md](legacy/ARCHITECTURE_V1_RU.md)** — ранняя архитектура P0–P8, включая 18 задач и исходные решения (сохранена как исторический слой).
- **[legacy/DEEP_RESEARCH_2026-11-04_RU.md](legacy/DEEP_RESEARCH_2026-11-04_RU.md)** — подробный технический обзор 3DCodeBench, BlenderWorld, Infinigen, BlenderProc, Harbor, MCP, StableGen и лицензий; это **исследовательские кандидаты**, не уже принятые зависимости.
- **[knowledge/SOURCES_RU.md](knowledge/SOURCES_RU.md)** — 40 источников Blender Manual/API, аддонов, процедур и учебных материалов; [матрица навыков](knowledge/SKILL_MATRIX_RU.md), [правила прав](knowledge/LICENSES_AND_SCOPE_RU.md), [гайд для агентов](knowledge/AGENT_GUIDE_RU.md).
- **[contracts/](contracts/)** — 5 схем JSON Schema 2020-12; [examples/](examples/) — 6 примеров; [tests/test_schemas.py](tests/test_schemas.py) — контрактные тесты. В `tools/create_contracts.py` — исходный генератор этого пакета (не production runtime).
- **[EXTERNAL_SOURCES_AND_RIGHTS.md](EXTERNAL_SOURCES_AND_RIGHTS.md)** — референсы, назначение заимствований, статус проверки прав.

## Главное инженерное решение

Продукт — **Bridge Gateway** (отдельный Python-процесс: MCP, авторизация, диспетчер задач, capability registry, знания, согласованные изменения и handoff) + **Blender Host add-on** (главный поток `bpy`, read-only inspector, камера, контролируемые инструменты, candidate, verify/commit). Rig Studio, StableGen, Auto-Rig Pro, Faceit, RetopoFlow и прочие — **независимые provider-адаптеры**, не ядро. GUI, MCP и CLI вызывают **одну реализацию типизированной операции**, а не три несовместимых.

Действия с оригиналом: `observe → plan → candidate(workspace) → verify → approval → guarded commit → evidence/recovery`. Операции, для которых нельзя обеспечить эту цепочку, должны быть явно ограничены или отклонены. Освоение новых аддонов: `discover → read documentation → trial in isolated scene → independent verification → verified skill with scope → sharing across agents`.

**Критические запреты:** raw Python в авторском `.blend`, слепое merge черновых PR, использование Blender Undo как универсальной транзакции, объявление 1607 позиций каталога «установленными», автоматическое переобучение моделей на чужой документации.

## Исходники и решения, которые уже существуют

- [Текущий архитектурный RFC](../PROPOSAL_BLENDER_AI_BRIDGE_CHARACTER_STUDIO.md), [Issue #1](https://github.com/WeLizard/Rig-Studio/issues/1).
- [Манифест действительно включённых аддонов](../INSTALLED_ADDONS_MANIFEST.md), [спека старой версии камеры](../AI_AGENT_CAMERA_SPEC.md), [каталог расширений](../installed_addons_full.json) — последний содержит общий каталог, не список установленных.
- [PR #2 AI_AGENT Camera](https://github.com/WeLizard/Rig-Studio/pull/2), [PR #3 Scene Inspector](https://github.com/WeLizard/Rig-Studio/pull/3), [PR #4 Skill Lab](https://github.com/WeLizard/Rig-Studio/pull/4) — на момент составления все открыты как draft.
- `rig_studio/ai_bridge/`: мост MCP/TCP с исполнением Python и слабым sandbox. Использовать как *источник проверенных идей*, но не объявлять его безопасной продакшн-платформой.
- `rig_studio/adapter.py`: существующий API Rig Studio `execute()`, требования по потокам, проверки профилей/ревизий.

## Проверка сохранённых контрактов

В корне `docs/blender-ai-bridge` (при запуске как обычного пакета исходников):

```powershell
py -3 -m pip install jsonschema
py -3 -m unittest discover -s tests -v
```

Пять контрактных тестов пройдены 2026-11-04 при подготовке этого архива. Они **не доказывают** работу Gateway/Host/Blender. Для тестирования на реальном Blender см. [TEST_RUNBOOK.md](TEST_RUNBOOK.md).

## Стратегия GitHub

Этот комплект в **отдельном документационном PR**, без редактирования исходников и без включения CI. Считать мастер-ветку источником работающего кода, а этот пакет — совместно ревьюируемым предложением архитектуры до решения о месте отдельного репозитория Bridge. После ревью решения можно переносить по частям, сохранив provenance и ссылки на PR.
