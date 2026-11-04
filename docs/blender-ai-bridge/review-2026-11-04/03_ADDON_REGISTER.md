# Аддоны: инвентаризация, пути интеграции и квалификация

Дата: 2026-11-04. Источник наличия — пользовательский [манифест](../../INSTALLED_ADDONS_MANIFEST.md) от 2026-11-03. Это не live-опрос текущего хоста. Встроенные/extension/legacy записи не смешиваются с каталогом магазина: 1607 элементов каталога не являются установленными аддонами. Названия вроде `1.0.0` в manifest не считаются достоверной версией кода без сопоставления.

**Покрытие:** все именованные группы манифеста учтены ниже. Для части изучена первичная документация; для части пока только роль по манифесту и список необходимых проверок. Исходники каждого установленного аддона, включая коммерческие, не получены и не аудированы. Ни один новый аддон не установлен/куплен, выключенные не включались.

## 1. Единица поддержки — операция

Обозначения предлагаемого пути: **D** — прямой Blender data API; **O** — оператор с контролируемым контекстом; **M** — modal/GUI-сессия; **J** — внешняя/долгая задача; **U** — неизвестно до локального probe. Это не сертификат доступности и не единый рейтинг всего аддона.

Доказательства: **I** — только inventory; **P** — первичный документ рассмотрен; **C** — рассмотрен конкретный код проекта; **H** — внешний host-отчёт с указанным scope. Статус support всегда отдельно: discovered → documented → probed → qualified → revoked. Строка ниже не делает операцию qualified.

Первый probe записывает Blender build, actual module identifier/path scope, module/code hash, declared version, loaded/enabled, нужные RNA/operator schemas, exact fixtures, effects и test artifacts. Не включать всё автоматически, не вызывать все `poll()` в авторской сцене. Read-only inspect не импортирует неизвестные addon modules ради описания.

## 2. Активные встроенные и транспорт

| Запись манифеста | Путь / первый scope | Ограничение и приёмка | Evidence |
|---|---|---|---|
| cycles | D/J: backend/render descriptor | VRAM, cancel, артефакты; render не часть минимального structural inspect | I |
| rigify | O: кандидат скелета через Rig Studio provider | Не перериггивать уже связанную ARP Нэйри; существующие safeguards | I,C проекта |
| node_wrangler | O: отдельные node-операции | NodeTree ownership, context, не целый UI макрос | I |
| pose_library | D/O: browse/apply pose candidate | Actions/assets/rig identity, pose rollback | I |
| blender_visual | U: определить origin | В manifest live list есть, во втором core list нет; не объявлять встроенным без проверки | I |
| io_scene_fbx | O/J: export candidate | units/axes/actions/custom properties, artifact + reimport validation | I |
| io_scene_gltf2 | O/J: export candidate | skins/morphs/materials, dependency files и reimport | I |
| io_anim_bvh | O: animation import/export | fps, rest pose, axis, action conflicts | I |
| io_curve_svg | O: import into candidate | paths, curve scale, input file policy | I |
| io_mesh_uv_layout | O: UV layout artifact | output namespace, UV revision, file overwrite | I |
| bl_pkg | U: package administration only | Не предоставлять LLM автономную install/upgrade capability | I |
| mcp / bl_ext.user_default.mcp | legacy raw Python transport | Не считать безопасным dispatcher; explicit developer mode | I,C проекта |

Официальная документация Blender предупреждает о контекстности операторов и проблемах Python threading [S01,S02]. Головной API предпочитает D, но не делает невозможные D-аналоги вместо существующих O. Операция с GUI context не равна необходимости хаотично кликать мышью.

## 3. Активные extensions.blender_org

| Аддон | Предлагаемый scope | Конкретный gate / первый тест | Evidence |
|---|---|---|---|
| EdgeFlow | O: Set Flow на явно выбранных рёбрах | Edit Mode, sorted edge selection, displacement/silhouette, exact installed version | I,P S03 |
| Half_Knife | M/U: ограниченная операция реза | Неизвестный callable API; cancellation и topology checks | I |
| PolyQuilt_Fork | M: ретопология в отдельном workspace | Геометрия source/target, переключение инструмента, cancel, UI ownership | I,P S04 |
| ThreeMF_io | O: import/export candidate | Не путать с историческим io_mesh_3mf; units/material/mesh count | I |
| bool_tool | O: boolean candidate | operand ownership, modifiers vs destructive apply, manifold только по задаче | I |
| bsurfaces_gpl_edition | O/M: surface construction | strokes/curve input, создаваемый mesh, dependency scope | I |
| color_randomizer | O: material/colour assignment | seed воспроизводим, shared material write-set | I |
| fls_blcn | UI settings | Не core capability; изменение языка ломает GUI automation | I |
| looptools | O: одна ограниченная geometry-операция | Первый кандидат для provider; selection/mode/shape keys сохраняются [S05] | I,P |
| magic_uv | O: одна UV-операция | Первый кандидат для provider; UV loop count/finite/island/overlap policy [S06] | I,P |
| nd | O/M: modifier-based operations | Non-destructive не значит «без изменений»; owned cutters/modifiers/collections [S07] | I,P |
| tinycad_mesh_tools | O: edge construction | selection ordering, tolerances/units, invalid intersections | I |
| vertex_group_assistant | O: transfer weights only initially | Отдельно от delete bones; существующий ARP rig защищён [S08] | I,P |

**Важное про Vertex Group Assistant:** в первичной странице есть удаление костей, отсутствующих среди vertex groups, причём без Duplicate Armature меняется родительский armature. Такой признак НЕ означает, что контрольная/механическая кость не нужна. Автоматическую cleanup-операцию не включать в общий «починить риг», проверять drivers/constraints/animation и allowed diff [S08].

## 4. Активные character/retopo user_default

| Аддон | Путь | Что исследовать и отделить | Evidence |
|---|---|---|---|
| auto_rig_pro | D/O/J | Inspect, Check, Fix, bind, export — отдельные capabilities; source config scripts gate | I,P S09 |
| ARP_rig_tools | D/O/M | pose/rig controls без изменения rest skeleton; не считать то же самое, что exporter | I,P семейство |
| proxy_picker | M/UI | picker interactions; смена UI и выбора, не общая геометрическая capability | I |
| faceit | D/O/J | inventory/ARKIt mapping, generate/bake, control rig отдельно | I,P S10 |
| retopoflow | O + M | standalone helper operators против modal brushes; квалификация каждой операции | I,P S11 |
| Anime_Hair_Maker | U/O/M | установить точный upstream/build, generators/curves/assets/mesh contract | I |
| draw_xray | UI | overlay side effects и возврат состояния; не geometry action | I |
| old_modifier_menu | UI | совместимость меню, не функциональная зависимость Bridge | I |

### ARP: скрытые эффекты даже у типизированного exporter

Документация [S09] различает Check Rig (report) и Fix Rig (изменения stretch/Preserve Volume). Экспорт поддерживает Custom Export Script: заданный в сцене Python может исполняться внутри иначе «разрешённой» операции. Поэтому проверка только имени tool недостаточна. Source config входит в fingerprint; hooks отключены/отклоняются по умолчанию в restricted профиле. Custom bones, selection actions и shape-key animation relations требуют отдельной проверки. Копирование в кандидат не обезвреживает Python hook без изоляции ОС.

### RetopoFlow: не помещать целиком в UI-only

Первичная страница Helper Ops [S11b] описывает operator Relax, отдельно от brush; changelog в поиске показывает standalone operator в 4.2.0. При прямом открытии changelog был получен более старый cached снимок 4.1.9. Поэтому номер последнего релиза и наличие конкретной операции в пользовательской установке здесь не утверждаются: нужен version/code hash + local probe. Само наличие documented helper operators достаточно, чтобы отказаться от архитектурного правила «весь RF только мышью».

В RF4 вход в инструменты меняет snapping, selection, overlays, vertex creases и другие настройки [S11c]. План восстановления должен проверять их реально, а не считать модальный инструмент транзакционным по обещанию UI. Pins не означают запрет всех трансформаций.

## 5. Активные legacy bridges и утилиты

| Аддон | Путь | Integration gate | Evidence |
|---|---|---|---|
| PaintBridgeKrita | J + M, межприложный provider | Capture state и Image ID; projection меняет texture pixels; входящие WebSocket изменения инвалидируют snapshots | I,P S12 |
| Tripo3d_Blender_Bridge | J: receive/import generated asset | Отличить DCC Bridge от Tripo API generation plugin; согласие на передачу данных/расходы; inspect generated candidate | I,P S13 |
| ShapeKeyWrap-main | O: transfer on duplicate target | Source/target active selection, replace flags, driver links, shape-key basis; negative topology tests | I,P S14 |
| TexTools_1_6_1 | O/J: UV first, bake later | Exact package identity; UV/bake actions и texture writes раздельно | I,P S15 |
| material-combiner-addon-master (Shotariya) | U/O/J | Atlas/image rewriting, UV changes, source textures immutable, source/license pin | I |

ShapeKeyWrap заменяет совпадающие ключи при соответствующем флаге и может привязывать значения drivers [S14]. Имя кнопки Transfer не даёт разрешения уничтожить исходные ключи. Тесты: vertex count unchanged, key names/deltas/drivers allowlist, expression holdout, save/reopen. Сообщение оператора об успехе не заменяет эти проверки.

PaintBridgeKrita предоставляет собственные multi-pass capture и историю viewport, но это не доказательство готового machine-safe API [S12]. Не писать вторую конкурирующую систему painting; адаптировать документированный контракт после изучения локального кода. Только localhost по авторскому описанию не означает автоматическое соблюдение lease Bridge.

## 6. Dev-репозитории: наличие каталога не равно enabled

| Снимок | Роль | Решение |
|---|---|---|
| rig_studio_f / Rig Studio | специализированный rig provider | Подключить existing execute/capabilities; generic Scene Inspector/Camera после extraction не должны требовать model.register |
| stablegen_f / StableGen и stablegen_ru | генерация/texturing через ComfyUI | Установить какой fork действительно загружен; один владелец queue/job lifecycle; external job id и immutable manifests |

StableGen [S16] работает с внешним ComfyUI, имеет Scene Queue и snapshots. Его запуск batch способен открывать другие сцены: только отдельный worker, не живая авторская сцена. Документация Troubleshooting различает ожидание heartbeat и отмену генерации; Gateway timeout не означает, что внешний job остановлен. Provider обязан вернуть external job_id и позволить reconciliation, не дублировать submit по timeout. Покрытие текстур оценивается не количеством камер, а visibility/angle/texel coverage на поверхности.

## 7. Установлено, но выключено в 5.2

| Запись | Стратегия, не включать автоматически |
|---|---|
| auto_unwrap | U: установить origin и callable scope; сравнить с native UV и Magic UV до включения |
| blender_ai_bridge | U: получить реальные HTTP source/discovery/auth контракты; не считать дублем MCP по имени |
| quad_remesher | O/J: внешний engine, лицензия, subprocess/output scope; не объявлять идеальной retopo для деформации |
| lab_blender_org/mcp | Осиротевшая копия по манифесту; не редактировать и не удалять |
| mixamo_rig | O/U: mapping и rig assumptions; не применять к существующему ARP автоматически |
| node_arrange | O: layout-only после graph invariant test |
| paint_system | O/J/U: изучить stack ownership/images; не включать одновременно с другой системой слоёв без тестов |
| ucupaint | O/J: layer/mask/channel graph; read inspect сначала; candidate bake с явным output namespace |
| unity_rig | O/U: provider-specific rig/export mapping; не «универсальный rig» |
| univ | O/U: UV toolkit; определить пакет, overlap с Magic UV/TexTools; один provider за раз |
| hydra_storm | Render backend optional, не MVP dependency |
| ui_translate | UI/admin only; не core scene capability |
| viewport_vr_preview | UI/device/session optional; не MVP dependency |

У UCUPaint повторное запекание такого же типа по умолчанию перезаписывает уже запечённые данные; документация описывает отключение Overwrite и Rebake All [S17]. Это обоснование отдельного policy effect `image_write`, а не причина вообще запрещать аддон.

## 8. Исторический конфиг 4.3 — требует повторной квалификации

Повторяющиеся Anime Hair Maker, ShapeKeyWrap-main, TexTools, material-combiner, Quad Remesher, RetopoFlow4, draw_xray.py и Old Modifier Menu считать историческими копиями/алиасами, не вторыми активными экземплярами. `io_mesh_3mf` не объединять молча с ThreeMF_io.

| Дополнительная историческая запись | Возможная роль | До допуска |
|---|---|---|
| HumGen3D | generator assets/body | лицензии assets, scripts, declared dimensions/identity; не заменять базу Нэйри |
| SimplyClothStudio | cloth simulation | cache isolation, collision, bake budget/cancel; qualified engine version |
| HOps / Hard Ops 9 | hard-surface toolkit | exact module/license, O/M split; не переносить старый конфиг |
| GamiFlow | game asset organization/export | naming/LOD/high-low links, export diff и file scope |
| Tissue | procedural topology | generator inputs, evaluated output, complexity budget |
| 3D Print Toolbox | geometry diagnostics | checks отдельно от repair; не навязывать watertight открытым ресницам [S18] |
| ShapeKeySwapper | key workflow | exact source; destructive rename/replace restrictions |
| Cats Blender Plugin unofficial | avatar cleanup/conversion | fork identity, rig/shape-key deletion risks, не запускать global optimize |
| MeshDataTransfer | transfer attributes | соответствие source/target, data layers and mappings, deformation verification |
| QRemeshify | remesh | engine/version, topology/rig incompatibility, preserve original |
| io_mesh_3mf | historical import/export | установить alias или иной пакет, unit round-trip |

Конфиги 4.4/4.2 описаны пустыми; новых capabilities из их наличия не выводить.

## 9. Потенциально полезные решения — без обязательной установки

| Кандидат | Какая потребность Bridge | Что изучено / граница |
|---|---|---|
| UVPackmaster 4 | Предсказуемый pack UV в production-провайдере | Есть scripting docs, требуется установленный engine, проверяется engine_retcode; не достаточно operator FINISHED [S19]. Квалифицировать после native UV, не покупать автоматически |
| Easy Weight (Blender Studio) | Weight-island diagnostics, помощь с весами одежды | Есть Weight Islands и отдельные операции нормализации/transfer [S20]. Наблюдение отделить от auto-clean и force-apply; кандидат P2 |
| Blender Studio Asset Pipeline | Владение частями ассета и controlled merge | Task Layers/Ownership полезны как reference design; документация не поддерживает multiple objects sharing same object data [S21]. Не ставить вместо core, не считать универсальной транзакционной системой |
| 3D Print Toolbox | Явные geometry checks | Уже есть в старом конфиге: это requalification, не новая находка; repair только отдельной операцией [S18] |

Не добавляем десятки случайных utilities. Для каждой новой зависимости нужен конкретный unmet requirement, сравнение с native Blender/уже установленными инструментами, license/maintenance review и собственный qualification fixture. Geometry Nodes — нативная область provider, а не причина установить новый аддон.

## 10. Очередь интеграции

**A:** native read/transform candidate → camera/inspector → Rig Studio read adapter → одна LoopTools/Magic UV операция. Это проверяет весь pipeline без коммерческого и GPU-генеративного узла.

**B:** ShapeKeyWrap/VertexGroup transfer (без cleanup bones), RF helper operation, ARP/Faceit read and controlled check. Уже здесь требуются rig/shape key protections.

**C:** UCUPaint/TexTools bake, StableGen external generation, PaintBridgeKrita, Tripo import, external remesh. Требуют jobs/resources/files/network consent.

**D:** modal retopology sessions, cloth, character wardrobe, export pipelines. Требуют воспроизводимого GUI/candidate lifecycle и качественной pose/geometry приёмки.

## Первичные источники, проверенные 2026-11-04

[S01] https://docs.blender.org/api/main/info_gotchas_threading.html
[S02] https://docs.blender.org/api/current/info_gotchas_operators.html
[S03] https://extensions.blender.org/add-ons/edgeflow/
[S04] https://extensions.blender.org/add-ons/polyquilt-fork/
[S05] https://extensions.blender.org/add-ons/looptools/
[S06] https://extensions.blender.org/add-ons/magic-uv/
[S07] https://docs.nd.hugemenace.co/ и https://github.com/hugemenace/nd
[S08] https://extensions.blender.org/add-ons/vertex-group-assistant/
[S09] https://www.lucky3d.fr/auto-rig-pro/doc/ge_export_doc.html
[S10] https://faceit-doc.readthedocs.io/en/latest/setup/
[S11] https://docs.retopoflow.com/v4/changelist.html
[S11b] https://docs.retopoflow.com/v4/operators.html
[S11c] https://docs.retopoflow.com/v4/general.html
[S12] https://madcanvas.itch.io/paintbridge-ps и https://superhivemarket.com/products/paintbridge-krita/docs
[S13] https://www.tripo3d.ai/integrations/blender и https://developers.tripo3d.ai/en/docs/plugins
[S14] https://github.com/MykytaPetrenko/ShapeKeyWrap и https://squeezypixels.gumroad.com/l/shapekeywrap
[S15] https://github.com/franMarz/TexTools-Blender
[S16] https://github.com/sakalond/StableGen/wiki/ и https://github.com/sakalond/StableGen/wiki/Troubleshooting
[S17] https://ucupumar.github.io/ucupaint-wiki/bake_as_entity/
[S18] https://extensions.blender.org/add-ons/print3d-toolbox/
[S19] https://uvpackmaster.com/doc4/blender/latest/48-other-topics/3-running-from-script/
[S20] https://studio.blender.org/tools/addons/easy_weight
[S21] https://studio.blender.org/tools/addons/asset_pipeline

Совместимость «4.2+»/«5.x» на странице означает заявление upstream, не наш успешный smoke на пользовательской версии. Документация может иметь рассинхронизированный поисковый/HTML кэш; authoritative installed fingerprint и конкретный test run обязательны. Публикация страницы или исходников не разрешает автоматически републикацию коммерческих ассетов/генеративных датасетов.
