# Astra — техническая передача Blender AI Bridge (2026-11-04)

## Что просит владелец

Разработать **универсальный AI Bridge для Blender**, а не ассистента только под Qwen. У руля может быть GPT, Claude, DeepSeek, GLM, Qwen или другой агент. Если агент не знает Blender или недавно установленный аддон, он должен получить справку, провести безопасные эксперименты в отдельной среде, пройти независимую проверку и сохранить проверенную процедуру в **общую** библиотеку. Позже — факультативно собирать лицензионно чистый датасет для fine-tune; не путать это с общими skills.

## Подтверждённый контекст

- Blender **5.2.3 LTS**, Windows/Steam, по [манифесту от 2026-11-03](../INSTALLED_ADDONS_MANIFEST.md). Пользователь часто держит в GUI авторскую `Neiri-BaseBody.blend`, **не перезаписывать**.
- На машине работает `bl_ext.user_default.mcp` / `127.0.0.1:9876`, протокол `{"type":"execute","code":...}\0` согласно локальному манифесту. В `rig_studio/ai_bridge/` находится копия исходника; `weak_sandbox.py` прямо называет своё ограничение слабым. Существующий MCP **не** безопасная песочница.
- Legacy `blender_ai_bridge` (HTTP+токен) **другой** мост, сейчас обычно отключен в авторском GUI, иногда используется фоновыми Blender. До смены транспорта выяснить фактические зависимости и не удалять дубли.
- `Rig Studio` — отдельный провайдер, не заставлять его быть ядром Gateway. Его `model.register` не предназначен для произвольной уже заригганной Нэйри. Текущие RS4/RS5 не являются гарантированным профессиональным авториггингом и экспортом.
- `installed_addons_full.json`: 1607 позиций **каталога extensions.blender.org**, не 1607 установленных расширений. Live enabled список намного меньше, а версии `1.0.0` в Blender manifest нередко заглушки.
- Вывод экспериментов не должен объявляться «всё зелёное» без подтверждения host smoke, save/reopen и сравнения исходников.

## Состояние GitHub / конкретные результаты предыдущих агентов

- [Issue #1](https://github.com/WeLizard/Rig-Studio/issues/1) — архитектурный эпик, не полный список задач Bridge.
- [PR #2](https://github.com/WeLizard/Rig-Studio/pull/2) (draft) — AI_AGENT Camera. **В комментарии от 2026-11-04** размещён отчёт host smoke на живом Blender 5.2.3 с Нэйри (~81k triangles): все `ensure/frame/capture/pick/measure` прошли; измерение 1 м, сетка персонажа 1.71 м соответствует; исходная камера, объекты и render settings по их проверкам не тронуты. Это **отчёт, размещённый пользователем WeLizard**, который владелец связывает с проверкой GLM, а не независимое перепрохождение нами. Подробности и ограничения: [LIVE_STATUS_AND_GLM_REVIEW.md](LIVE_STATUS_AND_GLM_REVIEW.md).
- [PR #3](https://github.com/WeLizard/Rig-Studio/pull/3) (draft) — универсальный read-only Scene Inspector, unit tests пройдены; native host acceptance для сцены Нэйри в доступных данных не найден.
- [PR #4](https://github.com/WeLizard/Rig-Studio/pull/4) (draft) — экспериментальная общая Skill Laboratory/SQLite, unit tests пройдены; нет end-to-end Blender обучения и безопасного execution engine.
- Пяти тестам JSON Schema для документационных контрактов соответствует PASS 2026-11-04; это не тесты пользовательского Blender.
- Доступный подключённому GitHub репозиторий по теме — `WeLizard/Rig-Studio`, **отдельный `Blender-AI-Bridge` не обнаружен** при проверке. Не создавать дубликат без согласованного решения о размещении.

## Принципиальная архитектура — что проверить, а не переписать всё заново

1. **Gateway вне Blender**: MCP server, discovery, transport/auth, provider/tool registry, role/permission policy, tasks, revisions, leases, knowledge + skill store, handoff.
2. **Blender Host внутри**: строго main thread `bpy`, bounded typed calls, scene inspector, offscreen camera, candidate execution, evidence, rev check.
3. **Одно API**, которое умеет agent-neutral `capabilities()`, `scene.inspect`, `camera.capture`, `tool.preview`, `tool.verify`, `tool.commit`, `tasks.handoff`; схема запросов/результатов в `contracts/`, без raw Python от удалённого клиента.
4. **Состояние источника**: session epoch + persistent asset id + per-scene revision + evaluated geometry snapshot fingerprint. Нельзя считать имя объекта/`as_pointer()` долговечным ID, а общий `inventory_hash` — полноценным guard записи.
5. **Транзакции**: read-only на оригинале, candidate в копии, независимая проверка, явное одобрение commit, atomic/compensating file promotion, recovery-journal. Blender Undo один не восстановит внешний файл или эффект внешнего аддона.
6. **Addon discovery**: наличие на диске ≠ enabled ≠ API verified ≠ safe capability ≠ learned skill. Для closed-source/модальных операций UI fallback лишь на изолированных копиях и под явным контролем.
7. **Обучение любого агента**: документация с версиями, API probe, эксперимент, тесты на невиданных сценах, verified skill со scope и правами, share across agents; SFT/LoRA не часть MVP.
8. **Multi-agent**: агент получает identity/scopes, может читать и предлагать, но write lease + revision только у единственного исполнителя; handoff передаёт контекст, НЕ право записи.
9. **Тесты**: Нэйри read-only; ресницы retopo; coverage StableGen; unknown addon; Claude→DeepSeek→GPT handoff; rollback при crash; Дымок/Шустрик не-гуманоиды. Подробнее `architecture/06_*`.
10. **Компоновка**: не интегрировать обязательные heavy dependencies до первого end-to-end вертикального среза. MCP + Python stdlib/SQLite + Blender bpy + JSON Schema достаточно на E0–E2. 3DCodeBench/BlenderWorld — кандидаты для внешних испытаний, не часть runtime.

## Предлагаемая последовательность работы

**Gate E0 (без кода)**: описать и утвердить реальное расположение исходников Bridge, отличия между двумя текущими мостами, список компонентов, перечень открытых PR, совместимость с Rig Studio, угрозы сети/файлам. Если PR #2 уже host-smoked, скорректировать матрицу зрелости.

**Gate E1 (первый рабочий вертикальный срез)**: создать Gateway↔Host с проверяемым протоколом и авторизацией; только read-only инструменты; два разных совместимых клиента читают одинаковую сцену и метаданные камеры; исходный `.blend` побайтно/по authoring-properties не меняется. Не нужна лаборатория навыков для E1.

**Gate E2**: одна native операция на кандидатной копии, `Plan → Preview → Verify → explicit Accept`, сохранение нового артефакта отдельно, защита от конфликтов, аварийный reboot/recovery. **Не говорить «rollback гарантирован», пока не проверена авария между commit phases**.

**Gate E3**: typed provider для Rig Studio и один простой native Blender tool; отдельные версии и capability smoke. StableGen/Auto-Rig Pro/RetopoFlow позднее после E2.

**Gate E4/E5**: local docs index с provenance + skill library, затем sandboxed learning. **Gate E6**: ownership transfer/handoff. **Gate E7/E8**: production tasks + optional training pipeline.

## Что Astra может исправить немедленно

- Архитектурное несоответствие: в v2 master ранее сказано «PR #2: нет host smoke», а позднее опубликован реальный отчёт. Не переписывать архивную историю; применять актуальный статус из [LIVE_STATUS_AND_GLM_REVIEW.md](LIVE_STATUS_AND_GLM_REVIEW.md).
- Проверить источники и лицензии перед переносом чужого кода. 3DCodeBench README утверждает MIT для кода, GitHub определяет repo как Apache-2.0, эталонные генераторы — BSD-3-Clause; это несоответствие требует чтения точного `LICENSE` и конкретных каталогов.
- Проверить взаимодействие PR #2/#3/#4: все базируются на `main`, объединение требует ревью совместимости, не «git merge всех PR».
- Согласовать canonical serialization `scene_revision`, `capture_token`, `tool effects`, `lease_id`, `approval_id`, `artifact provenance` и failure states.
- Создать понятную иерархию подзадач GitHub Issues на базе `architecture/05_*`, но не плодить дубликаты, если GLM уже создал новые.

## Важные правила владельца (из AGENTS.md)

- Переписываться по-русски; работа в Blender только в главном потоке, один тяжёлый host одновременно.
- Никаких изменений открытой авторской Нэйри в обход копии/подтверждения.
- Не включать GitHub Actions CI; выполнять локальные host smoke и full diff review.
- Тяжёлые рендеры/кэш в `F:` на ПК владельца, разработческие `.studio-cache` вне коммитов, не чистить или удалять старые расширения самовольно.

## Критерий успеха на ближайшем этапе

Разные агенты (например, Claude и DeepSeek) получают через одинаковый протокол реальные объекты/риг/shape keys уже заригганной Нэйри и калиброванный снимок; никаких мутаций авторской сцены, никакого произвольного `exec`, действия и результаты воспроизводимы. Только после этого открывать write path.
