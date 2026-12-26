"""Set the initial soil water of a FileX from the soil profile actually used.

A FileX template carries volumetric water contents (SH2O) written for one soil.
Reused on another soil they may lie below its wilting point or above its drained
limit. ``set_initial_soil_water`` rewrites them as a fraction of that soil's
available water: ``SLLL + fraction * (SDUL - SLLL)``.

Twin of ``r_scripts/initial_soil_water.R``; keep both in step.
"""
from __future__ import annotations


def _column(line: str, header: str, name: str) -> float:
    """Value under a right-aligned, six-character DSSAT column."""
    end = header.index(name) + len(name)
    return float(line[end - 6:end])


def read_water_limits(sol_path) -> list[tuple[float, float, float]]:
    """``(bottom depth, SLLL, SDUL)`` for each layer of the first profile."""
    with open(sol_path, encoding="utf-8", errors="replace") as handle:
        lines = handle.read().splitlines()
    start = next((i for i, line in enumerate(lines)
                  if line.startswith("@") and "SLB" in line and "SLLL" in line), None)
    if start is None:
        raise ValueError(f"No soil water limits in {sol_path}")
    layers = []
    for line in lines[start + 1:]:
        if not line.strip() or line[0] in "@*":
            break
        if line[0] == "!":
            continue
        layers.append(tuple(_column(line, lines[start], name) for name in ("SLB", "SLLL", "SDUL")))
    if not layers or any(not 0 <= low < high for _, low, high in layers):
        raise ValueError(f"Invalid SLLL/SDUL in {sol_path}")
    return layers


def limits_between(layers, top: float, bottom: float) -> tuple[float, float]:
    """Depth-weighted SLLL and SDUL; the deepest layer extends downwards."""
    total = low_sum = high_sum = 0.0
    upper = 0.0
    for index, (depth, low, high) in enumerate(layers):
        lower = float("inf") if index == len(layers) - 1 else depth
        thickness = min(bottom, lower) - max(top, upper)
        if thickness > 0:
            total += thickness
            low_sum += thickness * low
            high_sum += thickness * high
        upper = depth
    return low_sum / total, high_sum / total


def _water_rows(lines):
    """Yield ``(index, level number, header, top, bottom)`` for each SH2O row."""
    header, level, top = None, None, 0.0
    for index, line in enumerate(lines):
        if line[:1] in ("@", "*"):
            header = line if line.startswith("@C") and "ICBL" in line and "SH2O" in line else None
            level = None
        elif header and line[:2].strip().isdigit():
            if int(line[:2]) != level:
                level, top = int(line[:2]), 0.0
            bottom = _column(line, header, "ICBL")
            if bottom > top:
                yield index, level, header, top, bottom
                top = bottom


def _fractions(fraction) -> list[float]:
    values = [float(v) for v in (fraction if isinstance(fraction, (list, tuple)) else [fraction])]
    if not values or any(not 0 <= v <= 1 for v in values):
        raise ValueError("initial_soil_water_fraction must lie between 0 and 1")
    return values


def set_initial_soil_water(content: str, sol_path, fraction) -> str:
    """Rewrite every SH2O value. ``fraction`` is one number, or one per level."""
    values = _fractions(fraction)
    layers = read_water_limits(sol_path)
    lines = content.splitlines(keepends=True)
    for index, level, header, top, bottom in list(_water_rows(lines)):
        if len(values) > 1 and level > len(values):
            raise ValueError(f"No initial_soil_water_fraction for level {level}")
        low, high = limits_between(layers, top, bottom)
        water = low + values[level - 1 if len(values) > 1 else 0] * (high - low)
        end = header.index("SH2O") + 4
        lines[index] = lines[index][:end - 6] + f"{water:6.3f}" + lines[index][end:]
    return "".join(lines)


def initial_water_fractions(content: str, sol_path) -> list[float]:
    """Available-water fraction of each initial-condition level on its own soil."""
    layers = read_water_limits(sol_path)
    lines = content.splitlines()
    sums: dict[int, list[float]] = {}
    for index, level, header, top, bottom in _water_rows(lines):
        water = _column(lines[index], header, "SH2O")
        if water < 0:
            continue
        low, high = limits_between(layers, top, bottom)
        entry = sums.setdefault(level, [0.0, 0.0])
        entry[0] += (bottom - top) * (water - low)
        entry[1] += (bottom - top) * (high - low)
    if sorted(sums) != list(range(1, len(sums) + 1)):
        raise ValueError("Initial-condition levels must be numbered 1, 2, ... and hold SH2O values")
    return [min(1.0, max(0.0, sums[k][0] / sums[k][1])) for k in sorted(sums)]
