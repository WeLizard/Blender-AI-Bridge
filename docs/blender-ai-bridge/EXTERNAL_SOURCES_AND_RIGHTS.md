# Источники, что можно переиспользовать и что требует лицензионной проверки

**Цель:** не собирать в runtime «всё хорошее с GitHub», а конкретно использовать чужие решения для задач Bridge. Здесь только навигация, независимые аннотации и архитектурные выводы, **без копирования стороннего кода**.

| Источник | Прямой URL | Конкретная польза | Решение по интеграции | Правовой/технический gate |
| --- | --- | --- | --- | --- |
| Blender Lab MCP (официальный) | https://projects.blender.org/lab/blender_mcp | transport + Blender Python + справка | изучить текущую реализацию, перенять интерфейсы / совместимость | GPL-3.0+, официальный warning об опасном raw Python; не объявлять sandbox |
| Blender API 5.2 | https://docs.blender.org/api/5.2/index.html | `bpy`, `bmesh`, `mathutils`, `gpu`, `Scene.ray_cast`, `ID.session_uid` | первичная документация и RAG/FTS | по версиям; `session_uid` не application persistent UUID |
| Blender Manual 5.2 | https://docs.blender.org/manual/en/5.2/index.html | понятия и UI | lookup docs EN/RU | CC BY-SA и исключения; не копировать целиком без provenance |
| MCP | https://modelcontextprotocol.io/specification/2026-07-28/server/tools | tool discovery и invoke | интерфейс Gateway | не даёт транзакций/авторизации сам по себе |
| Agent Skills | https://agentskills.io/specification | `SKILL.md`, portable procedures | экспорт/импорт навыков | не заменяет host tests/evidence |
| 3DCodeBench | https://github.com/gaoypeng/3dcodebench | Blender 5.0 coding tasks; 212 категорий, 12 720 instances, model logs | внешний benchmark для Skills, не engine | **README пишет MIT, GitHub отмечает Apache-2.0, factories BSD-3-Clause** — прочитать точные LICENSE по нужным путям, отдельно подтвердить dataset/use rights |
| BlenderWorld | https://github.com/QwenLM/BlenderWorld | 223 реальных задачи, 2 651 критерий | внешний evaluator/QA | совместимость с версией Blender, лицензия dataset и rubric отдельно |
| Infinigen | https://github.com/princeton-vl/infinigen | генерация процедурных тестовых сцен | изолированный data-factory | BSD-3-Clause исходный repo; лицензии ассетов/данных отдельно |
| BlenderProc | https://github.com/DLR-RM/BlenderProc | синтетический рендер и измерения | внешний QA/benchmark harness | GPLv3; не ядро runtime |
| MCP for Blender (community) | https://github.com/ahujasid/mcp-for-blender | scene inspection patterns, external generators | примеры для сравнения tool API | проверить актуальный commit/license/version до copy |
| StableGen | https://github.com/sakalond/StableGen/wiki/ | scene snapshots, queue, retry, ComfyUI texture workflow | адаптер провайдера к установленному аддону | GPL + внешние модели; не копировать внутреннюю очередь в Gateway |
| RetopoFlow 4 | https://docs.retopoflow.com/ | ретопология, контекстные modal инструменты | UI fallback / проверенный provider where possible | v4 радикально отличается от v3; коммерческие non-code ресурсы отдельно |
| UCUPaint | https://ucupumar.github.io/ucupaint-wiki/ | материалы/слои/маски/bake | provider после live-version probe | установлен, но **выключен** по манифесту 2026-11-03 |
| Auto-Rig Pro | https://www.lucky3d.fr/auto-rig-pro/doc/ | риг, skinning, export by Python script | provider с версиями и preflight | не распределять платные ассеты или документацию как датасет |
| ComfyUI API | https://docs.comfy.org/development/comfyui-server/comms_routes | очередь `/prompt`, `/ws`, история заданий | внешний job provider | отказ/повтор с idempotency и provenance, не смешивать с Blender transaction |
| SQLite FTS5 | https://www.sqlite.org/fts5.html | быстрый локальный поиск справки/skill | предпочтительный индекс первого этапа | достаточно лексического retrieval, vector позже |
| SQLite WAL | https://www.sqlite.org/wal.html | multi-reader + single writer journaling | metadata/status DB | настройки нужны под локальную FS; не хранить модель/текстуры прямо в SQLite |
| LangGraph, A2A, LiteLLM, Langfuse, Harbor | см. [legacy research](legacy/DEEP_RESEARCH_2026-11-04_RU.md) | потенциальные интеграции | **не обязательны** на E0–E2 | зависимость только после конкретной потребности / измеримого выигрыша |

### Что запрещено автоматизировать без отдельного решения

- Копирование исходников чужих аддонов в наш репозиторий без проверки лицензии и зависимости.
- Тренировка коммерческих моделей на материалах, для которых отсутствуют разрешённые права.
- Запуск чужих scripts (benchmarks и skills) с доступом к авторскому `.blend`, API keys, Steam config, файловой системе пользователя.
- Объявлять «поддерживаем все аддоны» на основании `installed_addons_full.json`: это снимок каталога, не факт scriptability, совместимости или установки.

Для полного расширенного списка ссылок: [knowledge/SOURCES_RU.md](knowledge/SOURCES_RU.md) и [legacy/DEEP_RESEARCH_2026-11-04_RU.md](legacy/DEEP_RESEARCH_2026-11-04_RU.md).
