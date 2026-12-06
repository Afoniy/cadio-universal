# CADio Universal — инженерная эволюция

## База и правила изменений

- Репозиторий: `Afoniy/cadio-universal`
- Базовый commit: `6b508da407385697ac429230216be907d20bfdab`
- Целевая совместимость: существующий CADio Universal v0.5.1 и NextGen foundation.
- Legacy Universal остаётся основной точкой входа и использует общий GeometryValidationPipeline для допуска каждого кандидата. NextGen остаётся opt-in до завершения отдельной parity-проверки.
- Ни одна приблизительная проверка не должна превращаться в строгий `passed`.

## Статус данного пакета

| Этап | Статус | Результат |
|---|---|---|
| GeometryValidationPipeline | Интегрирован в Legacy Universal | B-Rep/solid/volume/AABB, objective/clearance coverage, candidate admission и независимая проверка сохранённого best.py |
| 3D Wall Thickness | Экспериментальный прототип | Mesh BVH + inward-normal first-hit rays; аналитические synthetic fixtures |
| NextGen Integration | Реализован opt-in bridge | `ValidationAwareEvaluator`; legacy path не изменён |
| Новые CAD-адаптеры | Не реализовано | Подготовить feature contracts и тестовые эталоны |
| Pareto multi-objective | Не реализовано | Отдельный Pareto archive/optimizer; не смешивать скалярную weighted sum с Pareto-front |
| FEA / FEA-driven | Не реализовано | Нужны проверенные Gmsh/CalculiX executable, материалы, BC, mesh convergence |

## 1. GeometryValidationPipeline

`cadio.validation` предоставляет общие модели и проверки. В Legacy Universal слой вызывается в цикле оценки кандидатов; модуль не выполняет геометрические операции при импорте. NextGen использует opt-in `ValidationAwareEvaluator`.

### Статусы

- `passed`: все включённые проверки завершились, данные полны, нарушений не обнаружено.
- `failed`: обнаружено конкретное нарушение хотя бы одной проверки.
- `inconclusive`: данных недостаточно, проверка упала с исключением, топология/сэмплирование не обеспечивают нужное покрытие.

Агрегация: `failed` имеет приоритет; далее `inconclusive`; `passed` возможен только когда все проверки успешно завершены.

### Набор проверок

- `brep_integrity_check`: `Shape.isValid()` и ожидаемое количество solids.
- `volume_preservation_check`: относительное изменение объёма.
- `bbox_preservation_check`: шесть экстремумов bounding box. Это **не** сравнение внешней поверхности.
- `sampled_clearance_check`: требует список per-station значений и ожидаемое число выборок. Старый скаляр `min_clearance` не содержит coverage и поэтому даёт `inconclusive`.

Пример:

```python
from cadio.validation import make_basic_cadquery_pipeline

pipeline = make_basic_cadquery_pipeline(
    expected_solids=1,
    baseline_shape=baseline_shape,
    preserve_volume=True,
    max_relative_volume_change=5e-4,
    preserve_bbox=True,
    max_bbox_delta_mm=0.05,
    minimum_sampled_clearance_mm=2.0,
    expected_clearance_samples=21,
    require_3d_thickness=True,
)

report = pipeline.run({
    "shape": candidate_shape,
    # Важно передать все 21 значения, а не только минимум.
    "clearance_samples_mm": all_clearance_values,
    # ThicknessReport из analyze_cadquery_shape(candidate_shape, ...).
    "thickness_report": thickness_report,
}, metadata={"feature_adapter": "universal_cut", "source_commit": "9366f15"})

if report.status.value != "passed":
    # failed и inconclusive не должны становиться допустимыми engineering candidates.
    raise ValueError(report.to_dict())
```

Legacy Universal теперь использует `_section_measure_detailed()` и хранит каждую objective/clearance station с fraction, статусом измерения и coverage (`requested/evaluated/missing/failed`). `_section_measure()` сохранён как совместимый tuple-wrapper и fail-closed при неполном objective coverage.

### Следующие проверки, до которых ещё не дошли

- Контроль вложенности контуров на полном wire, пересечений и касаний.
- Полная проверка самопересечений, касаний и вложенности контуров на уровне исходных wire/face.
- Сравнение наружной поверхности/оболочки по адаптивной сетке, а не только AABB.
- Сохранение числа и связности solids, shell, faces и локальных feature regions.
- Регрессионные тесты, где AABB сохраняется, а локальный выступ/выемка меняет поверхность.

## 2. 3D Wall Thickness — пределы прототипа

`analyze_cadquery_shape()` вызывает CadQuery `Shape.tessellate(linear_tolerance, angular_tolerance)`, затем:
1. проверяет замкнутую и согласованно ориентированную треугольную сетку;
2. строит BVH над треугольниками;
3. выбирает детерминированные центры треугольников;
4. пускает луч по внутренней нормали к первой противоположной поверхности;
5. агрегирует minimum / P10 / median / maximum и число miss rays.

CadQuery документирует `Shape.tessellate()` как преобразование shape в triangle mesh с linear deflection и angular tolerance: [CadQuery Class Reference](https://cadquery.readthedocs.io/en/latest/classreference.html). Тесселяция аппроксимирует исходный B-Rep; результат зависит от точности сетки.

**Защита от false-safe:** если выборки не обнаружили дефект, отчёт остаётся `inconclusive`. Почему: конечный набор лучей по центрам треугольников не доказывает отсутствие ещё более тонкого локального участка между лучами. Обнаруженный участок ниже порога даёт `failed`.

Пример:

```python
from cadio.validation import ThicknessOptions, analyze_cadquery_shape

thickness = analyze_cadquery_shape(
    candidate_shape,
    options=ThicknessOptions(
        max_samples=4096,
        mesh_deflection_mm=0.05,
        angular_tolerance_rad=0.10,
        minimum_wall_mm=2.0,
    ),
)

print(thickness.to_dict())
if thickness.status.value == "failed":
    raise ValueError("Найдена выборка стенки ниже заданного предела")
# inconclusive нельзя показывать пользователю как «стенка прошла».
```

### Ограничения прототипа

- Нужна одна валидная closed solid; open shells и non-manifold mesh дают `inconclusive`.
- Направление внутренних лучей опирается на согласованную ориентацию поверхности OpenCascade.
- Sampling — центры треугольников, а не адаптивная оценка кривизны/feature boundaries.
- Mesh deflection влияет на погрешность; не добавлена формальная оценка верхней границы этой погрешности.
- Луч первого попадания измеряет локальную толщину по нормали, но на сложных многосвязных/переплетающихся областях может найти не ту инженерную пару поверхностей.
- Минимальное найденное значение — sampled minimum, не математический глобальный minimum.

### Обязательная следующая валидация на CadQuery

На локальном окружении нужно проверить реальные B-Rep эталоны:
- сплошной блок;
- hollow box с известными стенками (2.0 мм и 0.5 мм);
- hollow cylinder;
- коробка с переменной толщиной;
- скруглённая стенка;
- локальный тонкий участок меньше шага mesh;
- составная геометрия, несколько оболочек и крайние масштабы;
- варианты, где луч уходит без попадания.

Отдельно сохранить `false-safe regression`: аналитическая толщина ниже threshold не должна приводить к `passed`.

## 3. NextGen Integration

`ValidationAwareEvaluator` — opt-in декоратор для текущего evaluator:
```python
from cadio.validation import ValidationAwareEvaluator

validated_evaluator = ValidationAwareEvaluator(
    evaluator=existing_cadquery_evaluator,
    report_factory=make_validation_report,
    reject_inconclusive=True,
)
```

`report_factory(design, evaluation)` должен построить/получить именно candidate shape и сформировать `ValidationReport`. В строгом режиме `failed` и `inconclusive` выставляют `Evaluation.valid=False`.

Legacy Universal, API и UI теперь используют отчёт Validation Pipeline. NextGen остаётся opt-in: его evaluator сообщает `geometry_validation=not_run`, пока новый pipeline не подключён через `ValidationAwareEvaluator`. Дифференциальный parity harness Legacy/NextGen остаётся отдельной будущей задачей до глобального переключения.

## 4. Новые CAD-адаптеры

Рекомендуемый порядок:
1. Размеры/толщина существующей стенки — сначала скалярные offset/face-thickness параметры с ясным доменом.
2. Выдавливания — длина, направление, draft; проверка самопересечений и solid count.
3. Карманы и вырезы — глубина, габариты, позиция; сохранение минимальных перемычек и расстояний.
4. Рёбра жёсткости — высота, толщина, шаг, радиус у основания; контроль локального пересечения/связности.
5. Скругления и фаски — радиусы, edge selection, локальный fallback при невозможной операции.

Каждый адаптер должен выдавать: feature ID, source span/history ID, параметризацию, границы параметров, изменяемые операции, ожидаемый topology delta, ограничения, признаки неоднозначной распознаваемости. Нельзя менять исходный код по одному совпадению имени метода без контроля AST-span/feature identity.

## 5. Многокритериальная оптимизация

Не считать weighted sum эквивалентом Pareto-поиска. Следующий самостоятельный контракт должен включать:
- вектор метрик и направление каждого objective;
- жёсткие constraints отдельно от целей;
- feasibility-first dominance;
- архив недоминируемых кандидатов;
- дедупликацию по design и geometry fingerprint;
- критерии разнообразия/ограничение размера архива;
- воспроизводимые seed/history и единицы измерения.

Кандидаты: масса/объём, section inertia, геометрическая stiffness proxy, габариты, минимальная толщина, технологические ограничения. Стресс/прогиб нельзя подставлять геометрическим proxy без отдельной маркировки.

## 6. FEA и FEA-driven Optimization

Только после стабилизации геометрии и feature adapters:
1. Определить единицы, материал (E, nu, rho), нагрузки, опоры и контактные предположения.
2. Gmsh: объёмная сетка, quality metrics, контроль Jacobian/element aspect ratio.
3. CalculiX: линейная статика, displacement, von Mises stress, реакция/равновесие.
4. Mesh convergence минимум на 3 уровнях сходимости и comparison metrics.
5. Аналитические beam/plate тесты до запуска реальных CAD.
6. Ввести FEA result status (solver failed / unconverged / valid).
7. Только затем использовать stress/displacement/mass в constrained optimization.

Solver executable и версия должны фиксироваться в отчёте. Ошибка/несходимость решателя должна быть `inconclusive`/invalid, а не нулевым напряжением. До появления этой цепочки CADio не должен публиковать `safety factor`, fatigue life, buckling margin или compliance certification.

## 7. Известные ограничения текущего репозитория

Ключевые ограничения реализации:
- legacy CadQuery source исполняется через `exec`; AST preflight не является sandbox;
- текущий clearance — sampled section clearance, не глобальная 3D wall thickness;
- AABB preservation не равен полной внешней surface preservation;
- web job orchestration не изолирует долгий/зависший OCCT вызов отдельным killable process;
- часть NextGen ещё зависит от приватных функций legacy модуля;
- installer для construction graph требует отсутствующий `payload` в чистом clone;
- добавлен GitHub Actions workflow для Engineering Validation и regression suites; единой полностью pinned dependency lock-конфигурации по-прежнему нет.


## 8. Интеграция Engineering Validation 0.6.0-alpha2

- Каждый Legacy Universal candidate проходит B-Rep integrity, solid count, volume, six-extrema AABB, objective coverage и clearance coverage проверки до попадания в feasible archive.
- Статус отчёта включает обязательные и диагностические проверки; `candidate_status` определяет допуск. Необязательный `inconclusive` диагностический результат не скрывается, а подтверждённый `failed` не допускает кандидата.
- Сохранённый `best.py` перечитывается и перестраивается независимо. STEP/STL создаются после повторной проверки этой геометрии.
- `validation_initial.json`, `validation_final.json` и `validation_history.jsonl` сохраняют диагностические сведения.
- Mesh/BVH 3D wall-thickness остаётся экспериментальной опциональной диагностикой, не запускается в каждой итерации и не доказывает глобальный minimum thickness.
- FEA, напряжения, прогиб, fatigue и safety-factor расчёты не реализованы.

Подробный контракт и команды запуска тестов приведены в [`CADIO_VALIDATION_INTEGRATION_RU.md`](CADIO_VALIDATION_INTEGRATION_RU.md).
