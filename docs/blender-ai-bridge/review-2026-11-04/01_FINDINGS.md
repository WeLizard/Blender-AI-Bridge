# Разбор: что уже есть, чего нет, что блокирует интеграцию

Основание и ревизии — в [README](README.md). Важное различие: дефект существующей функции, недостающий будущий runtime и риск архитектурного решения — три разных статуса. Нельзя называть JSON, принятый схемой, успешным обходом несуществующего Gateway.

## 1. Матрица соответствия всей архитектуре

| Подсистема v2 | Наблюдаемое состояние | Решение |
|---|---|---|
| Независимый Gateway | В исследованном наборе PR отсутствует; есть проект и схемы | Реализовать отдельный Python-пакет без импорта bpy; не выдавать Rig Studio execute за Gateway |
| Host transport | Legacy TCP исполняет Python через exec | Сохранить как явно небезопасный dev-канал; построить ограниченный typed dispatcher |
| Host lifecycle | Есть register/timers/CLI у legacy bridge | Переиспользовать после проверки unload/load/epoch, не копировать весь сервер вслепую |
| Identity и revisions | Rig Studio имеет собственные профили и scene tokens | Они не являются универсальной версией произвольной сцены; нужен отдельный Host state tracker |
| Scene Inspector | PR #3 читает метаданные без model.register | Подходящая отправная точка; недостаточен для полного dependency graph |
| Камера и наблюдение | PR #2 и существующие live_view/agent_view, внешний GLM smoke | Интегрировать после lifecycle/freshness/pixel-contract исправлений |
| Candidate workspace | Описан в v2; общего реализованного менеджера нет | Сначала отдельные файловые кандидаты и зависимости, не live datablock merge |
| Jobs, leases, recovery | Описаны; production coordinator отсутствует | Минимум нужен в E1/E2, а не только E6 |
| Capability registry | В Rig Studio ограниченный специализированный реестр | Общий operation-level descriptor и provider lifecycle отдельно |
| Knowledge Base | Есть список источников и сборочный комплект | Нужен реальный versioned local index и доказательство скачанных источников |
| Skill Laboratory | PR #4 — SQLite прототип записей | Не путать с runner, verifier, политиками доверия и реальным обучением |
| Multi-agent handoff | JSON-форма и архитектурное описание | Нужен task-owned state и независимая выдача полномочий |
| Character Studio | RFC, не готовый редактор | Остаётся downstream-провайдером, не блокирует первые generic инструменты |
| Экспорт | Нативные/сторонние экспортёры и проектные проверки | Нужна проверка файла и round-trip; FINISHED недостаточно |
| OS sandbox | Заявлен как требование, реализации нет | Отдельный обязательный gate для недоверенного кода; subprocess сам по себе не изоляция |
| Дообучение моделей | Не реализовано и не нужно MVP | После инструментального E2E, лицензий, holdout и измеримого выигрыша |

## 2. Контракты: пять зелёных тестов не проверяют полномочия

Файлы: `contracts/command.v1.schema.json`, `skill.v1.schema.json`, `result.v1.schema.json`; байты закреплены в probe script.

| ID | Воспроизводимый вход | Что наблюдается | Где исправлять |
|---|---|---|---|
| C01 | У UV preview заменить mode=candidate на read, убрать lease/revision | Схема принимает | Runtime выводит effects из доверенного capability descriptor, не из mode клиента |
| C02 | Внешний host_id и scene_ref.host_id различаются | Схема принимает | Semantic resolver + точная привязка транспорта к host instance |
| C03 | expected_revision=41 при scene_ref.revision=42 | Схема принимает | Preflight и повторная проверка на Host непосредственно перед операцией |
| C04 | principal_id=owner и выдуманная строка approval_token | Схема принимает | Auth middleware и server-side approval record; поле запроса не удостоверение |
| C05 | verified skill, reviewer=author, три выдуманных UUID run_ids | Схема принимает | Certification service проверяет личности, фактические записи испытаний и их содержимое |
| C06 | Step вызывает tool вне capabilities | Схема принимает | Проверка ссылочной целостности рецепта и декларации эффектов |
| C07 | verified=true, evidence=[] | Схема принимает | Уточнить семантику verified; сертификат/проверяемое evidence обязательны для подтверждённой работы |
| C08 | status=ok одновременно с error | Схема принимает | Однозначный discriminated result, негативные schema-тесты |

Часть проверок принципиально невозможно выразить одной JSON Schema: наличие токена, полномочия пользователя, свежесть сцены, существование evidence. Поэтому не добавлять фиктивные regex вместо runtime. Разделить `parse_envelope`, `authenticate`, `resolve_capability`, `authorize_effects`, `resolve_targets`, `preflight`, `dispatch`, `verify_result`.

Поле `verified` сейчас перегружено: сохранность PNG, исполнение команды и пригодность модели для производства — не одно доказательство. Предлагается `execution_status`, `validation_status`, `validation_policy_id`, `evidence_refs`; финальный публичный статус вычисляет сервер. Для наблюдений явно указывать, что именно проверено.

## 3. Камера PR #2 — пригодный прототип с реальными границами

Исследован `rig_studio/agent_camera.py` (blob d337bb12…). Отдельно сохранён внешний GLM host smoke; ниже не повторение этого теста.

### F-CAM-01. Неполный отпечаток геометрии — воспроизведено на mock API

`_geometry_digest`, строки 226–251, хэширует координаты вершин и плоский массив `mesh.loops.vertex_index`, но не границы полигонов (`loop_start/loop_total`). Один шестиугольник и две треугольные грани могут иметь одинаковые координаты и плоский массив индексов, но разные поверхности. G01 подтверждает одинаковый digest для разных разбиений. Это не криптографическая коллизия SHA256: входные данные неполны.

Для типов не MESH содержимое геометрии вообще не включается (G02), хотя framing допускает CURVE/SURFACE/FONT/META. Изменения units также не меняют digest (G03); pick использует сохранённый scale. Требуется либо инвалидировать по единицам/геометрии, либо явно заявить snapshot-basis; нельзя молча смешивать новый hit со старой физической шкалой.

Исправление: snapshot-specific observation manifest, тип и режим геометрии, boundaries полигонов, поддержанные evaluated surfaces/instances, контекст видимости. Неподдерживаемый тип — `pick_supported=false`, не ложная свежесть. Полный hash считать по целевому scope и только в нужных точках; быстрые события дают invalidation, но не заменяют digest перед действием.

### F-CAM-02. Координаты пикселей — арифметически воспроизведено

`_project` (строки 60–72) возвращает непрерывные координаты от краёв пиксельной сетки. `camera.pick` (строка 475) добавляет 0.5 как для целочисленного индекса пикселя. Для identity-проекции центр [0,0,0] → [320,240] в 640×480, затем обратное преобразование даёт NDC [0.0015625,-0.00208333], а не [0,0].

Само прибавление половины пикселя правильно для целочисленного адреса пикселя; ошибка — отсутствие единого договора при project→pick. Выбрать `continuous_pixel_edges` для API либо отдельное `pixel_index` и обязательное преобразование. Добавить round-trip tests по всем углам, центру, нецелым координатам, pixel aspect, orthographic/perspective.

### F-CAM-03. Read-only нельзя определять количеством объектов сцены

`_rig` создаёт unlinked Camera/Object/Empty в `bpy.data` и держит `_RIGS`. Это не объекты коллекции сцены, но реальные runtime datablocks. `_state` возвращает жёстко заданные флаги неизменности, не измеряя её. В модуле отсутствует явная очистка `_RIGS` при unregister/load; необходимо проверить подключение lifecycle в вызывающем аддоне, не предполагать его.

Правильный инвариант: авторские ID/данные неизменны; собственные временные ID разрешены, маркированы, не протекают в save/reopen и освобождаются при unload/load/failure. Capture создаёт PNG — это отдельный разрешаемый файловый эффект. Read-only не должно означать запрет нужного снимка или ложное «вообще ни одной записи».

### F-CAM-04. Проверки, которым всё ещё нужен Host

- Соответствие `ray_cast` фактически нарисованным объектам: hidden/local view/collections/instances и временная изоляция targets.
- Возвращаемый face_index относится к evaluated геометрии и не должен адресовать исходную сетку без mapping.
- Хранение render/view-layer/color-management/visibility fingerprint, а не только геометрии.
- Анализ коэффициента `2.0 * margin * factor` в ortho framing: возможен лишний запас в два раза; это статическая гипотеза, требуется тест bbox-вписывания с реальной projection matrix.
- Отказ при вырожденных матрицах, NaN, сценах сверх бюджета, load/undo/redo и смене единиц.
- Cleanup после неуспешного кадра и многократного register/unregister; file collision/overwrite scope.

## 4. Scene Inspector PR #3 — полезный обзор, не полная семантика сцены

`scene_inspector.py` намеренно не оценивает модификаторы и не требует профиля Rig Studio. Это сохраняем. Но архитектура требует больше:

1. `inventory_hash` описывает состав имен/типов/data names. В коде честно сказано, что это не write guard. Не переиспользовать его в commit.
2. `scene.object.inspect` разбивает массивы по offset без snapshot/fingerprint. Между страницами можно переупорядочить shape keys/кости/модификаторы и получить несогласованный отчёт. Нужен immutable paged snapshot и независимый cursor каждой секции.
3. В списке модификаторов есть name/type, но нет ссылки на Armature modifier.object; constraints без targets; pose bone constraints и animation у Key datablock не представлены. Следовательно, это ещё не полная связь «меш → риг → мимика → actions».
4. `obj.bound_box` назван static original, но контракт должен однозначно определять authoring/evaluated режим и unavailable sentinel. Для exact authoring bounds рассчитывать по исходным вершинам с лимитом; для evaluated — по соответствующему depsgraph. Не выводить физический размер только из удобного cached bbox без указания основы.
5. Shared data, linked libraries, overrides, drivers, node/image dependencies, GN instances, action slots и visibility context — отдельные поддерживаемые профили отчёта, с `unsupported` и payload budgets.

Это недостающее покрытие целевой архитектуры, не утверждение, что прототип обещал все эти возможности.

## 5. Skill Laboratory PR #4 — хранение заявлений не равно освоению навыка

`experiments/bridge_skill_lab/store.py` прямо предупреждает, что не является sandbox и не должен выставлять verify_case/promote агентам. Это верно и должно сохраниться.

Обнаруженные архитектурные разрывы:

- Автор рецепта сам перечисляет tests; promote принимает наличие хотя бы одного успешного verification для каждого выбранного автором case. Нет доверенной независимой test policy, holdout-набора и правила обработки последующих провалов.
- `available(tools)` сравнивает строковые tool IDs, не версии Blender/addons/provider schemas или сертификаты. Обновлённый несовместимый провайдер может выглядеть доступным по имени.
- SHA256 строка trace/evidence не подтверждает наличие или правильность артефакта; нужен resolver принадлежащего task evidence.
- Неравенство agent_id/verifier_id — дополнительная проверка, не независимость принципалов. Идентичность устанавливается снаружи; одна модель под другой строкой не новый reviewer.
- Нет revocation/quarantine/recertification state для нового addon fingerprint.
- Формат PR #4 (`id/tools/arguments`) расходится с v2 (`skill_id/capabilities/args`). Нужны explicit миграция и schema_version; нельзя рассчитывать на совпадение JSON по названию сущности.

Вывод: сохранить как изолированный прототип persistent store, не подключать к автопубликации production skills до certification service. Обучение весов по-прежнему отдельный необязательный путь.

## 6. Legacy transport — отдельная зона доверия

В исследованном `mcp_to_blender_server.py::_execute_code` выполняется `exec(code, namespace)` внутри WeakSandboxForLLM. Typed операции поверх этого не устраняют альтернативный путь raw Python. Нельзя одновременно оставлять недоверенным агентам старый socket и заявлять, что Gateway запретил raw execution.

Миграция: явный developer/unsafe режим, локальное доверенное подключение, заметный индикатор, отдельный scope. Production-клиенты получают только новый authenticated typed endpoint. Не отключать существующий пользовательский мост без согласования, но его наличие должно блокировать сертификацию режима «изолированное исполнение». Изоляция LAB требует ограничений ОС, а не списка запрещённых Python-функций.

## 7. Что не проверено в этом проходе

Не запускались Blender, Rig Studio full suite, реальный addon probe, Windows sandbox, графический rollback, export round-trip, процессы сторонних моделей. Нет доступа к содержимому коммерческих установок или исходникам локального HTTP-моста. Полный аудит специализированного rigging engine RS1–RS7 вне этого Bridge-review; его текущие safeguards сохраняются и проходят отдельную регрессию при интеграции.

## 8. Приоритет исправлений

P0 перед изменениями сцен: server-owned effects/auth; host target/fencing; canonical task journal; source/candidate dependency policy.
P1 перед наблюдением как основанием действий: freshness камеры и pixel contract; inspector snapshot consistency; lifecycle runtime ID.
P1 перед публикацией навыков: trusted tests/evidence/versioned certification/revocation.
P2 после первого E2E: красивые кадры, специализированные аддоны, selective live merge, обучения весов.
