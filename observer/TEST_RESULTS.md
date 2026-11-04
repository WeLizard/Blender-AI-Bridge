# Observer + Camera 0.2 — фактические проверки

Дата: 2026-11-04. База: PR #13 (`9b126d8`), 18 исходных файлов из прикреплённого
source ZIP совпали с зафиксированными Git blob IDs. Сначала повторён baseline:
41/41 PASS. Нативный Blender/bpy/GPU в окружении отсутствует.

## Исполнено в Linux / Python 3.13.5

```
python -m compileall -q baib host_extension scripts tests
python -m unittest discover -s tests -v
```

Последний прогон перед публикацией: **79 tests, 79 PASS, 7.819s**. Compileall PASS.
41 существующий тест сохраняется (два ожидаемых размера каталога обновлены 6→11),
38 добавлены: 28 camera math/service/hash, 8 native-adapter tests с явными bpy/gpu
двойниками, 2 сквозных camera transport теста.

Доказано в этих условиях:
- Шесть осей × две проекции × portrait/landscape: вершины тестового bbox внутри кадра.
- project→ray/triangle возвращает исходную 3D точку, без дополнительного +0.5 пикселя.
- Проверены near/far clipping, double-sided hit, miss, degenerate geometry,
  конечные числа, bounds, orthographic scale и разные размеры сцены.
- Polygon boundaries, triangulation, transformed curve surfaces, object identity,
  scene/view layer/frame и unit scale участвуют в fingerprint.
- Несвежий project/pick/measure отклоняется. Исторический PNG имеет явный historical=true.
- Отказ render/PNG budget/смена geometry во время capture не публикует capture_id.
- TTL/eviction/epoch invalidation, не более двух PNG в памяти; отсутствие output path args.
- PNG chunks/CRC/dimensions/row orientation; восстановление изменённых GPU state/matrix
  stacks и освобождение Offscreen в success/failure на тестовом GPU double.
- to_mesh_clear вызывается для временных mesh/curve surfaces и на ошибках budget/conversion
  в bpy double; не создаются camera/target/image IDs этим renderer.
- **Реальный TCP**: capture→project→measure даёт 1м; изменение units вызывает STALE_CAPTURE.
- **Два отдельных MCP Gateway subprocesses** через один fixture Host получают одинаковый
  PNG и правильный image content; запрещённый path отклонён до renderer.
- Детерминированная сборка ZIP и импорт Gateway без bpy проверяются существующими tests.

Fixture backend и его простая картинка НЕ являются рендером Нэйри, настоящим Blender,
реальной GPU или двумя языковыми моделями. Это сквозная проверка кода transport/памяти,
которой не подменяется нативная приёмка.

## Не исполнено

- `scripts/smoke_camera_blender.py` на native GUI/GPU и geometry-only в Blender.
- Windows установка ZIP, реальный 5.2.3 shader/backend, VRAM/скорость на Нэйри.
- Реальные MCP приложения/модели, independent review, save/reopen и production acceptance.
- Старый GLM smoke PR #2 не относится автоматически к новому geometry_solid renderer.

Поэтому PR Draft, автоматического merge нет. Runtime пользователя, авторский .blend,
legacy bridges и GitHub Actions не менялись. Срез реализует камеру Observer, не candidate
editing/recovery/Skill Lab и не завершает всю архитектуру.
