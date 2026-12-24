"""Shared contract with testthat/test_missing_simulation.R: failed DSSAT outputs."""
import json
import math
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from cropmodel_calibration import objective as obj

SHARED = json.loads((Path(__file__).parent / "fixtures/missing_simulation_cases.json").read_text())
OBSERVATION_COLUMNS = ["exp_id", "treatment", "variable", "kind", "date", "value", "sigma", "weight"]


def _score(case, policy):
    plantgro = pd.DataFrame(case["plantgro"])
    if not plantgro.empty:
        plantgro["date"] = pd.to_datetime(plantgro["date"])
    observations = pd.DataFrame(case["observations"], columns=OBSERVATION_COLUMNS)
    observations["exp_id"], observations["weight"] = "E1", 1.0
    observations["date"] = pd.to_datetime(observations["date"])
    results = {"E1": SimpleNamespace(evaluate=pd.DataFrame(case["evaluate"]), plantgro=plantgro)}
    cfg = {"engine": SHARED["engine"], "objective": {
        "weighting": "unified", "weights": {}, "error_model": SHARED["error_model"],
        "missing_simulation_policy": policy}}
    return obj.score(results, observations, cfg)


@pytest.mark.parametrize("case", SHARED["cases"], ids=lambda case: case["name"])
def test_missing_simulations_are_flagged_penalized_and_kept_out_of_metrics(case):
    expected = SHARED["expected"]
    result = _score(case, "penalize")
    rows = result.residuals.sort_values("treatment")
    assert rows["missing_simulation"].tolist() == expected["missing_simulation"]
    assert rows["sim"].tolist() == expected["sim"]
    assert result.score == pytest.approx(expected["penalize_score"])
    (metrics,) = result.per_var.values()
    assert {key: metrics[key] for key in ("RMSE", "n", "n_missing")} == {
        key: expected[key] for key in ("RMSE", "n", "n_missing")}


@pytest.mark.parametrize("case", SHARED["cases"], ids=lambda case: case["name"])
@pytest.mark.parametrize("policy", ["reject", "Reject"])
def test_missing_simulations_can_reject_a_candidate(case, policy):
    result = _score(case, policy)
    assert result.score == math.inf and result.loglik == -math.inf
