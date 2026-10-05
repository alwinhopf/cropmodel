"""APSIM adapter contract and end-to-end calibration tests.

The fake Models executable exercises the real subprocess, command-file, report
parsing, neutral-objective, cache-directory, and orchestrator paths without an
APSIM installation. A separately marked integration test uses the real binary.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pandas as pd
import pytest


def test_discovers_native_macos_app_layout(tmp_path, monkeypatch):
    from cropmodel_calibration.adapters.apsim import resolve_apsim_executable

    executable = tmp_path / "Models"
    executable.touch()
    monkeypatch.delenv("CROPMODELCAL_APSIM_EXE", raising=False)
    monkeypatch.delenv("APSIM_MODELS_EXE", raising=False)
    monkeypatch.setattr("cropmodel_calibration.adapters.apsim.shutil.which", lambda _: None)
    monkeypatch.setattr(Path, "glob", lambda self, pattern: iter([executable])
                        if pattern == "APSIM*.app/Contents/Resources/bin/Models" else iter([]))
    assert resolve_apsim_executable({}) == executable.resolve()

from cropmodel_calibration.adapters.apsim import (
    APSIMAdapter,
    parse_reports,
    render_commands,
    spawn_and_run_apsim,
)
from cropmodel_calibration.objective import build_residuals, score
from cropmodel_calibration.orchestrator import calibrate_fixed_design, spawn_results_for
from cropmodel_calibration.spawn import SpawnResult


def _parameter_spec():
    return {
        "group": "model_parameter",
        "name": "rate",
        "active": True,
        "min": 1.0,
        "max": 3.0,
        "start": 1.0,
        "apsim_path": "[Mock].Rate",
    }


def _observations():
    return pd.DataFrame([
        {
            "exp_id": "E1", "treatment": 1, "variable": "LAI",
            "kind": "timeseries", "date": pd.Timestamp("2000-01-02"),
            "value": 4.0, "sigma": 0.2, "weight": 1.0,
        },
        {
            "exp_id": "E1", "treatment": 1, "variable": "Yield",
            "kind": "scalar", "date": pd.NaT, "value": 20.0,
            "sigma": 1.0, "weight": 1.0,
        },
    ])


def _fake_models(path: Path) -> Path:
    path.write_text(
        """#!/usr/bin/env python3
import pathlib, re, sys
args = sys.argv[1:]
command_path = pathlib.Path(args[args.index('--apply') + 1])
text = command_path.read_text()
candidate = pathlib.Path(re.search(r'^save (.+)$', text, re.M).group(1))
candidate.write_text('{\"fake\": true}\\n')
match = re.search(r'^\\[Mock\\]\\.Rate=([^\\n]+)$', text, re.M)
rate = float(match.group(1)) if match else 1.0
(candidate.parent / f'{candidate.stem}.Daily.csv').write_text(
    'Date,LAI\\n2000-01-01,' + str(rate) + '\\n2000-01-02,' + str(2 * rate) + '\\n'
)
(candidate.parent / f'{candidate.stem}.Final.csv').write_text(
    'Yield\\n' + str(10 * rate) + '\\n'
)
""",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | 0o111)
    return path


def _cfg(tmp_path: Path) -> dict:
    model = tmp_path / "base.apsimx"
    model.write_text('{"Name":"fake"}\n', encoding="utf-8")
    executable = _fake_models(tmp_path / "Models")
    return {
        "_config_path": str(tmp_path / "config.yaml"),
        "model": {"platform": "apsim_ng"},
        "apsim": {
            "executable": sys.executable,
            "command": [sys.executable, str(executable)],
            "experiments": {"E1": {"file": str(model), "units": [1]}},
            "reports": {
                "timeseries": {"table": "Daily", "date_column": "Date"},
                "scalar": {"table": "Final"},
            },
        },
        "calibrator": {
            "name": "apsim-test", "workdir": str(tmp_path / "work"),
            "results_dir": str(tmp_path / "results"),
            "figures_dir": str(tmp_path / "figures"), "num_cores": 2,
            "cache_spawns": True, "cache_evaluations": False,
            "keep_run_dirs": True,
        },
        "execution": {"backend": "native"},
        "source": {"table": _observations()},
        "experiments": ["E1"],
        "engine": {
            "timeseries_outputs": {"LAI": "LAI"},
            "scalar_outputs": {"grain_yield": "Yield"},
        },
        "parameters": {"model_parameter": {"rate": _parameter_spec()}},
        "objective": {
            "weighting": "sigma", "error_model": {},
            "likelihood": {"type": "gaussian"},
            "missing_simulation_policy": "reject",
        },
        "method": {
            "preset": "C", "sample": {"engine": "grid", "n": 2},
            "bayesian": {"engine": "glue", "behavioural_quantile": 0.5},
            "validation": {"scheme": "none"},
        },
        "gating": {"cultivar": "free", "ecotype": "gated", "species": "blocked"},
    }


def test_render_commands_uses_supported_command_language(tmp_path):
    text = render_commands(
        tmp_path / "base.apsimx", tmp_path / "candidate.apsimx",
        {"rate": 2.25}, [_parameter_spec()], "E1",
    )
    assert text.splitlines() == [
        f"load {tmp_path / 'base.apsimx'}",
        "[Mock].Rate=2.25",
        f"save {tmp_path / 'candidate.apsimx'}",
        "run",
    ]


def test_render_commands_applies_fixed_overrides_before_calibrated_values(tmp_path):
    text = render_commands(
        tmp_path / "base.apsimx", tmp_path / "candidate.apsimx",
        {"rate": 2.25}, [_parameter_spec()], "E1",
        overrides={"[Weather].FileName": "/data/Dalby.met", "[Mock].Enabled": True},
    )
    assert text.splitlines()[1:4] == [
        "[Weather].FileName=/data/Dalby.met", "[Mock].Enabled=true", "[Mock].Rate=2.25",
    ]


def test_render_commands_rejects_unmapped_active_parameter(tmp_path):
    spec = _parameter_spec()
    spec.pop("apsim_path")
    with pytest.raises(ValueError, match="no apsim_path"):
        render_commands(
            tmp_path / "base.apsimx", tmp_path / "candidate.apsimx",
            {"rate": 2.0}, [spec], "E1",
        )


def test_parse_reports_normalizes_and_converts_units(tmp_path):
    pd.DataFrame({"Date": ["2000-01-01"], "LAI": [2.0]}).to_csv(
        tmp_path / "candidate.Daily.csv", index=False
    )
    pd.DataFrame({"Yield": [2.0]}).to_csv(
        tmp_path / "candidate.Final.csv", index=False
    )
    cfg = {
        "engine": {
            "timeseries_outputs": {"LAI": "LAI"},
            "scalar_outputs": {"grain_yield": "Yield"},
        },
        "apsim": {"reports": {
            "timeseries": {"table": "Daily", "date_column": "Date"},
            "scalar": {"table": "Final", "scale": {"Yield": 10.0},
                       "units": {"Yield": "kg/ha"}},
        }},
    }
    simulated, raw = parse_reports(tmp_path, "candidate", cfg, "E1", [1])
    assert set(raw) == {"Daily", "Final"}
    assert simulated["variable"].tolist() == ["LAI", "Yield"]
    assert simulated.loc[simulated["variable"] == "Yield", "value"].iloc[0] == 20.0
    assert simulated.loc[simulated["variable"] == "Yield", "unit"].iloc[0] == "kg/ha"


def test_neutral_objective_matches_adapter_rows():
    simulated = pd.DataFrame([
        {"exp_id": "E1", "treatment": 1, "variable": "LAI", "kind": "timeseries",
         "date": pd.Timestamp("2000-01-02"), "value": 4.0, "unit": ""},
        {"exp_id": "E1", "treatment": 1, "variable": "Yield", "kind": "scalar",
         "date": pd.NaT, "value": 20.0, "unit": "kg/ha"},
    ])
    cfg = {
        "engine": {"timeseries_outputs": {"LAI": "LAI"},
                   "scalar_outputs": {"grain_yield": "Yield"}},
        "objective": {"weighting": "sigma", "error_model": {}},
    }
    result = SpawnResult(status="success", run_dir=Path("."), theta={}, simulated=simulated)
    residuals = build_residuals({"E1": result}, _observations(), cfg)
    assert len(residuals) == 2
    assert residuals["resid"].tolist() == [0.0, 0.0]
    assert score({"E1": result}, _observations(), cfg).score == 0.0


def test_apsim_spawn_real_subprocess_and_cache(tmp_path):
    cfg = _cfg(tmp_path)
    kwargs = dict(
        exp_id="E1", cfg=cfg, crop={"platform": "apsim_ng"},
        param_specs=[_parameter_spec()], run_root=Path(cfg["calibrator"]["workdir"]),
        treatments=[1], exe=Path(cfg["apsim"]["executable"]),
    )
    first = spawn_and_run_apsim({"rate": 2.0}, **kwargs)
    second = spawn_and_run_apsim({"rate": 2.0}, **kwargs)
    assert first.status == "success"
    assert second.status == "cached"
    assert set(first.simulated["variable"]) == {"LAI", "Yield"}
    assert "[Mock].Rate=2" in (first.run_dir / "commands.txt").read_text()
    assert (first.run_dir / "commands.txt").read_text().splitlines()[0] == (
        f"load {first.run_dir / 'candidate.apsimx'}"
    )


def test_apsim_fixed_design_end_to_end_selects_best_candidate(tmp_path):
    cfg = _cfg(tmp_path)
    design = pd.DataFrame({"rate": [1.0, 2.0, 3.0]})
    result = calibrate_fixed_design(cfg, design, progress=False)
    assert result.best_theta == {"rate": 2.0}
    assert result.best.score == pytest.approx(0.0)
    assert result.design["score"].idxmin() == 1


def test_apsim_adapter_setup_resolves_observations_and_units(tmp_path):
    setup = APSIMAdapter().setup(_cfg(tmp_path))
    assert setup.experiments == ["E1"]
    assert setup.units == {"E1": [1]}
    assert setup.observations.coverage()["n"].sum() == 2


def test_spawn_results_for_uses_selected_apsim_adapter(tmp_path):
    results = spawn_results_for(_cfg(tmp_path), {"rate": 2.0})
    assert results["E1"].status == "success"
    assert set(results["E1"].simulated["variable"]) == {"LAI", "Yield"}
