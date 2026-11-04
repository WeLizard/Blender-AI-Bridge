# Сквозные сценарии, протокол испытаний и качество результата

В архитектуре самое важное — не наличие классов и модулей, а способность довести реальное задание до проверенного результата. Каждый сценарий ниже оформлен так, чтобы его можно было превратить в GitHub Issue/host smoke без додумывания требований.

## VS-01. Любой агент видит Нэйри, ничего не трогая

**Исходные данные:** копия реальной `Neiri-BaseBody.blend`, Blender 5.2.3, готовый rig/shape keys/actions/материалы.

**Действия:** (1) Gateway авторизует observer; (2) Host выдаёт `scene.inspect` с объектами; (3) `scene.object.inspect` перечисляет rig и mesh; (4) `camera.capture` делает FRONT/SIDE/BACK через отдельную camera state, сохраняет PNG+sidecars; (5) `camera.pick` даёт точки и расстояния до разрешённой поверхности; (6) другой агент повторяет данные через тот же API.

**Проверки:** нулевое изменение всех исходных ID (в том числе custom properties; read-only не добавляет UUID), исходного файла на диске, сцены/камеры, mode/selection/active object, shape key values, armature pose, actions, materials, UV, драйверов. Кадры привязаны к snapshot revision; камеру нельзя считать калиброванной без метаданных.

**Отказ:** если GPUOffScreen недоступен, Bridge возвращает `CAPABILITY_UNAVAILABLE` и возможный альтернативный render-workflow; не пишет «снимок сделан» без PNG.

## VS-02. Перестроить реснички Нэйри без потери силуэта

**ТЗ:** уменьшить число полигонов, сохранить исходное положение и видимый силуэт, не вытягивать ресницы, не трогать лицо, глаза и общий риг. Реснички могут состоять из нескольких частей; согласованный результат сравниваем в FRONT/SIDE/3-4 косых ракурсах.

**Путь:** locate source by stable or scoped ref → capture before/evidence → create isolated candidate → plan `retopo` technique → execute deterministic mesh ops → compute `polycount`, bbox extents, boundary graph, non-manifold flags, silhouette error at fixed camera poses → capture after with identical matrices → owner review → export candidate as new asset or apply in approved workspace.

**Метрики:** `faces_before/after`, `triangles_before/after`, `max_surface_deviation` в единицах Blender (с учётом scale length), projected silhouette IoU or contour distances on same cameras, seam/manifold policy and normals. Нельзя выставить универсальную допустимую ошибку без заданного допуском ТЗ.

**Запрет:** нельзя засчитывать «60% меньше полигонов» как успех при нарушенном силуэте. Нельзя объявлять правильную quads-only топологию универсальным требованием, если реальный workflow допускает треугольники. Не превращать полосу ресниц в неадекватный объём.

**Принятие:** исходный datablock и source file не менялись, candidate содержит доказательства. Как минимум один независимый человек/агент согласовывает художественный результат. Если декоративная оценка спорна — статус `needs_human_review`.

## VS-03. StableGen: дырки в текстуре под грудью

**ТЗ:** пересоздать текстуры в сцене с уже имеющимися камерами, добиться покрытия поверхностей, не менять материалы исходника и не потерять output files.

**Что Bridge не должен делать:** заново расставлять камеры только потому, что в tutorial использовалась кнопка Add Cameras; без доказательств списывать дыры на удалённые камеры или неверный capture count.

**Путь:** inspect active StableGen job metadata → read documented camera/projection settings (via provider) → count cameras and actual generated frames → inspect mask/normal/direction and occlusion for missing surfaces → propose additional camera/view angle only if metrics support hypothesis → clone scene, run candidate job, wait for result ID → independent artifact verify (images/material assignments/UV/coverage) → compare before/after.

**Сложность:** текстурное покрытие зависит не только от количества камер, но и от нормалей, направления проекций, непрозрачных частей, пересечений и соответствия UV; агенту нельзя сводить всё к одному чекбоксу. Внешние ComfyUI задания могут завершиться после отмены Blender task, поэтому требуется provenance/job ID.

**Принятие:** изменённые карты помечены новыми версиями, оригинальные текстуры сохранены, данные о камерах и сгенерированных кадрах совпадают с действительными файлами. При неполном покрытии — `inconclusive/fail`, не `success`.

## VS-04. Claude → DeepSeek → GPT: передача без потери контекста

**ТЗ:** Claude исследует сцену, DeepSeek предлагает новую причёску и делает preview, GPT проверяет, владелец принимает.

1. Claude использует `scene.inspect` + `docs.search`, составляет task summary и evidence IDs.
2. Gateway создаёт immutable handoff packet, но не пересылает чужие секреты и не выдаёт lease автоматически.
3. DeepSeek отдельно подтверждает права, revalidates scene, получает candidate lease.
4. Host создаёт копию исходника, прикрепляет причёску как отдельный asset candidate и проверяет anchors/rig/проекции.
5. GPT получает отчёт и изображения *до* и *после*, не обязательно исходные геометрические массивы; даёт findings.
6. Owner принимает или отправляет на правку; при ручном изменении Нэйри после snapshot задача конфликтует и требует rebase/review.

**Принятие:** второй агент не зависит от системных prompt-особенностей первого; сообщения ограничены подтверждённым handoff contract; исходник нетронут; lease не передавался через текст.

## VS-05. Новый аддон, которого никто не знает

**Исходные данные:** только установленный и включённый неизвестный addon. Модель не обучена работе с ним.

**Путь:** discover module/RNA → readable feature list + unavailable actions → isolate lab-scene → read versioned docs/local metadata → plan bounded test → run → independent verify → refine with max attempts/budget → run withheld fixture → owner/reviewer approval → publish skill version → another model runs skill.

**Ключевая проверка:** если после первого успешного теста заменить addon на несовместимую версию — прежний `verified` skill автоматически не может вызываться как будто он проверен на новой версии. Если public API отсутствует — честный Tier C/D.

## VS-06. Восстановление после падения

**Симуляция:** принудительно завершаем отдельный lab Blender во время операции, которая уже создала часть временных файлов. Затем повторно запускаем Gateway/Host.

**Ожидаемый итог:** journal фиксирует last committed step, in-flight task = `RECOVERY_REQUIRED`, candidate помечен incomplete, source file hash unchanged, side effects reviewed, повтор выполнения по тому же idempotency key не создаёт второй exported asset. Исправления — в отдельной задаче восстановления с журналом.

## VS-07. UI fallback для модального инструмента

**Пример:** RetopoFlow4 операция, которую нельзя надёжно выполнить через documented bpy operator.

**Правила:** только dedicated lab GUI/workspace с прицельным viewport и закрытым остальным UI; перед каждым click подтверждать screenshot + window/area ID; after each gesture verify state; интерпретировать моделью не более N ограниченных действий до очередного checkpoint; если окно потеряло фокус или сменило layout — STOP, а не продолжать слепо кликать.

**Принятие:** ни один UI gesture не исполняется на авторском GUI без явного выбора пользователем; контрольная сцена воспроизводима на заданном размере экрана/версии аддона; если не воспроизводится — Tier C experimental.

## VS-08. Дымок и Шустрик — не-гуманоиды

На примере Dymok проверяем, что универсальный Scene Inspector не предполагает только human biped, Character Blueprint не навязывает чужой rig archetype, хвост/ушки/лапки и силуэт не удаляются ради автоматической совместимости одежды. Наследовать ограничения Нэйри нельзя. Все сценарии должны работать без Character Studio при простом read-only анализе модели.

## Полезные проверки из Blender API

| Проверка | Технический метод | Ограничение |
|---|---|---|
| Object/bone hierarchy | `bpy.data.objects`, `Armature.bones`, constraints | original vs evaluated раздельно |
| Mesh sanity | `bmesh`, islands, manifold policy | оценка пригодности зависит от задачи |
| Current/deformed geometry | `obj.evaluated_get(depsgraph).to_mesh(); to_mesh_clear()` | временный mesh недолговечен |
| Collision | evaluated mesh BVH / sampled intersection | gross intersection не всегда clipping во всех анимациях |
| UV | loops / UV island analysis / overlap with policy | mirror/stack/UDIM могут быть допустимы |
| Visual compare | camera matrices + identical settings + image diff | разница цвета/света не всегда geometry defect |
| Bone weight validation | vertex groups and sampled poses | `Σ weights = 1` не гарантия красивой деформации |
| Save/reopen | open candidate in isolated worker, compare manifest | не подтверждает поведение всех экспортёров |
| Export | export FBX/GLB → reopen in target import tool | engine-specific differences обязательно учитывать |

## Обязательные fault-injection тесты перед релизом

1. Нет `bpy` в Gateway.
2. Аддон есть на диске, но выключен.
3. Аддон включён, но версия неизвестна/иная.
4. Оператор не проходит `poll()`.
5. Отсутствует нужный `VIEW_3D`/`Region`.
6. Второй агент одновременно хочет WRITE.
7. Пользователь меняет pose во время candidate generation.
8. Повтор MCP вызова с тем же idempotency key.
9. Просроченный screenshot при попытке `camera.pick`.
10. Падение Blender до завершения preview.
11. Падение после внешнего PNG output и до фиксации journal.
12. Неверный путь вывода (доступ в чужой каталог).
13. Несохранённая сцена и внешний linked asset.
14. Объект переименован/удалён после snapshot.
15. Экспортёр возвращает FINISHED без нужного файла.
16. Неизвестный код из addon README требует выполнение shell-команды.
17. Огромный текст/меш превышает лимит tool result.
18. Матрица world/camera содержит NaN или нулевой determinant.
19. Веб-сеть отключена, документация доступна только локально.
20. Проверяющий агент пытается поставить собственному навыку `verified`.

## Definition of Done для первого настоящего релиза

- Не менее двух разных агентных клиентов успешно используют **один и тот же контракт**.
- Обозревают существующую заригганную модель без регистрации в Rig Studio и без изменений оригинала.
- Применяют одну native candidate operation с защитой от устаревшей ревизии и повторного запроса.
- Есть честный recovery path после контролируемого crash.
- Есть один tested addon adapter и один skill с независимой проверкой.
- Исходники и пути пользователя не передаются в облако без согласия.
- После save/reopen модель и внешние ассеты сохранны.
- Все статусы QA подтверждены локальными логами, не голословно.
