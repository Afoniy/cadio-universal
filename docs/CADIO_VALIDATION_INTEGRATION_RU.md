# CADio — интеграция Engineering Validation

## Статусы

`ValidationReport.status` описывает полноту всех проверок, включая диагностические. `ValidationReport.candidate_status` — статус допуска кандидата: все обязательные проверки должны быть `passed`; `failed` диагностической проверки также отклоняет кандидата, а диагностический `inconclusive` не скрывается и не превращается в успех отчёта.

## Legacy Universal

Каждый кандидат перестраивается из исходной параметризованной CadQuery-программы. Дальше выполняются B-Rep, число solids, объём, шесть экстремумов AABB, полнота objective stations и полнота clearance stations. Недостающие станции остаются `None` в диагностике; они не заменяются нулём или бесконечностью. Неполное покрытие обязательной проверки не допускает кандидата.

`_section_measure()` сохраняет исторический tuple-контракт. Внутренний `_section_measure_detailed()` возвращает `SectionMeasurement` со всеми выборками и coverage.

## Финальная модель

После выбора кандидата CADio сохраняет `best.py`, читает его с диска и независимо исполняет. STEP/STL создаются только из этой заново построенной и повторно проверенной B-Rep. Несоответствие объёма, bbox, сечений или clearance приводит к остановке финализации.

## 3D wall thickness

Mesh/BVH/inward-ray анализ остаётся экспериментальной диагностикой, запускаемой только по отдельному запросу и только для финальной модели. Найденная толщина ниже порога — подтверждённое нарушение. Отсутствие найденного нарушения не является глобальным доказательством: конечное mesh sampling возвращает `inconclusive`, когда глобальный минимум не сертифицирован.

## Артефакты

Каждый запуск сохраняет `validation_initial.json`, `validation_final.json` и `validation_history.jsonl` вместе с существующими STEP/STL/Python/CSV/JSON файлами.

## Проверки

Из активного venv:

```powershell
python -m unittest -v tests_engineering.test_validation_integration_upgrade
python -m unittest discover -s tests_engineering -p "test_*.py" -v
python -m unittest -v cadio_test_suite cadlab_test_suite cadio_universal_test_suite tests.test_nextgen_foundation
```

Полный набор Legacy регрессии может занимать несколько минут. Эти команды являются инструкцией запуска, а не утверждением о выполненном здесь CadQuery-тестировании.

## Ограничения

- clearance проверяется дискретно в заданных сечениях и не является глобальным 3D доказательством толщины;
- mesh thickness estimator экспериментальный и не сертифицирует глобальный минимум;
- оптимизируется геометрический section-inertia proxy, а не напряжение/прогиб;
- FEA не выполняется.
