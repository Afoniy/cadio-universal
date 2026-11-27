from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
from typing import Any


@dataclass(frozen=True)
class OptimizationTask:
    objective: str = "maximize_Ix"
    bending_axis: str = "X"
    preserve_outer_dimensions: bool = True
    preserve_length: bool = True
    preserve_material: bool = True
    preserve_cavity_count: bool = True
    preserve_individual_cavity_areas: bool = True
    min_wall_mm: float = 2.0
    optimize_vertical_offsets: bool = False
    method: str = "SLSQP"
    source_prompt: str = ""
    defaults_used: list[str] = field(default_factory=list)
    unsupported_requirements: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text, flags=re.IGNORECASE) is not None


def interpret_prompt(prompt: str) -> OptimizationTask:
    """Conservatively translate a constrained engineering brief into CADio's task.

    CADio's first optimization family only supports maximizing Ix/Iy for a
    rectangular beam with rectangular through-voids, fixed outer dimensions,
    fixed length, fixed material volume and fixed individual cavity areas.
    Anything outside that contract is surfaced instead of silently reinterpreted.
    """
    text = (prompt or "").strip()
    low = text.lower().replace("ё", "е")
    defaults: list[str] = []
    unsupported: list[str] = []

    y_axis = _has(r"(?:\bось\s*y\b|\bпо\s+(?:горизонтальной\s+)?оси\s*y\b|относительно\s+(?:горизонтальной\s+)?оси\s*y\b|\bi\s*_?y\b|\baround\s+y\b|\babout\s+y\b)", low)
    x_axis = _has(r"(?:\bось\s*x\b|\bпо\s+(?:горизонтальной\s+)?оси\s*x\b|относительно\s+(?:горизонтальной\s+)?оси\s*x\b|\bi\s*_?x\b|\baround\s+x\b|\babout\s+x\b)", low)
    axis = "Y" if y_axis and not x_axis else "X"
    if not y_axis and not x_axis:
        defaults.append("Ось изгиба X принята по умолчанию; укажи X или Y в задании, если нужна другая ось.")

    # The current objective is maximization only. Do not silently turn a
    # minimization or a different engineering objective into maximize Ix/Iy.
    minimize_inertia = _has(
        r"(?:минимизир\w*|уменьш\w*|сниз\w*|\bminimi[sz]e\b)[^.!?\n]{0,70}(?:момент\w*\s+инерци|изгибн\w*\s+жестк|\bi\s*_?[xy]\b)",
        low,
    )
    other_objective = _has(
        r"(?:минимизир\w*|уменьш\w*|сниз\w*|\bminimi[sz]e\b|максимизир\w*|увелич\w*|\bmaximi[sz]e\b)[^.!?\n]{0,70}(?:массу|масса|вес|напряжен|прогиб|деформац|стоимост|потреблен\w*\s+энерг|\bstress\b|\bdeflection\b|\bweight\b|\bcost\b)",
        low,
    )
    if minimize_inertia:
        unsupported.append("Запрошена минимизация момента инерции/изгибной жёсткости, но текущая задача поддерживает только максимизацию Ix или Iy.")
    if other_objective:
        unsupported.append("Запрошена целевая функция, отличная от максимизации Ix/Iy; она не реализована в текущем ядре CADio.")

    if _has(r"(?:напряжен|\bstress\b|деформац|прогиб|\bdeflection\b|\bbuckling\b|устойчивост|усталост|\bfatigue\b|коэффициент\s+запаса|safety\s+factor)", low):
        unsupported.append(
            "Промпт содержит требование прочности/FEA (напряжения, прогиб, деформация, устойчивость, усталость или коэффициент запаса); "
            "решатель FEA в CADio не подключён, поэтому такое условие нельзя считать проверенным."
        )

    wall = 2.0
    wall_match = re.search(
        r"(?:толщин\w*\s*(?:стенк\w*|перемычк\w*)?|стенк\w*|перемычк\w*|min[ _-]?wall)"
        r"[^\d]{0,45}(\d+(?:[.,]\d+)?)\s*(?:мм|mm)?|"
        r"(\d+(?:[.,]\d+)?)\s*(?:мм|mm)\s*(?:не\s*менее\s*)?(?:минимальн\w*\s*)?(?:толщин\w*\s*)?(?:стенк\w*|перемычк\w*)",
        low,
    )
    if wall_match:
        raw = next((g for g in wall_match.groups() if g), "2")
        wall = float(raw.replace(",", "."))
        if not (0 < wall <= 100):
            unsupported.append("Минимальная толщина стенки должна быть положительной и не превышать 100 мм в текущем интерфейсе.")
    else:
        defaults.append("Минимальная толщина стенки принята равной 2 мм (значение по умолчанию CADio).")

    allows_material_change = _has(
        r"(?:разрешить|допустить|можно)\s+(?:изменять|менять)\s+(?:массу|объем|объём|количество\s+материала)|"
        r"(?:масса|объем|объём|количество\s+материала)\s+(?:может|долж\w*)\s+измен|"
        r"(?:без\s+ограничения|не\s+сохранять)\s+(?:массу|объем|объём|количество\s+материала)",
        low,
    )
    explicitly_preserves_material = _has(
        r"(?:сохран\w*\s+(?:(?:объем|объём|массу|материал|количество\s+материала)|количеств\w*\s+материал)|"
        r"не\s+измен\w*\s+(?:массу|объем|объём|количество\s+материала)|"
        r"неизменн\w*\s+(?:количеств\w*\s+)?материал|"
        r"фиксир\w*\s+(?:объем|объём|материал)|same\s+volume|fixed\s+volume|preserve\s+volume)",
        low,
    )
    preserve_material = not allows_material_change
    if allows_material_change:
        unsupported.append("Запрошено изменение количества материала; CADio 0.4.1 фиксирует площадь каждой полости и общий объём материала.")
    elif not explicitly_preserves_material:
        defaults.append("Количество материала и площадь каждой полости сохраняются по умолчанию CADio.")

    if _has(r"(?:измен\w*|мен\w*|увелич\w*|уменьш\w*|оптимизир\w*)[^.!?\n]{0,60}(?:внешн\w*\s+(?:габарит|контур|размер)|длин\w*\s+(?:детал|балк)|количеств\w*\s+полост|числ\w*\s+полост|ребр\w*\s+жестк|толщин\w*\s+стенк)", low):
        unsupported.append("Задание просит менять внешние габариты, длину, число полостей, рёбра или толщины стенок; текущая параметризация фиксирует эти элементы.")

    offsets = bool(_has(r"(?:вертикальн\w*\s+(?:положен|смещ)|смещ\w*\s+по\s*y|vertical\s+offset)", low))
    if not offsets:
        defaults.append("Вертикальные положения полостей фиксированы; смещения можно включить явным требованием в промпте.")

    if not _has(r"(?:максимизир\w*|увелич\w*|повыс\w*|улучш\w*|\bmaximi[sz]e\b|\bincrease\b|\bimprov\w*\b|изгибн\w*\s+жестк)", low):
        defaults.append("Цель максимизации момента инерции Ix/Iy взята из контракта первого задания CADio.")

    return OptimizationTask(
        objective="maximize_Iy" if axis == "Y" else "maximize_Ix",
        bending_axis=axis,
        preserve_material=preserve_material,
        preserve_individual_cavity_areas=preserve_material,
        min_wall_mm=wall,
        optimize_vertical_offsets=offsets,
        source_prompt=text,
        defaults_used=defaults,
        unsupported_requirements=unsupported,
    )
