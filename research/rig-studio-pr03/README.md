# Rig Studio 0.2.12 — станции и интервалы для агента (в разработке)

Самостоятельный репозиторий: [WeLizard/Rig-Studio](https://github.com/WeLizard/Rig-Studio).
[Полная спецификация](docs/SPECIFICATION.md) · [Этапы разработки](TASKS.md) ·
[Происхождение и лицензия](docs/PROVENANCE.md).

Локальный Blender extension. Профиль хранит явный состав модели, измеренный рост,
отдельный целевой рост и отпечатки исходника и рабочей копии. Регистрация создаёт
отдельную видимую рабочую копию, оставляет исходную сетку скрытой и нетронутой;
целевой рост сразу масштабирует эту копию. Кнопка открывает собственное рабочее
пространство с четырьмя видами одной сцены и ручные точки суставов с общей
GUI/API-реализацией. `rig.fit.candidate` создаёт отдельного unweighted Rigify-кандидата
по актуальному Human fit preview. RS4 добавляет численный body-only кандидат весов,
но деформация, одежда, лицо и жёсткие части не реализованы. RS5 пока ограничен
инвентаризацией лица и явным сопоставлением существующих shape keys; facial rig,
Faceit execution, проигрывание выражений и экспорт не реализованы. `module.bind`/`module.unbind`
связывают управляемые точки суставов со слотами модулей; это привязка данных
профиля, а не skin bind меша. Диагностика
Rigify по-прежнему создаёт только штатный тестовый риг.

## Установка

```powershell
python scripts/build_extension.py
```

ZIP после сборки: `.studio-cache/rig_studio-0.2.12.zip`. В Blender:
Preferences → Get Extensions → Install from Disk. ZIP содержит manifest и собственный
пакет; репозиторий, сеть и внешние Python-библиотеки не нужны. Требуется Blender 4.2+;
целевые host gates проекта — Blender 5.2.2 и Mixar 4.2.3, каждый отдельно.

View3D → Sidebar → **Rig Studio**: выдели тело и, при необходимости, дополнительные
сетки перед нажатием **Создать профиль**. В диалоге выбери имя и целевой рост в
сантиметрах; активная выделенная сетка становится телом, остальные — `other`.
Создание профиля и регистрация модели выполняются вместе. Для существующего профиля
выбери его и используй **Зарегистрировать выделенную модель** либо **Целевой рост**.
В API `model.setup` создаёт профиль и регистрирует модель за один вызов;
`model.register` и `model.set_height` управляют существующей регистрацией.
API хранит целевой рост в метрах; UI принимает сантиметры. Рост измеряется по
signed up axis профиля в локальных координатах первой body-сетки и переводится в
метры через `scene.unit_settings.scale_length`. Регистрация создаёт отдельные
копии поддерживаемых статических мешей, скрывает исходники и выбирает рабочую
копию видимой и активной. Transform, вершины, веса, материалы и shape keys
исходника не изменяются. Целевой рост равномерно масштабирует геометрию рабочей
копии относительно нижней плоскости тела; повторная установка берёт исходник и
не накапливает масштаб. Rigify/weights candidates используют уже подготовленную
рабочую геометрию без повторного коэффициента. Если модель или единицы сцены
изменились, нажми **Обновить измерение**. Рабочая копия сейчас поддерживает только
статические mesh-объекты без parent, modifiers, constraints, drivers и animation;
такие зависимости приводят к отказу регистрации до изменения видимости исходника.
Ручное редактирование рабочей геометрии делает её stale и блокирует автоматическую
перестройку; для восстановления нужна отдельная сохранённая копия модели.
Для старого профиля модели `model.set_height` выполняет миграцию рабочей копии
сразу на запрошенный рост, если у профиля ещё нет landmarks и regions; при наличии
таких направляющих команда отказывает с `legacy_guides`, не меняя профиль.
Расширенный P0 smoke на копии Marina прошёл в Blender 5.2.2 и Mixar 4.2.3:
проверены рост, повторное применение, save/reopen и защита изменённой рабочей
копии. Трансформированный исходник дополнительно проверен в Blender 5.2.2.
Изолированная установка ZIP и базовый smoke прошли в Mixar 4.2.3.
Для 0.2.10 установочный smoke ZIP также прошёл в Blender 5.2.2 и Mixar 4.2.3;
целевые проверки legacy-роста и stale-защиты прошли на копии Marina в Blender.
GUI мышью, деформация и экспорт пока не проверены.

В 0.2.11 устранён ложный `stale_working` при изменении выделения граней:
манифесты версии 2 исключают выделение из fingerprint, а старые манифесты версии 1
сначала проверяются безопасно; явное обновление сохраняет их в версии 2. Legacy
`model.refresh` блокируется при существующих guides, обновление `unit_scale` без
guides работает. Ошибка commit/readback возвращается структурированно после отката, канонический
источник скрывается при рендере. Если очистка прежних рабочих копий прервётся после
записи профиля, актуальная модель сохраняется, а UI показывает предупреждение.
Обновлены штатные geometry/model smoke. Прошли 309 unit tests и Blender synthetic native probe для selection, units, legacy guard,
render и rollback. Legacy v1 selection-only refresh обновляет профиль до v2;
изменение selection вместе с вершиной по-прежнему даёт stale. Geometry/model
smoke прошли в Blender 5.2.2 и Mixar 4.2.3. GUI мышью, деформация и экспорт
не проверялись.

Рабочее пространство создаётся явно один раз, повторное открытие использует тот
же tagged Workspace. После создания вкладки код вызывает штатную команду
Blender для перемещения в конец списка; видимый порядок ещё требует ручной
проверки. Повторное открытие не вызывает повторного перемещения.
Новый default Quad View содержит front, side и top плюс
четвёртый unlocked perspective вид; области разделяют сцену и настройки отображения.
Существующие раскладки повторным открытием молча не перестраиваются. Кнопка требует интерактивный View3D;
в background Blender возвращает `context`. Она не клонирует модель или сцену.
Blender применяет переход вкладки после возврата оператора. Ответ API
`activation_pending: true` означает запрошенный переход; следующий вызов после
обработки событий подтверждает активную вкладку. Это не ошибка создания.
### Ручные точки суставов (часть RS2)

После регистрации модели панель **Шаг 2 · Суставы** и API работают с одним
профилем и одинаковыми проверками. **Добавить у 3D-курсора** открывает диалог с
именем и мировыми координатами XYZ, скопированными из позиции курсора при открытии.
Координаты можно отредактировать. Выбери точку, чтобы задать **Мировые XYZ**,
закрепить/освободить или удалить её. Закреплённую точку сначала нужно освободить.

Guided UI предлагает именные кнопки суставов на русском языке. Роль при добавлении
необязательна; заданная роль уникальна. Нажми нужный сустав, затем щёлкни сначала
во фронтальном виде и уточни глубину боковым щелчком; удерживай левую кнопку для
перетаскивания черновой точки. Средняя кнопка и навигация трекпадом проходят для
панорамирования/орбиты во время сеанса. Enter сохраняет изменение один раз, Esc
отменяет черновик. Маркеры сохраняются между сеансами. Для уточнения существующей
точки сначала выбери её в списке/по роли и открой режим перемещения; прямой выбор
щелчком по маркеру и native Ctrl+Z не проверены. Интерактивные ввод, навигация и
перетаскивание пока ожидают проверки мышью в работающем Blender.
Показ маркеров и открытие чернового размещения используют быстрый предварительный
просмотр идентичности объектов и помечены как непроверенные. Полный отпечаток
геометрии вычисляется при сохранении: если рабочая сетка менялась, Enter отклоняет
запись как stale и сохраняет профиль без изменений.

В 0.2.6 рядом с каждым именным суставом есть кнопка с сеткой. Для геометрической
подсказки выдели грани **зарегистрированного тела** в Edit Mode, вернись в
Object Mode, поставь 3D-курсор на уровень сустава, выбери метод и мировую ось
в панели, затем нажми кнопку с сеткой. **Сечение** строит контур пересечения
выбранных граней плоскостью через курсор и предлагает центр площади одного
замкнутого простого контура. **Толщина** проводит луч через курсор вдоль
выбранной оси и предлагает середину двух пересечений одного замкнутого
ориентированного объёма. Розовая метка и диалог показывают черновик;
подтверждение записывает обычный landmark, отмена ничего не сохраняет.
Анатомическая правильность остаётся ручной проверкой. Разомкнутое или
неоднозначное сечение, дополнительные пересечения, включённые модификаторы
и активные shape keys дают явный отказ, без подмены центром объекта.
Подсказка использует базовую сетку и отпечаток источника; она пока не
создаёт постоянной привязки к полигонам при последующем изменении модели.
Нативный synthetic smoke команды прошёл отдельно в Blender 5.2.2 и Mixar
4.2.3; интерактивный диалог в GUI пока не проверен.

Направляющая кольца и геометрические подсказки работают по видимой рабочей копии
зарегистрированного тела. Выдели кольцевую полосу её граней, вернись в Object Mode
и нажми **Проверить выделенную полосу как луп**.
Диалог показывает ось между двумя границами полосы. Сохранение создаёт
отдельную направляющую в профиле; сустав и веса оно не меняет.
Неоднозначная топология отклоняется, анатомическая точность остаётся
непроверенной. Нативный synthetic smoke команды прошёл в Blender 5.2.2 и
Mixar 4.2.3; интерактивный диалог ещё не проверен в GUI.

В 0.2.12 агент может прочитать принятые кольца через `region.inspect`, назначить
им имена и роли командой `region.assign_station`, а затем задать направленный
интервал через `region.preview_interval` → `region.accept_interval`. Предпросмотр
возвращает расстояние и готовую команду принятия. Порядок станций указывает агент
или человек явно: ось кольца не задаёт анатомическое направление. Команды используют
ревизию, токен сцены, отпечаток источника и повторную проверку записей; изменение
модели либо повторное применение старой команды отклоняется. Это только разметка
профиля: интервалы не выбирают вершины и не меняют веса. Чтобы не перегружать
основную панель, отдельные кнопки станций и интервалов пока не добавлены.
Проверены 319 unit tests и agent API smoke с двумя станциями, интервалом,
изменением роста и save/reopen в Blender 5.2.2 и Mixar 4.2.3; GUI для новой
разметки отсутствует, деформация и экспорт не проверялись.

API хранит позицию в локальных координатах явного anchor-объекта; команда API
`position` всегда задана в мировых координатах Blender и переводится в локальные
при записи. Transform anchor входит в отпечаток источника: после его изменения
источник становится stale, маркеры скрываются, а просмотр и редактирование точек
отказывают до явного восстановления совместимого состояния. Первый body из
зарегистрированной модели становится anchor,
его UUID, fingerprint и frame фиксируются в `settings.landmark_space` с маркером
`rig_studio.landmark_space.v1`. Несовпадение источника или frame делает точки
несовместимыми. Каждая мутация требует `expected_revision` и `expected_scene_token`;
последний читается из `profile.read`, устаревшие значения отклоняются.

В актуальном локальном прогоне проходят 297 unit tests. Ранее выполнявшиеся
прогоны из 275, 224 и 104 тестов — исторические. Synthetic native smoke в Blender 5.2.2
проверил world/local через translated, rotated и scaled (2/3/4) anchor, единицы
сцены 0.01, неизменность исходника и отказ при stale-состоянии.

В 0.2.9 рост применяется сразу к отдельной рабочей копии; кандидаты используют её
без повторного масштаба. Расширенный smoke на копии Marina с save/reopen прошёл
в Blender 5.2.2 и Mixar 4.2.3; трансформированный исходник проверен в Blender.
Исходный файл не изменялся. GUI мышью, деформация и экспорт этим не подтверждены. В 0.2.8
рост применялся при сборке Rigify/weights candidates; ZIP той версии прошёл
отдельные smoke при целевом росте 110%. Положение новой вкладки Rig Studio задаётся
штатным оператором Blender; повторное открытие в чистом GUI проверено, но
видимый порядок вкладок ещё требует ручной проверки. Кандидаты прежней схемы
не переиспользуются автоматически; для нового роста создаётся новый кандидат.

Историческая проверка установленного 0.2.3 открывала аддон в пользовательском Blender. Снимок
[GPU-маркеров в четырёх видах Нейри](.studio-cache/landmark-acceptance/live-markers.png)
проверен визуально. Черновые точки плеча служат проверке отображения и не являются
анатомически подтверждённой разметкой. Нативные `_Session.begin/motion` проверены
на четырёх регионах: проекция курсора согласуется с preview, preview не записывает
JSON, завершение сеанса очищает ресурсы. Это проверка методов сеанса и отрисовки,
а не полный ввод мышью через Blender. Этот результат не подтверждает текущий guided UI.
Прямой выбор щелчком по маркеру и native Ctrl+Z не проверены. Копия тестовой сцены сохранена как
`.studio-cache/landmark-acceptance/neiri-landmarks.blend`; авторский исходник сцены
не изменён. Эта историческая GUI-проверка не охватывала Mixar.

### Кандидат Rigify 0.2.4 (16.10.2026)

Проверен исторический ZIP `.studio-cache/candidate-package-review/rig_studio-0.2.4.zip`;
его SHA256 сохранён в TASKS.md и спецификации.
Установленный ZIP, RS1 smoke и candidate smoke завершились с exit 0 отдельно
в Blender 5.2.2 и Mixar 4.2.3. Кандидат создаёт отдельные метариг, 222-bone rig,
widgets, штатный Rigify UI и owned manifest на основе актуального Human fit preview.
Исходные meshes, materials, UV, shape keys, weights и Actions не меняются.
В ответе указаны `unweighted`, `skin_bound=false`, `weights_verified=false`
и `anatomy_verified=false`. Проверены rotated/nonuniform anchor, scale единиц сцены
0.01, rollback generation/commit, сохранение, reopen и reuse. Повторное использование
сначала проверяет целостность кандидата.

Команда требует `character_id`, `expected_revision`, `expected_scene_token` и
`expected_plan_fingerprint`. Поддерживается проверенный bundled Rigify backend
Blender/Mixar 5.2 только при совпадении ожидаемых хешей backend-файлов. Ненулевой
`target_height_m` в версии 0.2.4 допускался только при совпадении с измеренным
ростом; неподдерживаемый backend и несовпадающий рост отклонялись до записи.
GUI-кнопка вызывала тот же adapter, но интерактивные события не проверялись.
Python 3.11: 165/165 unit tests. Артефакты находятся в
`.studio-cache/candidate-blender-final/`, `.studio-cache/candidate-mixar-final/`
и `.studio-cache/candidate-roundtrip-*.blend`.

Это не подтверждает skin bind, деформацию, экспорт или завершение RS3/RS4;
GUI/Ctrl+Z и pilot acceptance остаются непроверенными.

В 0.2.5 Rigify и weights candidates используют manifest schema 2 с dependency
fingerprint фактических входов, включая измеренный и целевой рост. `expected_revision`
и `expected_scene_token` всё ещё строго проверяются для каждого запроса, но изменение
профиля только ради face mapping не инвалидирует уже созданный schema-2 Rigify/weights
candidate. Повторный запрос строит новый план и сравнивает его dependency fingerprint.
Сохранённые кандидаты 0.2.4 / schema 1 несовместимы с этой проверкой: они остаются
в сцене без удаления или перезаписи, автоматически не мигрируют. Для их безопасного
перехода нужен отдельный upgrade path.

### RS4/RS5 groundwork 0.2.5 (16.10.2026)

RS4 построил отдельного численного кандидата весов только для тела. Synthetic smoke
на модели из 178 вершин проверил top-K4, неизменность исходных meshes, shape keys,
материалов, весов и Actions; это не проверка позовой деформации и не готовность RS4.
Интеграционные проверки и source smoke прошли последовательно в Blender 5.2.2 и
Mixar 4.2.3. Одежда, face weights, rigid parts, позы и GUI clickthrough остаются
непроверенными.

RS5 перечисляет существующие shape keys и применяет только явное сопоставление.
Устаревшие маски и связанные animation данные блокируют небезопасную операцию;
Faceit только обнаруживается, его генерация/bind не вызываются. Проверки интеграции
и host source smoke прошли последовательно в Blender 5.2.2 и Mixar 4.2.3. Это не
создаёт facial rig и не подтверждает воспроизведение выражений. GUI clickthrough
не проверен.

RS6 остаётся открытым: `export_plan.py` — чистая внутренняя диагностика плана,
команды экспорта и экспортных файлов нет. RS7 остаётся открытым. Этот раздел
описывает возможности 0.2.5; проверка конкретной сборки ZIP и её SHA256
фиксируются в `TASKS.md`.

### Host-проверка установленного 0.2.3 (16.10.2026)

Проверен ZIP `.studio-cache/package-review/rig_studio-0.2.3.zip` с SHA256
`C7977100804C772797D1DAD6E4372D0521B2488C925823EA960636C667663874`.
Изолированная установка и `scripts/smoke_blender.py` завершились с exit 0
в Blender 5.2.2 и Mixar 4.2.3. Адресные
`scripts/smoke_landmarks_blender.py`, `scripts/smoke_module_bind_blender.py`
и `scripts/smoke_fit_preview_blender.py` также завершились с exit 0 в обоих
хостах. Fit-preview smoke в обоих хостах показал 15 ролей и 22 привязанных
слота; исходная модель не изменена. Артефакты Blender: `.studio-cache/host-test-20261016/`, Mixar:
`.studio-cache/mixar-test-20261016/`.

Это подтверждает фоновые проверки установки и API для данного ZIP в обоих
хостах. Guided UI, прямой выбор щелчком по маркеру, native Ctrl+Z и Mixar GUI
этими прогонами не проверялись; ограничения Mixar GUI остаются.

Панель **Дополнительно** (закрыта по умолчанию) содержит схему, ревизию, ID,
импорт/экспорт JSON, смену цели, переименование, откат и диагностику Rigify.
Диагностика не меняет профиль или модель. **Совместимость** (также закрыта)
показывает для каждого компонента одну итоговую строку: «Не установлен», «Выключен»,
«Готов к работе», «Пока не поддерживается» или «Требуется проверка». Для Faceit
поясняется, что адаптер в разработке.
`Откатить профиль` восстанавливает только профиль;
сценовые объекты диагностики не удаляет. Если последней операцией профиля было
создание/первый импорт, откат удаляет только этот новый профиль.

`Диагностика Rigify (без привязки)` штатно включает установленный Rigify, создаёт
Basic Human metarig и generated rig стандартного размера в отдельной
owned collection. Источники не привязываются и не меняются. Повтор возвращает тот же
диагностический риг. Незнакомый/неполный owned результат не заменяется автоматически.
Чужие одноимённые объекты не удаляются. Сбой удаляет только свежие datablocks этой
операции и возвращает selection/cursor. Это проверка API Rigify, а не подгонка под модель.
Включение создаёт запись Rigify в настройках аддонов, необходимую самому Rigify.
Rig Studio не вызывает сохранение preferences; включённое автосохранение Blender
может сохранить эту настройку. При ошибке исходное состояние включения восстанавливается.

Faceit: найден/включён проверяются отдельно; **доступен = нет** в RS1, поскольку
его адаптер ещё не реализован. Capability probe сам ничего не генерирует и не включает.

Цель профиля выбирается и явно сохраняется: Unity / Unreal Engine / Godot /
Three.js / своя. Для стабильного ID роли можно записать своё имя кости через API/JSON.
Эти настройки сохраняются в профиле и JSON. RS1 не перестраивает под них кости,
иерархию, axes/rest pose и не экспортирует: реальные presets/exporters относятся
к следующим пакетам. Идентификаторы ролей/модулей не переименовываются вместе с костями.

## API v1

Python imports ядра не требуют `bpy`: `from rig_studio import core`. В установленном
extension точный модуль зависит от repository, обычно
`from bl_ext.user_default.rig_studio import execute`.

`execute(command: dict, context=None) -> dict` исполняется только в главном потоке.
Ответ: `{"ok": true, "api_version": 1, "result": {...}}` либо
`{"ok": false, "api_version": 1, "error": {"code": "stale_revision", "message": "...", "path": "expected_revision"}}`.
Нет opaque exec/eval, автоматического исполнения profile/script и фоновых timers.

```python
created = execute({"command": "profile.create", "name": "Нейри"})
character_id = created["result"]["character_id"]
execute({"command": "profile.read", "character_id": character_id})
execute({"command": "profile.update", "character_id": character_id,
         "expected_revision": 0, "patch": {"name": "Нейри — вариант"}})
execute({"command": "profile.restore", "character_id": character_id,
         "expected_revision": 1})
execute({"command": "profile.export", "character_id": character_id})
execute({"command": "profile.validate", "character_id": character_id})
execute({"command": "capabilities"})
execute({"command": "rig.build_probe", "character_id": character_id,
         "expected_revision": 2})
```

Commands:

| Command | Fields / result |
|---|---|
| `capabilities` | Commands, limits, host version; Rigify/Faceit detected/enabled/usable |
| `profile.create` | `name`, optional `frame`, `export_target` (default unity); generated stable UUID, revision 0 |
| `profile.read` | Optional `character_id`; absent lists characters and bounded journal |
| `profile.update` | `character_id`, `expected_revision`, `patch`; editable top fields replaced atomically |
| `profile.import` | `profile_json` string; existing UUID requires current `expected_revision`; optional `character_id` must match imported UUID |
| `profile.export` | `character_id`; returns `profile_json`, no implicit file write |
| `profile.validate` | Exactly one of `character_id` or `profile_json`; no writes |
| `profile.restore` | `character_id`, `expected_revision`; consumes one previous snapshot |
| `rig.build_probe` | `character_id`, `expected_revision`, optional installed `rigify_module`; diagnostic only |
| `model.inspect` | Read-only selected meshes and hashes; optional `character_id` verifies registered source or returns `stale_source` |
| `model.register` | `character_id`, `expected_revision`, `expected_scene_token`, `roles: [{name, role: body/other}]`, optional `target_height_m`; assigns UUID tags only on success |
| `model.refresh` | `character_id`, `expected_revision`, `expected_scene_token`; rehashes the same UUID identities and preserves target height |
| `landmark.inspect` | `character_id`; returns `compatible`, reason and managed joint points with stored local and derived world position |
| `landmark.add` | `character_id`, `expected_revision`, `expected_scene_token`, `name`, `position` (world-space Blender XYZ) |
| `landmark.move` | `character_id`, `expected_revision`, `expected_scene_token`, `landmark_id`, `position` (world-space Blender XYZ); locked points reject movement |
| `landmark.lock` | `character_id`, `expected_revision`, `expected_scene_token`, `landmark_id`, `locked` |
| `landmark.remove` | `character_id`, `expected_revision`, `expected_scene_token`, `landmark_id`; locked points reject removal |
| `landmark.suggest_geometry` | `character_id`, `expected_revision`, `expected_scene_token`, `expected_source_fingerprint`, `role`, `selection: {object_uuid, polygon_indices}`, `method: section_centroid/ray_midpoint`, `query` (plane origin/normal or segment endpoints in world XYZ); read-only result includes `status`, diagnostics, and an explicit `accept_command` only for a valid suggestion |
| `landmark.accept_geometry` | `accept_command` from the suggestion, optionally with a display `name`; rechecks the same source, visible base geometry and measured point before writing one guarded landmark |
| `region.preview_ring` | `character_id`, `expected_revision`, `expected_scene_token`, `expected_source_fingerprint`, `selection: {object_uuid, polygon_indices}`; previews one selected annular body face patch as a geometric guide, without saving or verifying anatomy |
| `region.accept_ring` | `accept_command` from a supported ring preview; recomputes current source evidence and saves a versioned `ring_guide` region through the guarded profile path |
| `module.inspect` | `character_id`; validates and reports typed modules, ports, landmark slots and graph issues |
| `module.template.preview` | `character_id`, `expected_revision`, `expected_scene_token`, `template_id`; previews a supported template without writing |
| `module.template.apply` | Same inputs; atomically replaces the module graph with the selected template after validation |
| `module.bind` | `character_id`, `expected_revision`, `expected_scene_token`, `module_id`, `slot`, `landmark_id`; binds a managed joint point to a module slot after role/side/source checks |
| `module.unbind` | Same identity and concurrency fields plus `slot`; clears that slot link and preserves the point |
| `module.auto_bind.preview` | `character_id`, `expected_revision`, `expected_scene_token`; reports unambiguous role-based slot matches and skips without writing |
| `module.auto_bind.apply` | `character_id`, `expected_revision`, `expected_scene_token`; applies eligible role-based links without replacing manual links |
| `rig.fit.preview` | `character_id`, `expected_revision`, `expected_scene_token`; returns a revision/source-bound Human candidate fit plan |
| `rig.fit.candidate` | `character_id`, `expected_revision`, `expected_scene_token`, `expected_plan_fingerprint`; creates or integrity-checks/reuses a separate unweighted Rigify candidate; source meshes and weights are not bound or modified |
| `weights.preview` | `character_id`, `expected_revision`, `expected_scene_token`, `domains: [{source_uuid, domain: "body", scope: "OBJECT"}]` (every registered body mesh exactly once), `top_k` (1–8); returns a plan fingerprint for a numeric-only body candidate; requires an existing Rigify candidate |
| `weights.candidate` | Same inputs as `weights.preview` plus its returned `expected_plan_fingerprint`; builds/reuses an isolated body-only candidate with numeric weight checks. The source is preserved; `deformation_verified` and `anatomy_verified` remain `false` |
| `weights.inspect` | Same planning fields/guards as `weights.preview`; checks whether the candidate for that plan exists and passes ownership/integrity checks |
| `weights.pose_check` | Same planning fields/guards as `weights.preview`; numeric prerequisites only, returns `poses_run: []`; no pose deformation is tested |
| `face.inspect` | `character_id`; reads registered sources and existing shape-key inventory/mapping status. Faceit is discovery-only; `facial_rig_generated`, `deformation_verified` and `export_verified` are `false` |
| `face.mapping.preview` | `character_id`, `expected_revision`, `expected_scene_token`, `mapping: {schema_version: 1, vocabulary: "arkit52_v1", channels: {channel: [{source_uuid, shape_key_name}]}}`; validates explicit targets against the inventory and returns a `plan_fingerprint` |
| `face.mapping.apply` | Same fields as `face.mapping.preview` plus its returned `expected_plan_fingerprint`; saves the explicit mapping in the profile after stale-source checks. It does not generate a facial rig or play expressions |
| `workspace.open` | Explicit, idempotent owned four-view Workspace in the same scene |
| `window.inspect` | Read-only runtime Blender window IDs and, on Windows, top-level GHOST HWNDs owned by this process; reports PID, visibility, minimized and foreground state |
| `window.restore` | Legacy recovery only; Windows-only explicit restore/focus of a verified HWND from `window.inspect`. It is not part of the live viewport observe-act loop |
| `view.inspect` | Live current window/workspace/scene/screen/area inventory. Each View3D area includes exact `regions[]` with ephemeral `region_id`, rectangle, availability, rotation/sync locks and view state |
| `view.navigate` | `window_id`, `area_id`, `region_id`, `action`; semantic actions: `orbit` (`yaw_degrees`, `pitch_degrees`, each −180…180), `pan` (`offset: [x,y]`, view-local units), `zoom` (`factor`, 0.01…100), `axis` (`FRONT/BACK/LEFT/RIGHT/TOP/BOTTOM`), `frame` (`character_id`), `display` (`overlays` and/or `shading: SOLID/MATERIAL/WIREFRAME`), `state` (`rotation_wxyz`, `location`, `distance`, `perspective: PERSP/ORTHO`). Returns before/after state |
| `view.observe` | Exact region IDs and absolute `.png` `path`; optional `max_size` (64–2048, default 1024) and `overwrite` (default `false`). Synchronously draws a fresh GPUOffScreen PNG and returns dimensions, SHA-256, target, view and display state |
| `view.capture` | Legacy UI screenshot API: `ui_area`/`ui_window` capture and single-region `viewport_area`; retained for explicit compatibility. `viewport_area` rejects Quad View |

`view.inspect`, `view.navigate` and `view.observe` execute on Blender's main thread.
`view.inspect` is read-only and can inventory exact regions. Runtime window/area/region
IDs are ephemeral; inspect again after layout changes and treat stale IDs as errors.
The caller should select a drawable, available, unlocked `WINDOW` region from
`regions[]`. Navigation and observation target that region directly without changing
OS focus or synthesizing mouse/keyboard input. Orbit, standard axis and state restore
are rejected for rotation-locked regions; synchronized Quad View, camera view,
camera lock and object lock are rejected for view-navigation actions. `display` changes overlays
or shading for the shared View3D area, so its display settings are shared among that
area's Quad View subregions. Observation is a synchronous single PNG operation, not
a stream. Existing output is preserved unless `overwrite: true`; the parent
directory must exist.

Agent workflow (GUI-connected Python/MCP caller; all `execute` calls run on Blender's
main thread):

```python
import os, tempfile, uuid

inventory = execute({"command": "view.inspect"})["result"]
window, area, region = next(
    (window, area, region)
    for window in inventory["windows"]
    for area in window["areas"] if area["type"] == "VIEW_3D"
    for region in area["regions"]
    if region["available"] and not region["lock_rotation"]
    and not region["show_sync_view"]
    and not area["lock_camera"] and area["lock_object"] is None)
ids = {"window_id": window["window_id"], "area_id": area["area_id"],
       "region_id": region["region_id"]}
execute({"command": "view.navigate", **ids, "action": "axis", "axis": "FRONT"})
path = os.path.join(tempfile.gettempdir(), "rig-studio-observe-" + uuid.uuid4().hex + ".png")
observed = execute({"command": "view.observe", **ids, "path": path,
                    "max_size": 1024})["result"]
# Show observed["path"] with the agent's image viewer and inspect the returned PNG.
```

The four-view UI screenshot button is under **Дополнительно**. The OS window restore
button was removed from the main UI; `window.restore` remains only as an explicit
legacy recovery API. Neither is part of the live view loop. Temporary capture paths
allow the installed extension to work without a repository checkout.

Version 0.2.1's accepted window checks remain historical. Final 0.2.2 live-view
acceptance passed in Blender 5.2.2; detailed results are in
`.studio-cache/live-view-acceptance.json`. In the interactive GUI, the run performed
axis/front, frame, display overlays off, orbit 35°/−8°, frame, zoom 1.1, pan by
(0, 0.02), restore the prior view state, then restore display settings. Before/after
GUI images `neiri-live-front.png` and `neiri-live-orbit.png` were opened and inspected.
Each 1024×437 GPUOffScreen draw took 0.154 s and 0.140 s, respectively; these are
individual render timings, not end-to-end MCP latency or a promised frame rate. Six
additional 256×109 captures succeeded. Across the run, the object count and image
count (10) stayed unchanged; hashes for mesh positions/transforms, profiles and
selection matched, the other three views were untouched, and view/display restore
was verified.

`view.navigate` now rejects background mode before calling unsupported `view.update`;
the earlier native crash identified why this guard is required. Both background smoke
runs now exit 0, and the historical unit suite passed 48/48. This live GUI result does
not verify full UI event simulation, a streaming capture path, Mixar GUI or native
GUI Ctrl+Z. Legacy `viewport_area` remains unverified. The default newly-created
workspace now gives its fourth region an unlocked perspective view; existing saved
layouts are left intact when reopened.

The final installed 0.2.1 also passed 32 unit tests and the native install smoke
on Blender 5.2.2. The smoke report is
`.studio-cache/acceptance-021/rs1_smoke.json`; it confirms registration,
transactions, Rigify diagnostic rollback and save/reopen. It explicitly records
that native GUI undo was not run in background mode. These checks do not establish
that RS1/RS2 or the complete autorigger is finished.

`profile.read` returns `scene_token`. Pass it as `expected_scene_token` to model writes
and GUI profile edits. A changed/undone scene invalidates the token; reread first.
The adapter rejects duplicate source UUIDs rather than choosing one by name.
Renaming a source keeps its identity; manual topology, vertex, transform or unit
changes alter its fingerprint. Rigify diagnostic widgets/probe meshes cannot be
registered as a model. A profile's `settings.model` is a strict v1 record with
roles, object UUIDs, topology/position/matrix SHA-256 values, source fingerprint,
measured meters and nullable target meters. Profile JSON alone does not certify
that the current scene still has the same source: call `model.inspect` with the
character ID to check.

Existing import increments **current local** revision; an identity never seen in this
scene starts at 0. Reimport of a deleted identity starts above its durable revision
high-water mark; the imported JSON revision cannot reset it. Import cannot change
another character ID. Restore increments current revision
and consumes the snapshot, so a stale writer cannot accidentally overwrite restored data.
The diagnostic logs its command without changing profile revision or replacing its snapshot.

GUI mutation operators have `REGISTER, UNDO`. For an agent using native **GUI Ctrl+Z**,
call `bpy.ops.rig_studio.command(command_json=json.dumps(command))`; it invokes the same
`execute`. Direct `execute` returns a structured response but does not push a native
GUI undo step. `profile.restore` works through either entry point, including background.
Actual Ctrl+Z cannot be tested in background Blender; a GUI acceptance pass is required.

## Schema v1

Scene property `scene.rig_studio_profiles` is one JSON StringProperty, saved in `.blend`:

```json
{"schema_version":1,"characters":{},"revision_high_water":{},"previous":{},"journal":[]}
```

`characters` maps canonical UUID to profile. `previous` has at most one full previous
profile per character (or `null` for creation). History never nests. `journal` stores
last 100 successful mutation summaries with command, character_id, from/to revision;
no user payload/scripts. Inspect/validation/error paths never change the scene string.

`revision_high_water` maps every known character UUID to its latest consumed revision,
including deleted profiles. An active profile's revision must equal this mark. Deleting
a newly created/imported profile consumes the next revision and preserves a tombstone;
reimport consumes another revision. Old writers are rejected after delete/reimport,
JSON store reload and `.blend` save/reopen independently of the last-100 journal.
At most 1024 identities are retained; tombstones are never evicted. At that limit new
identity creation/import is rejected without writes, while existing identities remain
editable/reimportable. This prevents unbounded growth without permitting revision reuse.

Profile example (`id` is generated, not this fixed sample):

```json
{
  "schema_version": 1,
  "id": "581ca73a-4bdc-497a-b290-c48b78a6f62a",
  "name": "Нейри",
  "revision": 0,
  "export_target": "unity",
  "frame": {"units":"meters","up_axis":"Z","forward_axis":"-Y","symmetry_axis":"X"},
  "modules": {"arm.L":{"id":"arm.L","type":"arm","version":1,"landmark_ids":["elbow.L"]}},
  "landmarks": {"elbow.L":{"id":"elbow.L","type":"joint","version":1,"position":[0.2,0,1.2],"locked":false}},
  "regions": {},
  "settings": {}
}
```

All ten top fields are required; unknown top fields fail validation. Editable fields:
name, frame, export_target, modules, landmarks, regions, settings. Map records require `id` equal
to key, nonempty `type`, positive integer `version`; IDs are unique across maps.
Record keys/IDs are stable strings ≤128 characters; character IDs are canonical UUIDs.
Additional per-record JSON fields and settings are extension data, never executable.
Legacy landmarks require finite XYZ `position`. Joint points managed by the new
commands are opt-in records with `type: "joint_point"`, `space:
"rig_studio.landmark_space.v1"` and version 1; their stored position is local to the
frozen anchor. `settings.landmark_space` records that contract. Older and
unrecognized landmark records remain preserved as legacy extension data and are not
silently converted or reinterpreted. Optional frame follows the same frame schema.
Known reference fields: `parent_id`, `depends_on` refer within the same domain;
`module_ids`, `landmark_ids`, `region_ids` refer to those typed maps;
`mirror_id` must be a reciprocal pair in the same map. Parent/dependency cycles fail.
Regions store definitions. `ring_guide` version 1 records preserve one selected
annular body face patch, source fingerprint and derived geometric axis after
explicit acceptance. This is a guide, not an anatomically verified joint,
evaluated body mask or weight constraint. Other regions remain definitions only.
The ring check validates patch topology but does not yet detect every geometric
self-intersection; guides still require visual review.
RS3 validates module-specific typed ports, port capacity, graph cycles and module configuration.

`export_target`: unity/unreal/godot/threejs/custom. `settings.bone_names` is an optional
role_id → nonempty custom bone name map (≤128 characters); IDs remain stable regardless
of target engine or custom name. Both are settings only in RS1, with no runtime mapping.

Frame units: meters/centimeters/millimeters. Signed up/forward axes: X/-X/Y/-Y/Z/-Z,
must be perpendicular. Symmetry axis: X/Y/Z or null. Revision: nonnegative safe integer.
Limits: profile/command/import JSON 1 MiB, scene store 8 MiB, 64 active characters,
1024 known character identities including tombstones,
2048 records per map, depth 32, 50000 JSON nodes, command journal 100 entries.
Malformed JSON, duplicate JSON keys/record IDs, unknown schema, NaN/Infinity,
dangling references, cycles and stale revision are rejected before scene writes.

## Проверки

```powershell
python -m unittest discover -s tests -v
python scripts/build_extension.py
```

Отдельный синтетический smoke для модели (после распаковки ZIP в отдельную папку):

```powershell
blender --background --factory-startup --python-exit-code 1 --python scripts/smoke_model_blender.py -- --addon-root <unpacked-zip-root>
```

Он проверяет поворот, единицы, исключение волос из роста, переименование,
дублированный UUID, ручную правку сетки, обновление, отказ и rollback.
Quad View и повторное открытие проверяются отдельно в интерактивном Blender:
нажать кнопку дважды, убедиться, что Workspace один, видны четыре ракурса
одной сцены, количество объектов и данные модели не изменились. Background
режим не может проверять экранный layout и native Ctrl+Z.

Распакуй ZIP в отдельную папку, затем **последовательно**, один процесс:

```powershell
blender --background --factory-startup --python-exit-code 1 --python scripts/smoke_blender.py -- --addon-root <unpacked-zip-root> --outdir <host-output-dir>
```

Для реально установленного extension вместо `--addon-root` используй
`--module bl_ext.user_default.rig_studio`. Не запускай два Blender одновременно.

Полная проверка штатной установки ZIP в отдельный локальный репозиторий расширений:

```powershell
blender --background --factory-startup --python-exit-code 1 --python scripts/install_smoke_blender.py -- --zip <absolute-zip-path> --outdir <separate-host-output-dir> --smoke scripts/smoke_blender.py
```

Репозиторий создаётся только для проверочного процесса, preferences не сохраняются;
результат установки записывается в `installation.json`. Для Mixar замени бинарник.

Smoke проверяет регистрацию/флаги undo, shared operator API, multi-character,
stale/invalid import без записи, stale props-dialog rename после смены профиля и
конкурентного обновления, настоящий Rigify rollback после metarig,
delete/reimport stale write после save/reopen с сохранённым revision high-water,
чужую именную коллизию, повтор без дублей, сохранение/reopen `.blend` и snapshot restore.
Выходы: `rs1_smoke.blend`, `rs1_smoke.json`, строка `RS1_RESULT` и exit code.
Готовность конкретного host определяется его реальным отчётом; этот README
сам по себе не утверждает успешные host/GUI прогоны или качество будущего рига.

GitHub CI не используется. Перед публикацией проверки выполняются локально.
