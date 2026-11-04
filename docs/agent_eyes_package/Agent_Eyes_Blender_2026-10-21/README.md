# Глаза для агентов в Blender и других инструментах

Полный комплект исследования и проектных материалов. **Основной документ — [Agent_Eyes_Research_RU.md](Agent_Eyes_Research_RU.md).**

Дата исследования: **21 октября 2026 года**. Статус: исследование первоисточников и проект интеграции. Локальная реализация и испытания Blender/GPU в рамках этой работы не выполнялись.

## Как открыть

1. Распакуйте ZIP целиком.
2. Откройте [основной Markdown](Agent_Eyes_Research_RU.md) в редакторе с предпросмотром Markdown, например VS Code, Obsidian или Typora.
3. Оставьте `assets/`, `docs/` и `specs/` рядом с документом: локальные изображения и переходы используют относительные пути.

Все картинки уже в архиве. Основной текст, таблицы, источники и схемы читаются без Mermaid и без загрузки изображений из интернета. В отдельном MD-файле полный текст и источники доступны сами по себе; для локальных иллюстраций нужен распакованный комплект.

## Документы

| Что открыть | Для чего |
| --- | --- |
| [Agent_Eyes_Research_RU.md](Agent_Eyes_Research_RU.md) | Полное исследование: 18 разделов, три приложения, 58 источников, пять схем и исходный коллаж |
| [Agent_Eyes_Research_2026-10-21.pdf](Agent_Eyes_Research_2026-10-21.pdf) | Ранее подготовленная версия на 24 страницах |
| [docs/COMPONENTS_RU.md](docs/COMPONENTS_RU.md) | 18 компонентов и 3 интеграции: роль, условия кода/весов, ограничения и источники |
| [docs/TOOLS_RU.md](docs/TOOLS_RU.md) | Предлагаемые 12 инструментов наблюдения и проверки |
| [docs/IMPLEMENTATION_RU.md](docs/IMPLEMENTATION_RU.md) | Шесть этапов реализации с критериями перехода |
| [docs/ACCEPTANCE_RU.md](docs/ACCEPTANCE_RU.md) | 24 приёмочных сценария; все пока `not_run` |
| [assets/README.md](assets/README.md) | Описание иллюстраций и ссылки на PNG/SVG |

## Данные и спецификации

| Файл | Содержимое |
| --- | --- |
| [sources.json](sources.json) | Реестр 58 первоисточников и границ подтверждения |
| [components.json](components.json) | Компоненты, лицензии кода и весов, рекомендации, состояние проверки |
| [implementation_plan.json](implementation_plan.json) | План этапов P0–P5 |
| [specs/observation.schema.json](specs/observation.schema.json) | Проект схемы наблюдения |
| [specs/example_native_observation.json](specs/example_native_observation.json) | Учебный пример нативного наблюдения |
| [specs/example_reference_observation.json](specs/example_reference_observation.json) | Учебный пример оценок внешнего референса |
| [specs/tools_contract.json](specs/tools_contract.json) | Полный контракт 12 инструментов |
| [specs/evaluation_cases.json](specs/evaluation_cases.json) | Полные 24 сценария приёмки |

Примеры имеют статус `synthetic_fixture`; ссылки `fixture://` обозначают условные ресурсы. Предложенные инструменты пока не реализованы. Числа скорости и памяти в источниках не являются измерениями на машине пользователя.

## Сохранённые материалы предыдущей редакции

[Исходный текст](Agent_Eyes_Research_RU.txt), [текстовый реестр источников](Sources_RU.txt), [прежнее описание пакета](README_RU.txt) и [прежняя запись проверки](Artifact_Validation_RU.txt) сохранены без изменения. Текущий состав и навигация описаны в этом `README.md`; результаты проверки нового формата — в [VALIDATION.md](VALIDATION.md).

PDF сохранён без изменения. Markdown дополнен локальными схемами, оглавлением и переходами; ссылки и форматы таблиц приведены к обычному GitHub-flavored Markdown. В разделе 11 уточнено, что `derived` обозначает происхождение вычисленного результата, а `synthetic_fixture` хранится отдельно в `data_status`.
