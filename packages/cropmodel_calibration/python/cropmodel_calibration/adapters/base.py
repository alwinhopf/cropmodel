"""Shared contract for model adapters."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

SIMULATED_SCHEMA = [
    "exp_id", "treatment", "variable", "kind", "date", "value", "unit",
]


def empty_simulated() -> pd.DataFrame:
    return pd.DataFrame({column: pd.Series(dtype="object") for column in SIMULATED_SCHEMA})


@dataclass
class AdapterSetup:
    model: dict[str, Any]
    executable: Path
    observations: Any
    experiments: list[str]
    units: dict[str, list[int]]
