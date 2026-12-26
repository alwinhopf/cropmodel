"""Tests for combining completed calibration runs."""
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from cropmodel_calibration import orchestrator
from cropmodel_calibration.config import load_config
from cropmodel_calibration.objective import ObjectiveResult
from cropmodel_calibration.spaces import ParameterSpace

REPO = Path(__file__).resolve().parents[1]
HEMP_CFG = REPO / "config_hemp.yaml"


def test_combine_runs_synthetic(tmp_path):
    dir1 = tmp_path / "run1"
    dir2 = tmp_path / "run2"
    dir1.mkdir()
    dir2.mkdir()

    # design1
    design1 = pd.DataFrame({
        "sample_id": [0, 1],
        "CSDL": [13.0, 14.0],
        "PPSEN": [0.5, 0.6],
        "score": [1.5, 2.5],
        "loglik": [-1.5, -2.5],
        "n_obs": [10, 10],
        "weight": [0.73, 0.27]
    })
    design1.to_csv(dir1 / "design.csv", index=False)

    # design2 (one duplicate, one new best sample)
    design2 = pd.DataFrame({
        "sample_id": [0, 1],
        "CSDL": [14.0, 15.0],
        "PPSEN": [0.6, 0.7],
        "score": [2.5, 0.5],
        "loglik": [-2.5, -0.5],
        "n_obs": [10, 10],
        "weight": [0.12, 0.88]
    })
    design2.to_csv(dir2 / "design.csv", index=False)

    cfg = load_config(HEMP_CFG)
    # Simplify parameter configuration for testing
    cfg["parameters"] = {
        "genetic_cultivar": {
            "CSDL":  { "active": True,  "role": "obligatory", "min": 12.0, "max": 16.0, "start": 12.80 },
            "PPSEN": { "active": True,  "role": "obligatory", "min": 0.20, "max": 1.00, "start": 0.90 }
        }
    }
    cfg["experiments"] = ["YUKU2101"]

    mock_best = ObjectiveResult(score=0.5, loglik=-0.5, residuals=pd.DataFrame(), per_var={}, per_exp_var=pd.DataFrame())

    with patch("cropmodel_calibration.orchestrator._score_theta", return_value=mock_best):
        with patch("cropmodel_calibration.orchestrator._setup") as mock_setup:
            space = ParameterSpace.from_config(cfg)
            mock_setup.return_value = (space, {}, Path("."), [], Path("."), None, ["YUKU2101"], {"YUKU2101": []})

            res = orchestrator.combine_runs(cfg, [dir1, dir2])

            assert res.best_theta == {"CSDL": 15.0, "PPSEN": 0.7}
            # Combined length should be 3 (1 duplicate removed)
            assert len(res.design) == 3
            assert list(res.design["sample_id"]) == [0, 1, 2]
            assert res.best.score == 0.5


START = {"CSDL": 12.8, "PPSEN": 0.9}


def _start_cfg():
    cfg = load_config(HEMP_CFG)
    cfg["parameters"] = {"genetic_cultivar": {
        "CSDL": {"active": True, "role": "obligatory", "min": 12.0, "max": 16.0, "start": START["CSDL"]},
        "PPSEN": {"active": True, "role": "obligatory", "min": 0.20, "max": 1.00, "start": START["PPSEN"]}}}
    cfg["experiments"] = ["YUKU2101"]
    cfg["method"]["sample"]["include_start"] = True
    return cfg


def _evaluated(*thetas):
    """A scored design in which earlier rows fit better."""
    d = pd.DataFrame(thetas, columns=["CSDL", "PPSEN"])
    return d.assign(sample_id=d.index, score=d.index + 0.4, loglik=-(d.index + 0.4), n_obs=10)


def _patched(cfg, evaluated=None):
    space = ParameterSpace.from_config(cfg)
    best = ObjectiveResult(score=0.4, loglik=-0.4, residuals=pd.DataFrame(), per_var={}, per_exp_var=pd.DataFrame())
    return patch.multiple(
        orchestrator, _score_theta=lambda *a, **k: best, _warn_unmatched=lambda *a: None,
        _setup=lambda c: (space, {}, Path("."), [], Path("."), None, ["YUKU2101"], {"YUKU2101": []}),
        evaluate_design=lambda *a, **k: (evaluated, {i: best for i in range(10)}, (space, None, ["YUKU2101"])))


@pytest.mark.parametrize("order", [("first", "second"), ("second", "first")])
def test_combined_chunks_keep_the_start_point_out_of_the_posterior(tmp_path, order):
    for name, design in (("first", _evaluated((12.8, 0.9), (14.0, 0.6))), ("second", _evaluated((15.0, 0.7), (13.0, 0.5)))):
        (tmp_path / name).mkdir()
        design.assign(weight=0.5).to_csv(tmp_path / name / "design.csv", index=False)
    cfg = _start_cfg()
    with _patched(cfg):
        design = orchestrator.combine_runs(cfg, [tmp_path / name for name in order]).design
        assert list(design.columns) == ["CSDL", "PPSEN", "sample_id", "score", "loglik", "n_obs", "weight"]
        at_start = design["CSDL"].eq(12.8)
        assert at_start.sum() == 1 and design.loc[at_start, "weight"].item() == 0
        assert (design.loc[~at_start, "weight"] > 0).all() and design["weight"].sum() == pytest.approx(1)
        cfg["method"]["sample"]["include_start"] = False      # then every row is a draw
        assert (orchestrator.combine_runs(cfg, [tmp_path / name for name in order]).design["weight"] > 0).all()


def test_fixed_design_excludes_only_a_prepended_start_point():
    cfg = _start_cfg()
    samples = pd.DataFrame([START])
    with _patched(cfg, _evaluated((12.8, 0.9), (14.0, 0.6))):
        result = orchestrator.calibrate_fixed_design(cfg, samples, progress=False)
        assert result.design["weight"].tolist() == [0, 1] and result.best_theta == START
    with _patched(cfg, _evaluated((12.0, 0.9), (12.8, 0.9), (13.6, 0.9))):      # a hand-made grid
        assert (orchestrator.calibrate_fixed_design(cfg, samples, progress=False).design["weight"] > 0).all()
