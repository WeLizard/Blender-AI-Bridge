# Blender AI Bridge Observer 0.2 — исполняемый первый срез

Это **код**, а не ещё одна архитектура: независимый Host для Blender, локальный IPC, CLI и MCP stdio Gateway. Пакет временно находится в `Rig-Studio/bridge/`, но нигде не импортирует `rig_studio` и переносится целиком в будущий отдельный репозиторий. Рабочие файлы Rig Studio и legacy MCP на 9876 не меняются.

## Что работает в реализации

- Host с явным Start/Stop в панели Blender, случайным localhost-портом и новым observer token на запуск.
- Неблокирующий socket polling на главном потоке через Blender timers; никакого фонового потока с bpy.
- Фиксированные read-only операции, строгая структура JSON, host identity, byte/depth/client/time budgets.
- Неизменяемые снимки метаданных сцены с TTL, постраничным чтением и ссылками на объекты внутри снимка.
- Меши, parent/Armature modifier target, shape keys и их animation summary, UV, материалы, модификаторы, constraints, bones.
- Только список включённых аддонов; без сканирования/импорта неизвестных модулей и без автоматической установки.
- CLI и MCP stdio, общий контракт для любого совместимого агентного клиента. Имена моделей в коде не зашиты.
- Сброс снимков при load/undo/redo и очистка sockets/handlers/timers/своего connection file при остановке.

**Не реализованы:** запись в сцену, candidate executor, изменяющие адаптеры аддонов, Skill Lab certification, production task journal и recovery. PR #2/#3/#4 не слиты автоматически. Это начало E1, не объявление E1/E2 целиком готовыми.

## Запуск Gateway — без pip-зависимостей

Python 3.11+ вне Blender. Из каталога `bridge`:

```powershell
python -m baib --connection "C:\path\to\host-id.json" call bridge.health
python -m baib --connection "C:\path\to\host-id.json" call scene.snapshot
python -m baib --connection "C:\path\to\host-id.json" mcp
```

Для запуска из другого рабочего каталога установить пакет (`python -m pip install -e . --no-build-isolation`) либо добавить `bridge` в `PYTHONPATH`. Gateway не импортирует bpy; Host не нуждается в внешнем Python или LLM SDK.

## Сборка и включение Host

```powershell
python scripts/build_host.py --out "F:\Blender-Extensions\.studio-cache\baib-observer-0.2.0.zip"
```

Сборщик откажется перезаписывать существующий ZIP. Установить ZIP через Blender Extensions → Install from Disk. Открыть 3D View → Sidebar → **AI Bridge**, нажать **Start read-only Bridge**. Панель/Info report показывают путь к connection JSON в пользовательском Blender CONFIG/baib-observer. Передать этот локальный путь Gateway.

Автозапуска нет. Кнопка Stop удаляет собственные подключения/credential file. Нельзя публиковать connection JSON: в нём bearer token. Не копировать его в GitHub или вставлять в чат модели.

Минимальная версия в manifest — 4.2 по используемому API, **не гарантия тестирования всех версий**. Целевой пользовательский Blender 5.2.3 требует native qualification, как и установка ZIP/панель.

## Подключение MCP-клиента

Пример локального клиента с конфигурацией `mcpServers` (синтаксис конкретного приложения может отличаться):

```json
{
  "mcpServers": {
    "blender-observer": {
      "command": "C:\\Python311\\python.exe",
      "args": ["-m", "baib", "--connection", "C:\\path\\to\\host-id.json", "mcp"],
      "env": {"PYTHONPATH": "F:\\Projects\\Rig-Studio\\bridge"}
    }
  }
}
```

MCP subset: initialize/version negotiation, initialized notification, ping, tools/list, tools/call, text+structured result и image content для camera_image. Baseline 2025-11-25, совместимое согласование 2025-06-18. Не объявляются HTTP, resources, prompts, sampling, tasks и notifications списка инструментов. Все сообщения UTF-8 newline-framed; stdout только JSON-RPC. Реальный SDK и приложения моделей проверяются отдельно: собственный protocol harness не выдаётся за полный MCP certification.

## Инструменты

| MCP name | Host operation | Аргументы |
|---|---|---|
| bridge_health | bridge.health | {} |
| bridge_tools | tool.list | {} |
| scene_snapshot | scene.snapshot | {} |
| snapshot_page | snapshot.page | snapshot_id, offset=0, limit=25 |
| snapshot_object | snapshot.object | snapshot_id, object_ref |
| addons_list | addons.list | {} |
| camera_capture | camera.capture | axis, projection, width, height, margin, objects |
| camera_image | camera.image | capture_id |
| camera_project | camera.project | capture_id, world_xyz |
| camera_pick | camera.pick | capture_id, pixel_xy |
| camera_measure | camera.measure | capture_id, pixels (две точки) |

Путь пользователя, bearer token, principal/mode/approval и Python-код не принимаются как tool arguments. Неизвестные поля/операции отклоняются. Изменяющих операций нет вообще, поэтому клиент не может выдать write за read.

`snapshot_id` ссылается на **исторические неизменяемые метаданные**, а не на актуальную геометрию и не на разрешение записи. Изменение live сцены не меняет содержимое ранее созданной страницы. Чтобы узнать новое состояние — новый scene_snapshot. При load/undo/redo старые снимки сбрасываются. TTL 120 секунд, максимум 4 снимка. Snapshot хранится как JSON bytes, не как живые bpy ID.

Лимиты: 1000 объектов, 64 элемента в каждой секции подробностей (явно `truncated`), максимум 100 summaries на странице, 2 MiB на сохранённый снимок, 1 MiB на IPC-ответ, 64 KiB на запрос, 8 TCP-клиентов. Большая сцена получает LIMIT, а не обрезанный «полный» отчёт. В Edit Mode данные исходного Mesh могут быть несинхронизированы: это явно отмечено; update_from_editmode не вызывается ради чтения.

## Границы доверия

Токен подтверждает владение observer connection, но пока не различает агентные identities/scopes. Несколько клиентов с тем же токеном действуют в одной локальной области чтения. Это не production multi-tenant authorization и не sandbox для недоверенных аддонов. Уже загруженный Python в Blender доверенный; сторонние extensions остаются источником собственных side effects.

На POSIX connection file создаётся 0600 и проверяется владелец. На Windows используется ACL выбранной пользовательской папки; отдельный ACL/sandbox здесь не реализован. Endpoint только 127.0.0.1, но loopback сам по себе не защита: credential обязателен. Legacy raw-exec MCP не отключается и не становится безопасным от наличия этого Host.

Нет массового addon probe/poll/enable и нет записи custom UUID в авторские объекты. Наблюдение всё равно может передать названия/метаданные облачной модели через выбранный клиент: разрешать её доступ должен владелец. Gateway не делает ни одного вызова LLM/API сам.

Read handler сериализован; 8 ms poll budget действует **между** операциями и не прерывает тяжёлый C/Python вызов. Timeouts не являются cancel/rollback. В headless Blender timer не используется: supplied smoke вызывает host.poll() явно.

## Проверки

```powershell
python -m unittest discover -s tests -v
python -m compileall -q baib host_extension scripts tests
```

Проверяются JSON/identity/auth, неизменяемость/TTL снимков, реальные TCP соединения, частичные/повреждённые кадры, CLI-процесс, **два отдельных MCP Gateway subprocesses к одному fixture Host**, mock bpy lifecycle/cleanup и snapshots. Fixture специально возвращает `backend=test-fixture-not-Blender`.

Native synthetic smoke подготовлен отдельно, без авторской Нэйри:

```powershell
& "C:\path\to\blender.exe" --background --factory-startup --python-exit-code 1 --python scripts/smoke_blender.py -- --gateway-python "C:\path\to\python.exe"
```

Не запускать smoke в живом авторском файле: скрипт требует background и пустой filepath. Он создаёт свою маленькую сцену, поднимает реальный Host, вызывает CLI через TCP, проверяет меш/shape keys/Armature relation и неизменность исходных данных этого теста. Native smoke не включает save/reopen и рендер; это отдельные будущие gates.

Фактический результат текущей реализации — [TEST_RESULTS.md](TEST_RESULTS.md). Отсутствующие host/client проверки не заменяются mock-тестами. Без автоматического merge и GitHub Actions.

## Точки продолжения

Камера интегрирована в 0.2; native qualification остаётся обязательным; далее отдельный candidate worker с versioned source refs, server-owned effects, approval и recovery journal. Этот observer **не открывает write path** до их реализации. Референсы: Issues #7, #8, #9 и architecture PR #5 / review PR #6.

## Первичные спецификации

- https://modelcontextprotocol.io/specification/2025-11-25/basic/transports
- https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle
- https://modelcontextprotocol.io/specification/2025-11-25/server/tools
- https://docs.blender.org/api/5.0/bpy.app.timers.html

Лицензия GPL-3.0-or-later, как у исходного репозитория. LICENSE включён в ZIP Host. Нет сторонних исходников аддонов и пользовательских моделей в дистрибутиве.


## Камера 0.2 — исполняемый отдельный срез

Подробный контракт и проверки: [CAMERA_SCOPE_RU.md](CAMERA_SCOPE_RU.md).
Добавлены `camera_capture`, `camera_image`, `camera_project`, `camera_pick`,
`camera_measure` (Host names `camera.capture/image/project/pick/measure`).
Это геометрическая диагностическая камера, не фотография текущего viewport:
она показывает непрозрачные evaluated surfaces без материалов, света, UI,
hair particles, volume и local-view isolation. Никаких Camera/Empty/Image ID,
дисковых PNG и произвольных путей вывода. Изображение возвращается из памяти
по явному `camera_image`, включая MCP image content.

Старый PR #2 не сливается в Rig Studio автоматически. Его математические идеи
сохранены; runtime изолирован от Rig Studio и ошибки fingerprint/pixel convention
устранены новым surface-snapshot контрактом, а не патчем установленного аддона.
