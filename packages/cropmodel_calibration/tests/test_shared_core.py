"""Regressions for installed adapter routing and cache integrity."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import pandas as pd
import pytest

from test_apsim_adapter import _cfg
from cropmodel_calibration import calibrate
from cropmodel_calibration.orchestrator import evaluate_thetas, spawn_results_for
from cropmodel_calibration.adapters import model_adapter


def test_public_calibrate_uses_shared_pipeline(tmp_path):
    cfg = _cfg(tmp_path)
    cfg['method']['sample']['n'] = 3
    result = calibrate(cfg, progress=False)
    assert result.best_theta == {'rate': 2.0}
    assert result.best.score == pytest.approx(0)


def test_unknown_platform_fails_before_dssat_setup():
    with pytest.raises(ValueError, match='installed adapter'):
        model_adapter({'model': {'platform': 'misspelled-model'}})


def test_concurrent_identical_candidates_have_one_writer(tmp_path):
    cfg = _cfg(tmp_path)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: spawn_results_for(cfg, {'rate': 2.0})['E1'], range(4)))
    assert sorted(r.status for r in results) == ['cached', 'cached', 'cached', 'success']
    assert len({r.run_dir for r in results}) == 1


def test_weather_content_invalidates_spawn_and_objective_cache(tmp_path):
    cfg = _cfg(tmp_path)
    cfg['calibrator']['cache_evaluations'] = True
    weather = tmp_path / 'weather.met'
    weather.write_text('weather version 1')
    cfg['apsim']['overrides'] = {'[Weather].FileName': str(weather)}
    first = spawn_results_for(cfg, {'rate': 2.0})['E1']
    evaluate_thetas(cfg, [{'rate': 2.0}])
    cache_dir = Path(cfg['calibrator']['workdir']) / cfg['calibrator']['name'] / 'evaluation_cache'
    before = set(cache_dir.rglob('*.json'))
    weather.write_text('weather version 2')
    second = spawn_results_for(cfg, {'rate': 2.0})['E1']
    evaluate_thetas(cfg, [{'rate': 2.0}])
    assert second.status == 'success'
    assert first.run_dir != second.run_dir
    assert set(cache_dir.rglob('*.json')) > before


def test_failed_retry_cannot_reuse_previous_outputs(tmp_path):
    cfg = _cfg(tmp_path)
    first = spawn_results_for(cfg, {'rate': 2.0})['E1']
    assert first.status == 'success'
    # Same binary path, changed contents must invalidate both caches.
    exe = Path(cfg['apsim']['command'][1])
    exe.write_text('#!/usr/bin/env python3\nimport sys\nsys.exit(2)\n')
    failed = spawn_results_for(cfg, {'rate': 2.0})['E1']
    assert failed.status == 'error'
    assert not (failed.run_dir / 'spawn_manifest.json').exists()
    values, _ = evaluate_thetas(cfg, [{'rate': 2.0}])
    assert values[0].score == float('inf')


def test_no_cached_success_for_missing_report(tmp_path):
    cfg = _cfg(tmp_path)
    first = spawn_results_for(cfg, {'rate': 2.0})['E1']
    (first.run_dir / 'candidate.Final.csv').unlink()
    second = spawn_results_for(cfg, {'rate': 2.0})['E1']
    assert second.status == 'success'


def test_installed_namespace_owns_native_pipeline():
    from cropmodel_calibration import orchestrator, calibrate_fixed_design
    assert calibrate_fixed_design is orchestrator.calibrate_fixed_design
    assert orchestrator.calibrate.__module__ == 'cropmodel_calibration.orchestrator'



@pytest.mark.slow
def test_live_apsim_calibration():
    """Opt in with a real config; binary/input data are never bundled."""
    import os
    from cropmodel_calibration import load_config
    path = os.environ.get('CROPMODELCAL_LIVE_APSIM_CONFIG')
    if not path:
        pytest.skip('Set CROPMODELCAL_LIVE_APSIM_CONFIG to a real APSIM study config')
    cfg = load_config(path)
    assert model_adapter(cfg).name == 'apsim_ng'
    result = calibrate(cfg, progress=False)
    assert pd.notna(result.best.score) and result.best.score < float('inf')
