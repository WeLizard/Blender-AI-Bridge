# AI_AGENT Camera — реализация (ветка для PR)

Модуль `rig_studio.agent_camera` обслуживает **типизированные** команды `adapter.execute` и не зависит от заполнения профиля Rig Studio. `AI_AGENT` и `AI_AGENT_Target` — временные **не привязанные к сцене** datablocks Blender. Они не заменяют пользовательскую камеру и не добавляют объекты в авторский `.blend`. Задача `frame` берёт координаты реально вычисленных `bound_box` выбранных мешей; `capture` использует `GPUOffScreen` в окне Blender. В headless доступно кадрирование и измерение, но не GPU PNG.

## Использование из запущенного Blender

```python
from rig_studio import adapter

adapter.execute({"command": "camera.ensure"})
adapter.execute({"command": "camera.frame", "axis": "FRONT", "projection": "ORTHO", "width": 1024, "height": 1024})
shot = adapter.execute({"command": "camera.capture", "path": "F:/temp/neyri_front.png", "width": 1024, "height": 1024, "grid": True})
token = shot["result"]["snapshot_token"]
result = adapter.execute({"command": "camera.pick", "snapshot_token": token, "pixel_xy": [512, 400]})
```

Сохранённый `snapshot_token` действителен пять минут; проверяются путь и SHA256 PNG, источник сцены, вычисленная геометрия. Максимум для гарантированного fingerprint — 2 млн вершин во всех вычисленных мешах сцены; большие сцены снимаются, но `camera.pick` честно отказывает, а не притворяется, что кадр не устарел.

`camera.project` проецирует мировую XYZ точку на пиксели кадра; `camera.measure` считает расстояния по 3D-координатам с учётом `scene.unit_settings.scale_length`. Сетка отображает **плоскость, перпендикулярную взгляду и проходящую через target**, а не мировую XY-плоскость. В перспективе её масштаб действителен **только на глубине target**, в ортографии — на любой глубине. Координаты PNG сверху-слева, X вправо, Y вниз.

## Проверки

- `python -m unittest tests.test_agent_camera -v` — математика, схемы и устаревшие снимки.
- `blender --factory-startup --background --python scripts/smoke_ai_agent_camera.py -- "F:/.../Neiri-BaseBody.fbx"` — проверка съёмочной геометрии/безопасности без сохранения проекта; требуется доступный аддон импорта FBX и Rig Studio в `PYTHONPATH`.
- GPU-проверка `camera.capture` возможна только в живом Blender с доступным `VIEW_3D` и GPU; **в изолированном окружении она ещё не пройдена**.

## Безопасность и ограничения

Только типизированные операции этой обёртки не предоставляют исполнение произвольного кода. Существующий MCP `execute Python` по порту 9876 — **отдельный мощный небезопасный транспорт**, и эта реализация не защищает его от вызывающего напрямую `bpy` агента. Не открывать порт наружу, не путать с `blender_ai_bridge` по HTTP. Функции `capture` не переключают `scene.camera`, не обновляют viewport пользователя и не изменяют настройки рендера. Перед применением на оригинальной Нэйри необходим ручной host smoke-тест на копии или импортированном FBX.
