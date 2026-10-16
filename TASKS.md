# Rig Studio — реализация

Полная цель: устанавливаемый локальный аддон, которым человек и агент проходят
от модели до проверенного рига, весов, выразительных движений и поставки.
Исходная спецификация перенесена из задачи «Свой авторигер» Cat_and_Mouse,
уточнение владельца 13.10.2026. История исходной задачи остаётся в том проекте.

- [~] **RS1 — Основа.** Профили, UUID/ревизии, API, JSON, rollback и диагностика
  Rigify реализованы; native install/headless smoke проверены в Blender 5.2.2.
  Базовая приёмка 0.2.1 прошла 32 unit tests; набор 0.2.2 исторически прошёл
  48/48. В актуальном Python 3.11 прогоне проходят 224 unit tests; результат
  прогона из 104 тестов относится к историческому состоянию. Synthetic smoke в Blender
  5.2.2 подтвердил world/local anchor, неизменность исходника и отказ для stale-состояния. Реальный
  GUI Ctrl+Z и полный пользовательский цикл требуют отдельной проверки.
- [~] **RS2 — Модель, виды и точки.** Регистрация частей модели, измерение и
  целевой рост, source fingerprints; собственная вкладка Quad View реализованы.
  В Blender 5.2.2 прошла интегрированная GUI-приёмка 0.2.2 для semantic API
  `view.inspect` / `view.navigate` / `view.observe` на точных runtime-регионах,
  без OS focus и streaming. Проверены axis/front, frame, display, orbit 35°/−8°,
  frame, zoom 1.1, pan (0, 0.02), state restore и display restore. До/после снимки
  front/orbit лично просмотрены; рендеры 1024×437 заняли 0.154/0.140 с каждый.
  Шесть дополнительных снимков 256×109 также успешны. Mesh position/transform,
  profile и selection hashes не изменились; три соседних вида не затронуты;
  object/image counts остались прежними (10 images), restore подтверждён.
  Фоновая навигация теперь завершается guard-ошибкой до неподдерживаемого
  `view.update`, вызвавшего прежний native crash.
  В установленном 0.2.1 восстановление свёрнутого окна и GUI-снимки прошли:
  `ui_window` 2560×1017, `ui_area` 2100×896 с четырьмя видами Нейри; scene counts
  и filepath не изменились. Новый default workspace размещает в четвёртом регионе
  unlocked perspective; существующие сохранённые раскладки при открытии не сбрасываются.
  Снимок находится в **Дополнительно**; OS restore остаётся только явным legacy
  recovery. Исторические прогоны не проверяли full UI event simulation, streaming,
  legacy `viewport_area`, Mixar GUI и native GUI Ctrl+Z.
  В 0.2.3 добавлен ручной ввод, выбор, блокировка, удаление и перемещение точек
  в общем GUI/API-пути. Повторный synthetic smoke Blender 5.2.2 проверил
  world/local преобразование через translated/rotated/scaled anchor, scene scale
  0.01, неизменность источника и сохранение stale-защиты. В актуальном
  Python 3.11 прогоне проходят 224 unit tests; 104 — исторический результат.
  Предыдущий UI установленного 0.2.3 исторически проверялся в GUI: GPU-кольца
  точек видны на снимке четырёх
  видов Нейри, а `_Session.begin/motion` проверены по всем четырём регионам —
  координатная проекция и временные preview корректны, JSON не меняется, cleanup
  проходит. Черновые точки плеча не подтверждены анатомически. Этот GUI результат
  не подтверждает новый guided UI. Текущий `landmark_ui.py` предлагает именные
  русские кнопки для суставов: роль необязательна, заданная роль уникальна;
  размещение выполняется кликами спереди и сбоку, Enter сохраняет один раз,
  Esc отменяет черновик, маркеры постоянны. Интерактивный UI пока не
  проверен мышью в работающем Blender; прямой выбор щелчком по маркеру и native Ctrl+Z
  не проверены. RS2 остаётся частично готовым. Host-проверка установленного
  ZIP 0.2.3 от 16.10.2026: ZIP `.studio-cache/package-review/rig_studio-0.2.3.zip`,
  SHA256 `C7977100804C772797D1DAD6E4372D0521B2488C925823EA960636C667663874`;
  изолированная установка и четыре smoke (`smoke_blender.py`,
  `smoke_landmarks_blender.py`, `smoke_module_bind_blender.py`,
  `smoke_fit_preview_blender.py`) завершились exit 0 в Blender 5.2.2 и
  Mixar 4.2.3. Fit-preview smoke в обоих хостах показал 15 ролей и 22
  привязанных слота; источник не изменён. Артефакты:
  `.studio-cache/host-test-20261016/` и
  `.studio-cache/mixar-test-20261016/`. Это фоновая проверка: GUI, native
  Ctrl+Z и Mixar GUI не проверены. Ограничения Mixar GUI остаются.
  В 0.2.6 добавлены ограниченные геометрические подсказки по выбранным
  полигонам одного зарегистрированного body mesh: центр площади одного
  замкнутого сечения либо середина двух пересечений проверенного замкнутого
  объёма. Предпросмотр read-only, запись только через явное принятие,
  source fingerprint/revision/token защищают от устаревшего результата.
  Нативный synthetic smoke прошёл в Blender 5.2.2 и Mixar 4.2.3;
  интерактивный GUI пока не проверен. Автоматический выбор анатомической
  области, постоянная привязка точки к изменяющейся сетке, произвольная
  наклонная плоскость в панели, multi-object объём, симметрия и пилот Нейри
  остаются открытыми. RS2 не завершён.
  Артефакты текущего прогона: `.studio-cache/landmark-acceptance/`.
- [~] **RS3 — Модули.** Типизированное дерево, проверка типов/вместимости портов,
  их вместимости и циклов, а также три
  шаблона (человек, двуногий зверь, шесть конечностей) доступны как схема
  профиля через API и панель. Команда `module.bind` и диалог панели позволяют
  связать отмеченные суставы со слотами; предпросмотр `module.auto_bind` заполняет
  известные роли без замены ручных связей. `module.unbind` и диалог «Снять связь»
  освобождают выбранный слот, сохраняя точку; после снятия всех связей ошибочную
  незаблокированную точку можно удалить. Проверены устаревшая сессия, источник,
  пустой слот без записи и сценарий bind → unbind → remove.
  Большинство слотов пилотов ещё пусты.
  `rig.fit.preview` строит только проверяемый план человеческого кандидата:
  показывает недостающие суставы и связи, отдельно отмечает оценки ключиц,
  стоп, кистей и головы; пользовательские точки ключиц и стоп сохраняет.
  В 0.2.4 `rig.fit.candidate` создаёт отдельного unweighted Rigify-кандидата
  на актуальном Human fit preview (metarig, 222-bone rig, widgets, штатный UI,
  owned manifest); исходные meshes/materials/UV/shape keys/weights/Actions сохранены.
  Ответ фиксирует `skin_bound=false`, `weights_verified=false`,
  `anatomy_verified=false`. Команда требует character_id, expected_revision,
  expected_scene_token, expected_plan_fingerprint. Принимается только проверенный
  bundled Rigify backend Blender/Mixar 5.2 с совпадающими backend-хешами;
  target_height_m должен быть null или совпадать с измеренным ростом
  (rel_tol=1e-6, abs_tol=1e-8). Проверены rollback generation/commit, integrity
  reuse после save/reopen и Blender 5.2.2/Mixar 4.2.3 host smoke. Python 3.11:
  165/165. GUI-кнопка подключена через общий adapter, интерактивные события не
  проверялись. Это не подтверждает skin bind, деформацию, экспорт или RS3/RS4
  целиком; pilot acceptance, GUI/Ctrl+Z остаются.
  ZIP `.studio-cache/candidate-package-review/rig_studio-0.2.4.zip`, SHA256
  `BB703315EAC27E93ECCA73F3D2EE49D6C0E70CC9CD1B69417195C6945C8AB9AC`; артефакты
  host-проверки находятся в `.studio-cache/candidate-blender-final/`,
  `.studio-cache/candidate-mixar-final/` и `candidate-roundtrip-*.blend`.
- [~] **RS4 — Веса.** В 0.2.5 добавлен отдельный численный body-only
  candidate. Synthetic smoke на 178-вершинной модели проверил top-K4 и сохранение
  исходных meshes, shape keys, материалов, весов и Actions. Интеграционные проверки
  и host source smoke прошли последовательно в Blender 5.2.2 и Mixar 4.2.3.
  Деформационные позы, garment/face/rigid веса и acceptance не выполнены; RS4
  остаётся незавершённым. В 0.2.5 schema-2 weight manifest привязан к fingerprint
  фактических входов, включая measured/target height и rig dependencies; face mapping
  revision не инвалидирует его. Request guards `expected_revision` и
  `expected_scene_token` остаются строгими. Старые manifests 0.2.4/schema 1
  несовместимы и сохраняются без удаления/перезаписи; автоконвертации нет, нужен
  отдельный безопасный upgrade path.
- [~] **RS5 — Лицо (0.2.5 groundwork).** Инвентаризация перечисляет имеющиеся
  shape keys; применение требует явного mapping. Защита обнаруживает устаревшие
  маски и animation данные. Faceit только обнаруживается: execution, генерация,
  bind, facial rig и expression playback отсутствуют. Интеграционные проверки и
  host source smoke прошли последовательно в Blender 5.2.2 и Mixar 4.2.3;
  интерактивный GUI clickthrough не проверен. Новая face mapping revision не
  инвалидирует schema-2 Rigify/weights candidates по dependency fingerprint, хотя
  request revision/token guards остаются обязательными. RS5 остаётся незавершённым.
- [ ] **RS6 — Экспорт.** FBX Unity и GLB Three.js обязательны; engine presets
  Unreal/Godot/custom, реальные bind/axes/scale/имена, roundtrip и playback.
  `export_plan.py` — только чистая внутренняя диагностика; команды экспорта и
  экспортных артефактов нет.
- [ ] **RS7 — Приёмка.** Полный GUI/API цикл на Нейри, Коле, Дымке, Шустрике;
  отдельная проверка обоих хостов, сохранение/reopen, ошибки и восстановление.

**Проверка ZIP 0.2.6 (16.10.2026).** Архив
`.studio-cache/package-026/rig_studio-0.2.6.zip`, SHA256
`3489F64A62CF5A4A879145716C0562E9044AAE242DFF9EA20F15F93044C048A6`:
26 файлов, CRC без ошибок, распакованная копия побайтно совпала с ZIP.
Полные 266 unit tests прошли. Изолированный native smoke с распакованной
копией ZIP проверил центр сечения, середину толщины, отсутствие записи до
принятия, отказ устаревшего acceptance и неизменность источника отдельно
в Blender 5.2.2 и Mixar 4.2.3. Независимое ревью устранило stale
geometry acceptance и pinned shape key case; повторное ревью не нашло
открытых P1/P2/P3. Интерактивный GUI и пилот Нейри не проверены.

**Проверка ZIP 0.2.5 (16.10.2026).** Архив
`.studio-cache/package-025/rig_studio-0.2.5.zip`, SHA256
`1B8634219F3879DBC943E71CD428BE1D7F4BBFCE137D20CD7BEC8352F8298FA9`:
24 файла, CRC без ошибок. Штатная установка из этого архива, RS1 smoke,
Rigify candidate (222 кости), body weights и face mapping прошли последовательно
с exit 0 в Blender 5.2.2 и Mixar 4.2.3. Установленные файлы обеих сред
побайтно совпали с ZIP; candidate/weights проверены после сохранения и открытия
тестовой сцены. Артефакты и логи: `.studio-cache/package-025/`.
Это проверка синтетических сценариев, не завершение деформации, facial rig,
экспорта или RS7. Нейри относится к kiosk scene: её существующий риг на копии
проверен отдельно, но источник уже привязан к armature и не подходит для
текущего RS4 body-only bind без отдельного copy-based rebind пути.

GitHub Actions не включать. Проверенные артефакты публикуются только с честно
описанной готовностью. Полный аддон пока не готов.
