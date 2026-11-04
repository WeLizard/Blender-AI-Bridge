# Результаты диагностического прогона

Дата: 2026-11-04. Runtime: Linux container, Python + jsonschema, без Blender/bpy/GPU. Это адресные characterization probes, не production test suite и не подтверждение исправлений.

## Baseline

`python -m unittest discover -s docs/blender-ai-bridge/tests -v`: 5 tests, 5 PASS. Последний сохранённый прогон 0.077s. Проверены исходные examples/schema restrictions. Ни один из этих тестов не аутентифицирует клиента, не исполняет Blender и не проверяет реальное содержимое evidence.

## Pinned bytes

| Файл | Git blob SHA1 |
|---|---|
| command.v1.schema.json | dfca39f752ebbf2c25f58f2fe5590f332becc3df |
| capability.v1.schema.json | 8ed9a8790ed66f74a93bb47a192bec1db30368b4 |
| skill.v1.schema.json | 94cc7e576ee80b2deccffff85c93c61a7da1828a |
| result.v1.schema.json | 7c1e86dfc4a57e8cd3470406d4cbb5ca62b1d744 |
| handoff.v1.schema.json | 9d8b4574221bc39df73f6e817e452135dd432cdd |
| agent_camera.py | d337bb12abb05fed27b95a867a15c5820a76d8ca |

Локальные копии сверены с полученными через GitHub blob ID. Скрипт откажется запускаться на иных байтах, чтобы не приписать вывод другой версии. Camera function извлекается AST из проверяемого файла; весь addon не импортируется. В exec этого исследовательского скрипта компилируются только извлечённые функции из pinned trusted source; это не runtime разрешение агентам выполнять Python в Blender.

## Наблюдения

| Probe | Результат | Что именно доказывает |
|---|---|---|
| C01 | schema accepts | UV tool с read mode и без candidate guards допускается структурой |
| C02 | schema accepts | Два host_id могут различаться |
| C03 | schema accepts | Две версии сцены могут противоречить друг другу |
| C04 | schema accepts | Principal и approval строки не являются удостоверением |
| C05 | schema accepts | Self-review и выдуманные UUID удовлетворяют форме verified skill |
| C06 | schema accepts | Step может выйти за declared capabilities |
| C07 | schema accepts | verified=true без evidence допустим структурой |
| C08 | schema accepts | OK и error одновременно допустимы структурой |
| G01 | digest unchanged | Один hexagon / две triangles с теми же vertices и flat loops не различаются |
| G02 | digest unchanged | Изменение содержимого CURVE не включено в hash |
| G03 | digest unchanged | Unit scale не включён в hash |
| G04 | round-trip offset | Непрерывные project coordinates подаются как pixel indices с +0.5 |

**Итого: 12/12 описанных ограничений воспроизведены. Это не «12/12 защищено».** Schema cases показывают необходимость semantic/auth layers; это не exploit против запущенного Gateway, которого нет. G01–G03 используют mock Blender-like collections; G04 — чистая арифметика. Требуются отдельные native host regressions.

При 640×480 G04: world centre -> [320,240] -> NDC [0.0015625,-0.002083333333333437], ожидаемый непрерывный round-trip centre [0,0]. Тест не оценивает точность реального ray_cast.

## Воспроизведение

Получить документальную ветку PR #5 и файл `rig_studio/agent_camera.py` из pinned PR #2 (не заменять runtime main). Затем:

```sh
python docs/blender-ai-bridge/review-2026-11-04/audit_probes.py \
  --docs docs/blender-ai-bridge \
  --camera /path/to/pinned/agent_camera.py \
  --out .studio-cache/bridge-review/probes.json
```

Установка зависимостей: использовать среду с `jsonschema`; скрипт не устанавливает пакеты сам и не требует интернета. На Windows артефакты держать на F: согласно AGENTS.md. Полный JSON с входами генерируется локально и не содержит пользовательской сцены.

После исправления реализаций часть старых characterization probes должна перестать воспроизводиться; это ожидаемый сигнал смены baseline. Добавить обычные reject/pass regression tests для исправленного semantic service, а не переписать диагностический отчёт задним числом.
