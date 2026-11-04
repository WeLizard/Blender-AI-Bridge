# Локальные проверки Bridge — инструкция для Astra и других агентов

**Обязательные ограничения:** `AGENTS.md` в корне Rig Studio, без GitHub Actions, один тяжёлый Blender/Mixar host за раз, исходную сцену владельца не менять, временные копии в `.studio-cache/` на F: (на машине владельца).

## A. Прежде чем запускать Blender

1. Проверить, какой экземпляр Blender 5.2.3 активен, открыт ли `Neiri-BaseBody.blend`, включён ли реально `bl_ext.user_default.mcp` и какой процесс слушает 127.0.0.1:9876.
2. Сравнить hash/snapshot git исходников и установленного addon; не менять включённые аддоны без запроса владельца.
3. Проверить, какой URL/socket отвечает за legacy `blender_ai_bridge` HTTP+token, не путать его с официальным MCP.
4. Проверить PR #2/#3/#4 в изолированных ветках/установленных копиях, **не объединять их автоматически**.
5. Сделать копию сцены и манифест сущностей до вызовов: объект/ID, parent, modifiers, armature, vertex groups/weights summary, shape keys, materials, Actions, scene camera, render settings, active context.

## B. Испытания

| Набор | Действия | Принимается, если |
| --- | --- | --- |
| B1 — камера | `ensure`, FRONT/SIDE/ORTHO frame, capture, pick, measure | PNG+metadata, масштаб, не изменились authoring ID/state |
| B2 — geometry/stale | изменить временный меш, попытаться `pick` по старому snapshot | stale отклонён; новый snapshot валиден |
| B3 — инспектор | без `model.register` list armatures, meshes, shape keys, UV, materials | read-only, полный bounded response, нет registration guard |
| B4 — разные клиенты | GPT/Claude/DeepSeek по одному и тому же API | совпадает schema/typed semantics, выдача соответствует актуальной сцене |
| B5 — кандидат | сделать лёгкое изменение в копии | original untouched; verify и approval перед commit |
| B6 — rollback | kill Blender/Gateway между prepare и commit | исходник не перезаписан, recovery status однозначен |
| B7 — addons | версия probe + вызов выданного права | unknown/disabled/mismatched аддон отклонён, нет fallback raw `exec` |
| B8 — advanced | RetopoFlow, StableGen, Auto-Rig Pro после B1–B7 | отдельные сценарии и human intervention для UI-only инструментов |

## C. Команды разработчика (конкретные пути уточнить под локальный checkout)

```powershell
# В репозитории Rig Studio
py -3 -m unittest discover -s tests -v
py -3 scripts/build_extension.py

# Для схем из docs/blender-ai-bridge
cd docs/blender-ai-bridge
py -3 -m pip install jsonschema
py -3 -m unittest discover -s tests -v
```

Для host smoke: `blender --background --factory-startup --python-exit-code 1 --python <trusted_test_script.py>` **только с заранее проверенным скриптом** и нужными args, не с неизвестным LLM script. Отдельные GUI/offscreen tests нужны, так как `GPUOffScreen` зависит от графического контекста и не все функции доступны в headless.

## D. Отчёт о каждой проверке

```text
Run ID / UTC timestamp / executor / independent reviewer
Commit SHA + changed paths + installed extension sha
Host Blender version / GUI vs background / graphics context
Scene copy basename + source fingerprint (без приватных путей)
Commands + input args + mode + output artifacts sha256
Metrics (vertices/triangles, scale, dimensions, pixel->ray, time)
Before/after authoring state (meshes, shape keys, weights, materials, actions, camera)
Results PASS/FAIL/BLOCKED + warnings + what is NOT tested
Crash/recovery test & evidence paths
```

**Нельзя** объявлять все тесты пройденными по одному скриншоту или отсутствию Python exception. Отдельный gate: save/reopen и недоступные/модальные аддоны.
