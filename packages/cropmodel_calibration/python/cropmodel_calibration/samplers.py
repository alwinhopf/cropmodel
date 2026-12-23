"""Design-of-experiment samplers over a :class:`ParameterSpace`.

Backed by ``scipy.stats.qmc`` (no extra dependency): Latin-Hypercube and Sobol
low-discrepancy sequences, plain Monte-Carlo, and a coarse grid. Each returns a
``pandas.DataFrame`` of samples in native parameter units, one column per param.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
try:
    from scipy.stats import qmc
except ImportError:
    qmc = None

from .spaces import ParameterSpace


def _grid_unit(n: int, d: int) -> np.ndarray:
    """At most ``n`` grid points that cover the whole box.

    Uses the largest complete factorial that fits (every axis gets the same number
    of levels, then the first axes one more while it still fits), so fewer than
    ``n`` rows can be returned. When even two levels per axis do not fit, ``n``
    corners of the box are used, each followed by its opposite corner so that every
    parameter reaches both bounds. Truncating a larger factorial
    would instead leave the first parameters stuck at their lower bound.
    """
    levels = [1] * d
    grown = True
    while grown:
        grown = False
        for axis in range(d):
            trial = levels[:axis] + [levels[axis] + 1] + levels[axis + 1:]
            if math.prod(trial) <= n:
                levels, grown = trial, True
            else:
                break
    if min(levels) >= 2:
        total = math.prod(levels)
        index = range(total)
    else:
        levels = [2] * d
        half = 2 ** (d - 1)
        stride = max(1, int(half * 0.6180339887498949))
        while math.gcd(stride, half) != 1:
            stride += 1
        index = [(k // 2 * stride) % half for k in range(n)]
        index = [2 * half - 1 - i if k % 2 else i for k, i in enumerate(index)]
    unit = np.empty((len(index), d))
    for row, value in enumerate(index):
        for axis in range(d - 1, -1, -1):
            value, digit = divmod(value, levels[axis])
            unit[row, axis] = digit / (levels[axis] - 1)
    return unit


def sample(space: ParameterSpace, n: int, engine: str = "lhs",
           seed: int = 42, include_start: bool = True) -> pd.DataFrame:
    """Draw ``n`` parameter sets from ``space`` using the chosen design engine.

    engine: ``lhs`` | ``sobol`` | ``montecarlo`` | ``grid``. When
    ``include_start`` the configured start point is prepended as the first row
    (so a calibration always evaluates the prior/default).
    """
    d = space.ndim
    rng = np.random.default_rng(seed)
    engine = engine.lower()

    if engine == "lhs":
        if qmc is not None:
            unit = qmc.LatinHypercube(d=d, seed=seed).random(n)
        else:
            unit = np.zeros((n, d))
            for i in range(d):
                unit[:, i] = (rng.permutation(n) + rng.random(n)) / n
    elif engine == "sobol":
        if qmc is not None:
            unit = qmc.Sobol(d=d, scramble=True, seed=seed).random(n)
        else:
            unit = rng.random((n, d))
    elif engine == "montecarlo":
        unit = rng.random((n, d))
    elif engine == "grid":
        unit = _grid_unit(n, d)
    else:
        raise ValueError(f"unknown sampler engine: {engine}")

    scaled = space.low + unit * (space.high - space.low)
    df = pd.DataFrame(scaled, columns=space.names)

    if include_start:
        start_row = pd.DataFrame([space.start], columns=space.names)
        df = pd.concat([start_row, df], ignore_index=True)
    return df
