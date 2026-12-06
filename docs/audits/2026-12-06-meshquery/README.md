# Аудит MeshQuery, 2026-12-06

Независимая проверка того, насколько стек MeshQuery действительно даёт агенту понимание частей
неизвестной модели. Проверено на репозитории `WeLizard/Blender-AI-Bridge`, ветка `main`,
head `b27bf0b9521b23536f2163b01e90138fdf77b33d`, заявленная версия 0.4.101.

Вывод аудита: интеграция MeshQuery реальна (тесты `tests/mesh_query_blender.py` — 38/38), но цель
«агент понимает части неизвестной модели» не закрыта. Ближайшая формулировка цели, с которой
согласован план: воспроизводимый маршрут «неразмеченная модель → наблюдения → найденная часть →
точная область поверхности → проверенный preview → изменение только этой области». Рабочая очередь
— `../../TASKS.md`, секция S4 (BAB-53…BAB-63).

## Файлы

| Файл | Что это | sha256 |
|---|---|---|
| `Blender_AI_Bridge_MeshQuery_Audit_RU_2026-12-06.md` | отчёт, 61 252 Б, без правок | `90e6f95541bcf16e777ae04b60d23a69899456ad5b4bf5be0ea58dacd0f52b54` |
| `MeshQuery_Audit_Evidence_2026-12-06.json` | доказательства: команды, логи, скрипты, хеши, 58 713 Б | `db217c0adc36d53e99e3328eecd6a52149e3ff3910c6dde0b7a2f2bbb8157239` |
| `repro/semantic_regression_probe.py` | воспроизведение фильтров и устаревания семантики (адаптированы пути) | — |
| `repro/neyri_probe.py` | `mesh_snapshot` по всем мешам GLB через `BAB_GLB` | — |
| `repro/inventory.py` | размер реестра инструментов и схемы | — |
| `repro/integration_test_run/`, `repro/semantic_probe_run/`, `repro/registry_inventory_run/` | команды, receipts и логи as-received | совпадают с `artifacts[]` в evidence.json |

`repro/*` в корне папки — запускаемые версии: репозиторий берётся из `BAB_REPO` (по умолчанию —
корень этого checkout), результат из `BAB_OUT`, модель из `BAB_GLB`. Оригиналы аудита
остались в `artifacts[].content_utf8` внутри `MeshQuery_Audit_Evidence_2026-12-06.json`
(`semantic_regression_probe.py` — sha256 `0464956b3308…`); для двух других as-received копии
лежат в соответствующих `*_run/` и воспроизводятся побайтно.

## Что подтверждено воспроизведением

| Проверка | Результат в логе |
|---|---|
| `material_name` для `target="edges"` | фильтр игнорируется: `bug_reproduced: true` (для `faces` — работает) |
| Переименование материала | `all_snapshot_hashes_equal: true`, старый `part_label` отвечает, `bug_reproduced: true` |
| Переназначение faces в другой слот | `all_snapshot_hashes_equal: true`, `bug_reproduced: true` |
| Правка sculpt face-set | `all_snapshot_hashes_equal: true`, `bug_reproduced: true` |
| Итог | `all_targeted_bugs_reproduced: true` (4 проверки) |
| Регрессия MeshQuery | `"passed": 38, "total": 38` |
| Нейри без разметки | 16 meshes, 38 186 tri, 0 quads, 17 частей, происхождение `material_slot`, у всех `part_confidence` = 0.5 |
| Реестр | 167 add-on + 6 proxy = 173 инструмента, `schema_json_characters` = 161 440 |

Статические находки по коду (не требующие запуска) перечислены в §6.3 отчёта: обрезка
`parts_summary[:40]`, unconsumed `overlap_truncated`, занижение стоимости маршрута выше
`MAX_PATH_EDGES_FOR_TURN`.

## Чего аудит НЕ проверял

- Существо `mcp__blender_bridge__*` в клиенте хозяина: внешний HTTP/stdio-транспорт не тестировался,
  подключения к пользовательскому экземпляру не было.
- Runtime Blender 5.x: прогоны сделаны в Blender 4.3.2 в одноразовом контейнере
  (`--background --factory-startup --disable-autoexec`), эквивалентность 5.x не заявляется.
  В этом репозитории принят Blender 5.3.0.
- Модельный бенчмарк сегментации: никакого recognition-ensemble не запускалось.
- Токены: размер схемы измерен в символах, а не в токенах — отсюда BAB-60.

## Как перепроверить локально

```bash
cd F:/Projects/Blender-AI-Bridge
export BLENDER_USER_EXTENSIONS="$(mktemp -d)"
"$BLENDER_BIN" --background --disable-autoexec --python-exit-code 1 \
  --python docs/audits/2026-12-06-meshquery/repro/semantic_regression_probe.py
BAB_GLB=/path/to/unlabeled.glb "$BLENDER_BIN" --background --disable-autoexec \
  --python-exit-code 1 --python docs/audits/2026-12-06-meshquery/repro/neyri_probe.py
sha256sum docs/audits/2026-12-06-meshquery/Blender_AI_Bridge_MeshQuery_Audit_RU_2026-12-06.md
```

Пользовательские сцены не открываются и не сохраняются: probe работает на синтетическом меше из
двух граней, `neyri_probe.py` читает GLB, указанный хозяином.
