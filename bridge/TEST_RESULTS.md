# Observer runtime 0.1 — результаты реализации

Дата: 2026-11-04. Среда фактического прогона: Linux container, Python 3.13.5, стандартная библиотека. Исходники в этом каталоге; старый Rig Studio не изменялся.

## Выполнено

```
cd bridge
python -m unittest discover -s tests -v
Ran 41 tests in 5.273s
OK

python -m compileall -q baib host_extension scripts tests
# exit 0
```

41 — число тестов реализации, а не диагностических замечаний. Из них 5 проверок JSON, 14 service/snapshot/identity, 10 network/subprocess, 3 MCP state/protocol, 7 mock-bpy backend/lifecycle и 2 distribution checks.

Проверены реальные loopback TCP соединения, CLI subprocess и два отдельных MCP Gateway subprocesses, которые проходят initialize/tools/list/tools/call и читают один immutable snapshot. Серверная тестовая сцена — FixtureBackend с явным `backend=test-fixture-not-Blender`. Это доказывает межпроцессный путь исполнения и одинаковые ответы, а не подключение реальных Claude/DeepSeek/GPT к Blender.

Выполнены отказы: неверный token/host/version, поддельные principal/mode/approval поля, raw Python/неизвестный tool, duplicate JSON keys, NaN/Infinity, cyclic/deep/oversized payload, неверные страницы, протухший/чужой object_ref, частичные и повреждённые TCP frames. Ошибка обработчика не раскрывает traceback/секреты на wire.

Mock bpy проверки исполняют настоящий `baib.host` на test double: метаданные mesh/rig/shape keys, ограничения размера, без импорта неизвестных addon modules, Start/Stop, load invalidation, cleanup при ошибке timer registration. Это НЕ native Blender API тест.

Сборка Host ZIP повторена дважды: байты совпадают. CRC архивов проверен; manifest/entry point/LICENSE/host core присутствуют, внешний Gateway в Host ZIP не включён. Import Gateway не загружает bpy.

## Не выполнено

- Native Blender 5.2.3 / Windows GUI / установка extension ZIP.
- Native synthetic smoke (`scripts/smoke_blender.py` подготовлен, но здесь не запускался).
- Save/reopen, GPU camera/PNG, существующая Нэйри и аддоны на машине пользователя.
- Независимый SDK/client conformance run; реальные запросы моделей; независимое агентное ревью.
- Запись в сцену, candidate transaction/recovery, внешняя ОС-изоляция — не реализованы в этом срезе.

В окружении нет Blender/bpy; попытка получить pip dependencies упёрлась в недоступный DNS. В результате реализация и тесты не требуют скачивания зависимостей. Не выдавать отсутствие загрузки за проверку совместимости.

## Статус

`IMPLEMENTED + LOCAL_UNIT_AND_IPC_PASS`, native qualification pending. Draft PR; без автоматического merge и GitHub Actions. GLM smoke камеры PR #2 не переносится на этот новый Host: это другая реализация, её нужно проверить отдельно.
