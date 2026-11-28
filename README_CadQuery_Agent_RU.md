# CadQuery Optimization Agent

Это агентный слой поверх `cadquery_optimizer_advanced.py`. Он не заменяет математическое ядро: он управляет им как инструментом и ведёт CAD-задачу по этапам.

## Что делает агент

1. Загружает указанную CadQuery-модель и проверяет входной файл.
2. Анализирует AST модели и находит поддерживаемые отверстия: `circle`, `rect`, `slot2D`, `ellipse`, `polygon`.
3. Формирует план: целевая ось изгиба, минимальные зазоры, минимальный размер отверстия, сохранение площади, стратегия оптимизатора.
4. Запускает `cadquery_optimizer_advanced.optimize_code()` с ограничениями и несколькими стартами.
5. Повторно проверяет момент инерции, геометрические нарушения, сохранение объёма и наличие STEP/Python/STL-артефактов.
6. Создаёт `agent_report.json` и `agent_trace.json` с этапами выполнения.

Агент детерминированный и работает локально: для его запуска не нужен LLM, API-ключ или интернет. Его можно подключить к LLM как набор инструментов позже, не меняя CAD-ядро.

## Структура файлов

- `cadquery_optimizer_advanced.py` — математическое ядро оптимизации.
- `cadquery_agent.py` — агент-оркестратор, CLI и Python API.
- `cadquery_agent_api.py` — необязательный локальный HTTP API на FastAPI.
- `requirements-agent.txt` — зависимости.

## Установка

Используйте Python-окружение, в котором доступны CadQuery и OpenCascade:

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements-agent.txt
```

Если HTTP API не нужен, достаточно установить:

```bash
pip install cadquery numpy scipy
```

## Запуск агента из командной строки

```bash
python cadquery_agent.py \
  --input model.py \
  --output results \
  --goal "Максимизировать момент инерции Iy" \
  --min-wall 2.5 \
  --b-min 2.0 \
  --steps 250 \
  --restarts 3 \
  --optimizer auto
```

Ось можно также задать явно, она имеет приоритет над текстом цели:

```bash
python cadquery_agent.py --input model.py --bending-axis Y
```

Если в `--goal` явно написано `Iy`, `ось Y` или `по оси Y`, агент выберет Y. Для `Ix`, `ось X` или `по оси X` выберет X. Если ось не указана, используется X.

Агент по умолчанию использует минимальную перемычку 2.0 мм, сохраняет площадь каждого профиля и дополнительно экспортирует STL. Минимальную перемычку можно задать через `--min-wall`; если этот параметр не указан, агент может извлечь числовое значение из фразы цели. Явный `--min-wall` всегда имеет приоритет. Для изменения площади профилей передайте `--no-preserve-area`; чтобы отключить STL — `--no-stl`.

## Использование из Python

```python
from cadquery_agent import AgentRequest, run_agent

result = run_agent(AgentRequest(
    model_path="model.py",
    output_root="results",
    goal="Максимизировать момент инерции Iy",
    min_wall_mm=2.5,
    min_hole_size_mm=2.0,
    preserve_area=True,
    optimizer="auto",
    steps=250,
    restarts=3,
    save_stl=True,
))

if result["status"] != "success":
    raise RuntimeError(result.get("error", {}).get("message", "Agent failed"))

print(result["summary"])
```

## Локальный HTTP API

Поместите доверенные файлы `.py` в каталог `models`, затем выполните:

```bash
export CADQUERY_AGENT_INPUT_DIR=./models
export CADQUERY_AGENT_OUTPUT_DIR=./runs
uvicorn cadquery_agent_api:app --host 127.0.0.1 --port 8000
```

Отправьте запрос:

```bash
curl -X POST http://127.0.0.1:8000/agent/run \
  -H "Content-Type: application/json" \
  -d '{
    "model_file": "model.py",
    "goal": "Максимизировать момент инерции Iy",
    "min_wall_mm": 2.5,
    "min_hole_size_mm": 2.0,
    "preserve_area": true,
    "optimizer": "auto",
    "steps": 250,
    "restarts": 3,
    "save_stl": true
  }'
```

Доступен `GET /health`. API намеренно рассчитан на локальный запуск (`127.0.0.1`); не выставляйте его в публичную сеть без отдельной аутентификации, ограничений нагрузки и изоляции процессов.

## Выходные файлы

Для каждой задачи создаётся отдельная папка `output_root/<task_id>/`:

- `before.step` — исходная геометрия;
- `optimized.step` — оптимизированная геометрия;
- `optimized_model.py` — Python-скрипт с найденными параметрами;
- `optimized.stl` — сетка для просмотра/печати, если включён экспорт;
- `report.json` — подробный отчёт вычислительного ядра;
- `agent_report.json` — итог задачи, план, анализ, проверки и ссылки на артефакты;
- `agent_trace.json` — последовательность этапов агента.

## Ограничения модели

Оптимизатор на текущем этапе поддерживает профили, заданные непосредственно в цепочке `cut()`/`cutThruAll()`/`cutBlind()` и имеющие явный `.center(x, y)` с числовыми константами. Эскиз должен лежать в XY, расчётное сечение — Z. Модель должна создавать один Solid в переменной `result`, `part` или `model`. Подробные ограничения геометрического ядра см. в `README_CadQuery_Optimizer_RU.md`.

## Безопасность и инженерные ограничения

Входная CadQuery-модель исполняется через Python `exec()`. Python-код может обращаться к файловой системе, сети и другим ресурсам процесса. **Никогда не запускайте непроверенные модели.** Ограничение пути API не является песочницей исполнения.

Агент проверяет геометрические зазоры и момент инерции площади сечения. Это не подтверждает прочность, усталость, устойчивость, технологичность или соответствие стандартам. Для ответственных деталей требуется отдельный расчёт, например FEA, и инженерная проверка.
