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
