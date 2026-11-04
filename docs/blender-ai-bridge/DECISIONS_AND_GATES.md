# Решения для Astra — что утвердить до опасного кода

Здесь **архитектурные предложения, не автоматически утверждённые решения владельца**. Подробные аргументы — `architecture/07_REUSE_AUDIT_AND_ADRS_RU.md`, зависимости — `architecture/05_ROADMAP_AND_ACCEPTANCE_RU.md`.

| ID | Вопрос | Предлагаемый ответ | Как доказать |
| --- | --- | --- | --- |
| D-01 | Где хранить Bridge | отдельный repo с Host/Gateway, Rig Studio provider отдельно; этот doc PR — временный source | найдено ли текущее локальное/удалённое repo, нет дубля |
| D-02 | Каким протоколом общаться с ИИ | MCP public tools + local typed IPC | одинаковые поля, ошибки и версионирование для GPT/Claude/DeepSeek/Qwen/GLM |
| D-03 | Где исполнять `bpy` | только Blender Host в main thread | тесты на отказ вызова из thread и в background|
| D-04 | Что можно делать модели | по умолчанию только typed inspect / plan; write по scope и после проверки | schema+runtime authorization & negative tests |
| D-05 | Как не испортить .blend | immutable originals, workspace candidates, controlled promotion, backup and recovery | сравнение сцены, failure injection между фазами commit |
| D-06 | Как адресовать объекты | session transient ID + persistent app-specific metadata + scene revision | rename, save/reopen, link/append, duplicate, undo/redo |
| D-07 | Как делить сцену между агентами | single write lease / optimistic revision; handoff без write lease | конфликт, устаревшая команда, ручные изменения между чтением и commit |
| D-08 | Когда аддон доступен | installed → enabled → version probed → capability smoke → explicit allow | fallback на unsupported/no API, fail closed |
| D-09 | Как агент учится | docs + isolated trial + independent evaluation + versioned skill | hidden tests, no self-certified verified, transferable execution |
| D-10 | Когда подключать фреймворки | не навязывать LangGraph/LiteLLM/Harbor сразу | измеренный failure/recovery cost после E2 |

## Gate для MVP (принцип «сначала безопасно, потом умно»)

**G0 — Repo/provenance:** известно, какой компонент реально запущен у пользователя; документированы ports/transports/версии и отличия legacy HTTP от MCP.

**G1 — Read-only:** 2 агента + один Host могут получить snapshot сцены, rig, shape keys, camera, но исходная Нэйри и её `.blend` остаются неизменными; нет unsafe execute path через public Gateway.

**G2 — Candidate:** агент может применить одну native операцию к отдельному `.blend`, сравнить mesh+materials/weights+camera state с исходным, попросить подтверждение и сохранить candidate.

**G3 — Recovery:** тест падения/отмены не приводит к перезаписи исходника; журнал позволяет различить partial commit, repeat/idempotency и успешно подтверждённый результат.

**G4 — Addons:** Rig Studio и хотя бы один native provider включаются через единый registry; чужие аддоны изолированы, их версии/контракты проверены.

**G5 — Skill Lab:** новый, не знающий операцию агент освоил её на 3+ различных задачах, прошёл независимый evaluator и экспортировал portable verified skill, который способен запустить второй агент.

Пока не прошли G1–G3, не пытаться «обучить всё Blender» и не превращать Legacy HTTP/MCP в продакшн API.
