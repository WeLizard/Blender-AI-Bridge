# Camera scope 0.2 — код и контракт

База: PR #13, commit `9b126d805cef888a825b796658434c41080db728`.
Новый срез расширяет **независимый** `bridge/`, не установленный Rig Studio.

## Реализовано

Пять Host/MCP пар: `camera.capture`/`camera_capture`, `camera.image`/`camera_image`,
`camera.project`/`camera_project`, `camera.pick`/`camera_pick`,
`camera.measure`/`camera_measure`. CLI использует Host names.

`camera.capture` принимает только `axis` (FRONT/BACK/LEFT/RIGHT/TOP/BOTTOM),
`projection` (ORTHO/PERSP), `width`, `height`, `margin`, необязательные `objects`.
Значения по умолчанию: FRONT, ORTHO, 512×512, margin=1.15, все поддержанные видимые
поверхности активного view layer. Список объектов задаёт изолированную выборку;
геометрия за её пределами НЕ становится невидимым препятствием для pick.
Имена нужны только для read-only выбора в момент capture; результат фиксирует
runtime surface identity и hash. Они не являются persistent edit refs.

Результат: capture_id, матрицы view/projection/inverse/camera world, clipping,
проекция, размеры, физический масштаб ORTHO, unit scale, scene/view-layer/frame,
состав поверхностей, hashes PNG и геометрии, время/TTL. PNG отдельно возвращается
по camera.image: CLI получает base64, MCP — настоящий image content плюс небольшой
structured metadata без дублирования base64.

Камера — математическое состояние, а не bpy Camera. Shader рисует detached
triangles через GPUOffScreen. PNG кодируется стандартной библиотекой. Не создаются
Camera/Empty/Image datablocks, дисковые картинки или пользовательские пути вывода.
Все temporary evaluated meshes освобождаются через to_mesh_clear в finally,
GPUOffScreen и изменённые depth/blend/viewport/matrix-stack состояния очищаются
и восстанавливаются также при ошибке. Никаких bbox-геометрических заглушек.

## Что изображается и что НЕ изображается

`geometry_solid_v1` — диагностический непрозрачный render evaluated surfaces.
MESH, CURVE, SURFACE, FONT и META проходят через evaluated to_mesh. WIRE display
не делает поверхность проволочной: рисуется именно диагностическая геометрия.
Материалы, textures/alpha, освещение сцены, World, particles/hair, объёмы, UI overlays,
локальная изоляция пользовательского viewport не воспроизводятся. Color profile
фиксирован в коде; это не beauty/render-preview и не контроль цвета материала.

Обычные неподдержанные типы исключены с указанием `excluded_types`; явно выбранный
неподдержанный/невидимый объект отклоняется. Instanced surfaces пока отклоняются
явно (включая случаи с инстансами вне явной выборки), а не молча пропадают.
Edit Mode отклоняется. EEVEE/Cycles и GUI ретопологии этим срезом не реализованы.

PNG требует интерактивного Blender с доступным GPU context. В background возвращается
CAPABILITY_UNAVAILABLE; headless рендерер здесь не заявлен. Geometry-only native smoke
подготовлен отдельно от GUI/PNG smoke.

## Координаты, свежесть и измерения

Координаты пикселей непрерывные, от левого верхнего края: X вправо, Y вниз.
Центр целочисленного пикселя (i,j) — (i+0.5,j+0.5). project возвращает уже непрерывные
координаты, и pick **не** добавляет вторую половину пикселя. Допустимы дробные значения.
`project` проверяет попадание в объём кадра, но не occlusion.

`pick` пересекает луч с теми же submitted evaluated triangles, которые рисует camera.
Это double-sided geometric hit между near и far clip, не чтение оригинального face ID.
Возвращаемый evaluated_polygon_index нельзя использовать для изменения исходной сетки.
`measure` принимает два пикселя, выбирает две поверхности и измеряет прямое 3D расстояние
в world units, метрах и миллиметрах. Не геодезическая длина, не расстояние по картинке.
Промах хотя бы одного луча даёт NO_SURFACE, а не нулевой размер.

Перед project/pick/measure заново собирается тот же surface scope и проверяется digest:
координаты **всех** extracted vertices, границы полигонов, triangulation/face mapping,
идентичности объектов, scene/view layer, frame/subframe и unit_scale. CURVE проверяется
как фактическая преобразованная evaluated поверхность, не только transform/bbox.
Capture публикуется только если geometry hash до/после render совпал. Порог/структуру
hash нельзя переиспользовать как универсальный writer guard: это контракт конкретного
геометрического наблюдения, не сертификат материалов/всей авторской сцены.

Старые изображения разрешено получить через camera.image как явно **historical**:
оно не утверждает свежесть. Live geometry queries после изменения получают STALE_CAPTURE.
Load/undo/redo/stop очищают обе коллекции снимков через существующий service.invalidate.
TTL 120s, максимум 2 camera captures независимо от 4 metadata snapshots; каждый клиент
с общим observer token использует общий кэш и может вытеснить старый capture.

## Лимиты и доверие

До 1000 исходных объектов, 128 surfaces, 200000 extracted vertices, 200000 triangles,
600000 polygon loops, 64..1024 pixels по стороне и PNG не более 600000 bytes.
Бюджеты проверяются до публикации; переполнение требует уменьшить выборку/разрешение.
Треугольники рисуются в обеих ориентациях, чтобы не менять недоступный для чтения GPU
culling state. Это увеличивает draw buffer; реальная производительность на 81k tris
Нэйри ещё не измерена. C/GPU evaluation нельзя прервать Python timeout посередине;
существующий polling deadline не является отменой. Async jobs остаются следующим срезом.

Никаких операций записи, raw exec, arbitrary file paths и нового сетевого endpoint.
Source drivers/уже включённые addons остаются доверенной частью Blender: to_mesh не
превращает существующий процесс в OS sandbox. Общий bearer всё ещё даёт одну observer
роль; per-agent ACL и безопасные изменяющие operations здесь не реализуются.

## Быстрый путь для агента

1. `camera_capture` → `capture_id` и калибровка.
2. `camera_image` с этим capture_id → изображение.
3. `camera_pick` с непрерывным pixel_xy → поверхность; либо `camera_project` для XYZ.
4. `camera_measure` с `pixels: [[x1,y1],[x2,y2]]` → размер.
5. При STALE_CAPTURE/CAPTURE_EXPIRED снять новый кадр; не повторять старый pick вслепую.

Пример capture arguments: `{"axis":"FRONT","projection":"ORTHO","width":512,"height":768,"objects":["Body"]}`.
Никакая команда не пишет на диск. Сохранение полученного PNG вне Blender может выполнить
доверенный клиент отдельно с собственным выбором пути.

## Проверка

`python -m unittest discover -s tests -v` — pure math, geometry hash, bounded service,
explicit bpy/gpu doubles, TCP и два отдельных MCP-процесса с test fixture backend.
**Не выдавать их за настоящий GPU render или запуск двух LLM.**

На пользовательском компьютере, только в отдельно запущенной factory-startup сцене:

```
blender --background --factory-startup --python-exit-code 1 --python scripts/smoke_camera_blender.py -- --geometry-only
blender --factory-startup --python-exit-code 1 --python scripts/smoke_camera_blender.py
```

Первый проверяет native extraction/curve/unit invalidation без PNG. Второй — GUI/GPU,
шесть осей и две проекции, хэш PNG, метрику 1м, stale mesh и отсутствие изменений
перечисленных source IDs/settings. Эти скрипты НЕ запускались в текущем окружении:
Blender/bpy отсутствуют. Установка ZIP на Windows, реальные клиентские приложения,
save/reopen и независимый review остаются открытыми gates. Авторская Нэйри не открывалась.

## Первоисточники API

- https://docs.blender.org/api/current/bpy.types.Object.html — evaluated to_mesh / to_mesh_clear.
- https://docs.blender.org/api/5.2/gpu.shader.html — FLAT_COLOR, pos/color, GPU matrices.
- https://docs.blender.org/api/5.2/gpu.matrix.html — push/pop context managers и projection.
- https://docs.blender.org/api/5.2/gpu.types.html — GPUOffScreen, framebuffer readback.

API-страницы подтверждают используемые механизмы, но не заменяют smoke на конкретной
сборке Blender. Положительный GLM smoke старого PR #2 — отдельная историческая проверка,
не тест этого нового renderer. Этот PR не меняет PR #2 или установленный legacy MCP.
