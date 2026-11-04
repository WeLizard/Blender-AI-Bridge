# Installed Blender addons & extensions — manifest

> Собрано агентом (Claude/GLM) 2026-11-03 для Sol и других агентов.
> Источники: скан `C:/Users/Lizard/AppData/Roaming/Blender Foundation/Blender/*` + живой опрос
> включённых аддонов в работающем Blender через MCP-сокет. Версии в манифестах расширений почти везде дефолтные `1.0.0`.

## Активная среда

- **Blender 5.2.3 LTS**, установка Steam: `C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe`
- Конфиг: `C:\Users\Lizard\AppData\Roaming\Blender Foundation\Blender\5.2\`
- Живой экземпляр обычно открыт на Нейри (`Neiri-BaseBody.blend`)

## Включено сейчас (live-опрос, 2026-11-03)

### Встроенные
`cycles`, `rigify`, `node_wrangler`, `pose_library`, `blender_visual`, `io_scene_fbx`, `io_scene_gltf2`, `io_anim_bvh`, `io_curve_svg`, `io_mesh_uv_layout`, `bl_pkg`

### Extensions — blender_org (магазин)
| Аддон | Зачем |
|---|---|
| EdgeFlow | подгонка геометрии под кривые поверхности |
| Half_Knife | быстрый knife |
| PolyQuilt_Fork | ретопология |
| ThreeMF_io | импорт/экспорт 3MF |
| bool_tool | булеаны |
| bsurfaces_gpl_edition | ретопо по поверхностям |
| color_randomizer | случайные цвета объектам |
| fls_blcn | быстрое переключение языка интерфейса |
| looptools | LoopTools моделинг |
| magic_uv | UV-инструменты |
| nd | Non-Destructive Modeling |
| tinycad_mesh_tools | tinyCAD (построения по рёбрам) |
| vertex_group_assistant | упрощает риггинг одежды аватаров |

### Extensions — user_default (ручная установка)
| Аддон | Зачем |
|---|---|
| **mcp** | **MCP-мост: сокет 127.0.0.1:9876 для агентов (execute Python). Основной канал агентов.** |
| auto_rig_pro + ARP_rig_tools + proxy_picker | Auto-Rig Pro (риг Нейри) |
| faceit | Faceit (фейсиал, shape keys ARKit) |
| retopoflow | RetopoFlow 4 |
| Anime_Hair_Maker | создание аниме-волос |
| draw_xray | рентген-режим сетки |
| old_modifier_menu | старое меню модификаторов |

### Legacy-аддоны (scripts/addons, включены)
`PaintBridgeKrita` (мост Blender↔Krita, websocket ~:60600), `Tripo3d_Blender_Bridge`, `ShapeKeyWrap-main`, `TexTools_1_6_1`, `material-combiner-addon-master` (Shotariya)

### Кастомные дев-репозитории (extension repos на диске)
| Repo | Module | Путь | Что |
|---|---|---|---|
| Rig Studio (F:) | `rig_studio_f` | `F:/Blender-Extensions/RigStudio` | **Rig Studio** (этот репозиторий) как расширение |
| StableGen (F:) | `stablegen_f` | `F:/Blender-Extensions/StableGen` | StableGen + `stablegen_ru` (ру-сборка) |

## Прочее на диске (не включено / старые конфиги)

### Blender 5.2, установлен но выключен
- legacy: `auto_unwrap`, `blender_ai_bridge` (HTTP-мост агентов, порт из `~/.blender-ai-bridge/*.json`, поднимается в фоновых экземплярах), `quad_remesher` (bridge)
- `extensions/lab_blender_org/mcp` — **дубль моста в лабораторном репо, НЕ в списке repos** (осиротевшая копия; рабочая — `user_default/mcp`). Не редактировать её.
- `extensions/blender_org` (не включены из перечисленных выше): mixamo_rig, node_arrange, paint_system, ucupaint, unity_rig, univ

### Blender 4.3 (старый конфиг, период до 5.2)
- legacy: Anime Hair Maker, HumGen3D, ShapeKeyWrap-main, SimplyClothStudio, TexTools, io_mesh_3mf, material-combiner, quad_remesher, RetopoFlow 4, draw_xray.py
- extensions: HOps (Hard Ops 9), GamiFlow, Tissue, 3D Print Toolbox, ShapeKeySwapper, Cats Blender Plugin (unofficial), MeshDataTransfer, QRemeshify, Old Modifier Menu + часть blender_org из списка 5.2

### Blender 4.4 / 4.2
- 4.4: только пустой blender_org-репо; 4.2: аддонов нет

## Заметки агентам

1. Агентный канал в живом Blender: `bl_ext.user_default.mcp`, TCP `127.0.0.1:9876`, протокол `{"type":"execute","code":...}\0`, ранер `F:\Tools\Skills\stablegen-blender\scripts\blender_live.py`.
2. Не путать: `blender_ai_bridge` (HTTP+токен, discovery в `~/.blender-ai-bridge/`) — другой мост, обычно в фоновых экземплярах.
3. Мост MCP в коде репозитория: `rig_studio/ai_bridge/` (синхронизирован с `user_default/mcp`).
4. Устаревшие копии/дубли не удалять без спроса владельца.

## Доступно вообще (полная картина)

### Встроенные ядерные аддоны (Blender 5.2, `scripts/addons_core`, 13 шт.)
Включены: `bl_pkg`, `cycles`, `io_anim_bvh`, `io_curve_svg`, `io_mesh_uv_layout`, `io_scene_fbx`, `io_scene_gltf2`, `node_wrangler`, `pose_library`, `rigify`.
Выключены: `hydra_storm`, `ui_translate`, `viewport_vr_preview`.
В 5.x каталога legacy-аддонов больше нет — всё остальное живёт в extensions.blender.org.

### Каталог extensions.blender.org (снимок API от 2026-11-03)
- **Всего: 1607** расширений: 1317 add-on, 286 тем, 4 asset-library
- Совместимо с 5.2: **1601** (6 требуют 5.3+); из них под 5.0+: ~500
- Уже стоит из каталога: **19**
- Полный машинный список (id, имя, версия, tagline, минимальная версия Blender, майнтейнер): **`docs/installed_addons_full.json`** (~380 КБ, парсится агентами напрямую)
