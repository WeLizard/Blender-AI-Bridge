# Происхождение

Первый импорт 13.10.2026 взят из собственной реализации
`WeLizard/project_dymok`, каталога `tools/rig_studio` (рабочая версия 0.2.0).
Копия исходного каталога сохранена; дальнейший источник разработки —
https://github.com/WeLizard/Rig-Studio.

Аддон лицензируется GPL-3.0-or-later, как указано в Blender manifest.
Текст GPLv3 находится в `LICENSE`. Модели персонажей, текстуры, коммерческий
Faceit и исходники Blender/Rigify не входят в поставку.

## Исследованные подходы

- Blender/Rigify: профиль и метариг как вход, отдельно генерируемый риг.
- Mixar: https://github.com/Mixar-AI/mixar-app,
  commit `605ebe3406208c3a7a03c661033f756abd49427b` — изучены подходы к управлению
  областями и захвату изображения. В исследованном Mixar найдены `ui_act` и
  `ui_observe`: они опираются на fork-specific C++ события и захват экрана.
  Live observe-act API Rig Studio реализован в 0.2.2 на штатном `bpy` для
  точного View3D region, явных semantic actions и GPUOffScreen PNG.
  Код Mixar, брендинг, ассеты и cloud backend не копировались. Это не обеспечивает
  полной эквивалентности: introspection произвольных кнопок, OS-level input и
  streaming capture не реализуются этим API. Интегрированная GUI-приёмка 0.2.2
  для supported observe-act действий прошла в Blender 5.2.2; Mixar GUI и полная
  UI event simulation не проверялись.
- Puppeteer: https://github.com/Seed3D/Puppeteer — исследование video-guided
  анимации; пока не установлен и не интегрирован.
- MoCapAnything: https://github.com/phongdaot/MocapAnything — исследование
  переноса видео на произвольный скелет; пока не установлен и не интегрирован.

Присутствие проекта в списке не означает проверенную совместимость или качество
результата на наших персонажах. Заимствованный код требует отдельной атрибуции;
изучение подхода само по себе не означает включение кода в аддон.
