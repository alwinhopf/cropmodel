"""Offline worker regressions; the full MPI scheduler has a separate validator."""
import importlib.util
from pathlib import Path
import subprocess

import pytest


@pytest.fixture
def runner():
    spec = importlib.util.spec_from_file_location('mpi_failures', Path(__file__).parents[1]/'hpc/dssat_mpi_runner.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_failed_treatment_is_reported_and_stale_point_result_removed(runner, monkeypatch, tmp_path):
    old = tmp_path/'results_00000001.csv'
    old.write_text('stale data')
    monkeypatch.setattr(runner, 'run_dssat_simulation_orchestrator',
                        lambda *args: ('00000001', 1, None, 'invalid model inputs'))
    cfg = {'treatment_start': 1, 'treatment_end': 1}
    assert runner.process_point_sequentially(str(tmp_path), '00000001', cfg) == []
    assert not old.exists()
    assert cfg['_failures'] == [{'point_id': '00000001', 'treatment': 1, 'error': 'invalid model inputs'}]


def test_model_timeout_becomes_worker_diagnostic(runner, monkeypatch, tmp_path):
    (tmp_path/'00000001.MZX').write_text('test fixture')
    monkeypatch.setattr(runner, 'write_dssbatch_file', lambda *args: None)
    def expire(command, **kwargs):
        assert kwargs['timeout'] == .25
        assert kwargs['env'] == {'DSSAT_ROOT': '/dssat'}
        raise subprocess.TimeoutExpired(command, .25)
    monkeypatch.setattr(runner.subprocess, 'run', expire)
    cfg = dict(run_mode='experiment', executable_path='/resolved/model',
               control_file_name='DSSBatch.V48', cleanup_mode='never', timeout=.25,
               environment={'DSSAT_ROOT': '/dssat'})
    _, _, rows, error = runner.run_dssat_simulation_orchestrator(str(tmp_path),'00000001',1,cfg)
    assert rows is None
    assert 'timed out' in error
