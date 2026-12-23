"""Worker correctness, checkpoint recovery, and preservation of native output."""
import gzip
import importlib.util
import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pandas as pd
import pytest

CLOUD = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLOUD))
import dssat_worker as worker


@pytest.fixture
def sequence(tmp_path, monkeypatch):
    shared = CLOUD.parents[1] / 'packages/cropmodel_runtime'
    spec = importlib.util.spec_from_file_location('test_cloud_engine', shared / 'python/cropmodel_runtime/engine.py')
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    monkeypatch.setattr(worker, 'runtime_engine', lambda: engine)
    base = pd.read_csv(shared / 'tests/fixtures/summary.csv').iloc[0].to_dict()
    rows = []
    for treatment in (2, 4):
        for phase, crop in enumerate(('MZ', 'FA', 'MZ', 'BC', 'SB', 'FA'), 1):
            rows.append({**base, 'RUNNO': len(rows) + 1, 'TRNO': treatment, 'R#': phase, 'CR': crop,
                         'PDAT': 2024001, 'HDAT': 2024101, 'HYEAR': 2024, 'DWAP': 46,
                         'HWAM': 0 if crop == 'FA' else 100, 'CWAM': 200,
                         'N2OEM': -99, 'TMAXA': -99})
    summary = pd.DataFrame(rows)
    meta = {'treatments': [2, 4], 'expected_rows_per_treatment': 6, 'payload_fingerprint': 'payload',
            'weather_source': 'DAYMET', 'soil_source': 'SSURGO', 'resolution_km': 100,
            'save_raw_summaries': False, 'output_name': 'result.csv', 'excluded_point_ids': [],
            'binary_sha256': 'binary'}
    spatial = {'00000001': {'latitude': 30., 'longitude': -83., 'cropland_ha': 10.,
                            'gridcell_area_ha': 100., 'crop_frac': .1, 'crop_pct': 10.}}
    work = tmp_path / 'work'
    (work / 'results').mkdir(parents=True)
    (work / 'weather').mkdir()
    (work / 'weather/00000001.WTH').write_text('fixed weather')
    (work / 'SOIL.SOL').write_text('fixed soil')
    (work / 'CARINATA1984.SQX').write_text('WID00000 SID00000\n@L ...........XCRD ...........YCRD .....ELEV\n 1        LATITUDE       LONGITUDE        40\n@N OUTPUTS     FMOPT\n 1 OU              C\n')
    def run(args, cwd, **kwargs):
        treatment = int((Path(cwd).parent if Path(cwd).name == 'native' else Path(cwd)).name.split('_')[-1])
        experiment = next(Path(cwd).glob('*.SQX')).read_text()
        field = experiment.split('.....ELEV\n')[1].splitlines()[0]
        assert (float(field[2:18]), float(field[18:34]), int(field[34:])) == (-83., 30., 40)
        selected = summary[summary.TRNO == treatment].copy()
        selected['RUNNO'] = range(1, len(selected) + 1)
        selected.to_csv(Path(cwd) / 'summary.csv', index=False)
        (Path(cwd) / 'Summary.OUT').write_bytes(b'@ fixed width  columns\n' + b''.join(f' {i}  4   native bytes\r\n'.encode() for i in range(1, 7)))
        return subprocess.CompletedProcess(args, 0)
    monkeypatch.setattr(worker.subprocess, 'run', run)
    return work, summary, meta, spatial


def test_shared_parser_units_nulls_and_schema(sequence):
    work, summary, meta, spatial = sequence
    summary.to_csv(work / 'summary.csv', index=False)
    rows = worker.parse_summary(work, '00000001', meta, spatial)
    assert len(rows) == 12 and set(r['treatment'] for r in rows) == {2, 4}
    assert all(r['duration_days'] == 100 for r in rows)
    assert all(r['cumulative_n2o_emissions_kg_N_ha'] is None for r in rows)
    assert all(r['tmax_avg_c'] is None for r in rows)
    assert rows[0]['final_grain_production_kg'] == 1000
    assert rows[0]['output_metric_schema'] == 2
    assert rows[0]['flux_period_basis'] == 'DSSAT_season_not_calendar_year'
    assert rows[0]['cloud_schema'] == 3
    # Zero yield remains a valid outcome.
    assert any(r['final_grain_kg_ha'] == 0 and r['status'] == 'SUCCESS' for r in rows)


def test_retry_ignores_interrupted_treatment_folders(sequence):
    work, summary, meta, spatial = sequence
    stale=work/'pt_00000001'/'treatment_2'
    stale.mkdir(parents=True)
    (stale/'summary.csv').write_text('partial output must never be accepted')
    outcome=worker.simulate_point((str(work),'00000001',meta,spatial,'fake-dssat'))
    assert outcome == ('00000001',True,'completed')
    checkpoint=worker.checkpoint_valid(work/'results/checkpoints/00000001.json.gz',meta,'00000001')
    assert checkpoint is not None and len(checkpoint['rows'])==12
    assert (stale/'summary.csv').read_text()=='partial output must never be accepted'


def test_missing_optional_fields_are_null(sequence):
    work, summary, meta, spatial = sequence
    summary.drop(columns=['TMAXA', 'N2OEM', 'NICM']).to_csv(work / 'summary.csv', index=False)
    rows = worker.parse_summary(work, '00000001', meta, spatial)
    assert rows[0]['tmax_avg_c'] is None
    assert rows[0]['cumulative_n2o_emissions_kg_N_ha'] is None
    assert rows[0]['inorganic_n_applied_kg_ha'] is None


def test_nonnumeric_optional_metrics_are_null(sequence):
    work, summary, meta, spatial = sequence
    summary['TMAXA'] = 'not a number'
    summary['N2OEM'] = 'overflow'
    summary.to_csv(work / 'summary.csv', index=False)
    row = worker.parse_summary(work, '00000001', meta, spatial)[0]
    assert row['tmax_avg_c'] is None and row['cumulative_n2o_emissions_kg_N_ha'] is None
    assert row['year_planting'] == 2024


@pytest.mark.parametrize('mutation', ['short', 'duplicate', 'missing_treatment', 'missing_phase', 'bad_date', 'missing_yield'])
def test_reject_incomplete_or_corrupt_summary(sequence, mutation):
    work, summary, meta, spatial = sequence
    if mutation == 'short': summary = summary.iloc[:-1]
    elif mutation == 'duplicate': summary.loc[1, 'RUNNO'] = summary.loc[0, 'RUNNO']
    elif mutation == 'missing_treatment': summary['TRNO'] = 4
    elif mutation == 'missing_phase': summary['R#'] = 1
    elif mutation == 'bad_date': summary.loc[0, 'HDAT'] = 2023366
    elif mutation == 'missing_yield': summary.loc[0, 'HWAM'] = -99
    summary.to_csv(work / 'summary.csv', index=False)
    with pytest.raises(ValueError):
        worker.parse_summary(work, '00000001', meta, spatial)


def test_spatial_metadata_is_required(sequence):
    _, _, _, spatial = sequence
    worker.validate_spatial(spatial, ['00000001'])
    with pytest.raises(ValueError, match='Missing spatial'):
        worker.validate_spatial(spatial, ['00000002'])
    spatial['00000001']['cropland_ha'] = -99
    with pytest.raises(ValueError):
        worker.validate_spatial(spatial, ['00000001'])


def test_failed_exit_cannot_publish_partial_summary(sequence, monkeypatch):
    work, summary, meta, spatial = sequence
    original = worker.subprocess.run
    def failure(*args, **kwargs):
        original(*args, **kwargs)
        return subprocess.CompletedProcess(args[0], 1)
    monkeypatch.setattr(worker.subprocess, 'run', failure)
    assert worker.simulate_point((str(work), '00000001', meta, spatial, '/bin/dssat'))[1] is False
    assert not (work / 'results/checkpoints/00000001.json.gz').exists()
    assert (work / 'results/failures/00000001.tar.gz').is_file()


def test_checkpoint_raw_native_archive_and_point_counter(sequence, monkeypatch):
    work, _, meta, spatial = sequence
    meta['save_raw_summaries'] = True
    outcome = worker.simulate_point((str(work), '00000001', meta, spatial, '/bin/dssat'))
    assert outcome[1], outcome
    checkpoint = work / 'results/checkpoints/00000001.json.gz'
    assert worker.checkpoint_valid(checkpoint, meta, '00000001')
    monkeypatch.setattr(worker.subprocess, 'run', lambda *a, **k: pytest.fail('Should resume from checkpoint'))
    assert worker.simulate_point((str(work), '00000001', meta, spatial, '/bin/dssat'))[2] == 'reused'
    assert worker.consolidate(work, meta, ['00000001'], [outcome]) == 0
    report = json.loads((work / 'results/completion.json').read_text())
    assert report['successful_points'] == 1 and report['total_points'] == 1
    with tarfile.open(work / 'results/raw_summaries.tar.gz') as archive:
        assert archive.extractfile('00000001/treatment_2_Summary.OUT').read() == b'@ fixed width  columns\n' + b''.join(f' {i}  4   native bytes\r\n'.encode() for i in range(1, 7))
    meta['binary_sha256'] = 'changed'
    assert not worker.checkpoint_valid(checkpoint, meta, '00000001')


def test_truncated_or_wrong_payload_checkpoint_rejected(sequence):
    work, _, meta, spatial = sequence
    outcome = worker.simulate_point((str(work), '00000001', meta, spatial, '/bin/dssat'))
    assert outcome[1], outcome
    checkpoint = work / 'results/checkpoints/00000001.json.gz'
    meta['payload_fingerprint'] = 'different'
    assert not worker.checkpoint_valid(checkpoint, meta, '00000001')
    checkpoint.write_bytes(b'truncated gzip')
    assert not worker.checkpoint_valid(checkpoint, meta, '00000001')


def test_incomplete_scenario_returns_failure(sequence):
    work, _, meta, _ = sequence
    assert worker.consolidate(work, meta, ['00000001'], []) == 2
    report = json.loads((work / 'results/completion.json').read_text())
    assert report['successful_points'] == 0 and report['missing_point_ids'] == ['00000001']


def test_native_format_preserves_every_other_character():
    header = '@N OUTPUTS     FMOPT\n'
    line = ' 1 OU              C\n'
    text = header + line
    native = worker.native_output_template(text)
    assert len(native) == len(text)
    differences = [(a, b) for a, b in zip(text, native) if a != b]
    assert differences == [('C', 'A')]


def test_ninety_five_percent_is_not_full_completion(sequence, monkeypatch):
    work, _, meta, _ = sequence
    points = [f'{i:08d}' for i in range(1, 21)]
    row = {'point_id': '00000001', 'treatment': 4, 'run_number': 1, 'status': 'SUCCESS'}
    monkeypatch.setattr(worker, 'checkpoint_valid', lambda path, meta, point:
                        {'rows': [{**row, 'point_id': point}]} if point != points[-1] else None)
    outcomes = [(p, p != points[-1], 'model failure' if p == points[-1] else 'completed') for p in points]
    assert worker.consolidate(work, meta, points, outcomes) == 2
    report = json.loads((work / 'results/completion.json').read_text())
    assert report['status'] == 'INCOMPLETE' and report['successful_points'] == 19


def test_result_header_covers_every_column(sequence, monkeypatch):
    work, _, meta, _ = sequence
    rows = {'00000001': [{'point_id': '00000001', 'yield': 1}],
            '00000002': [{'point_id': '00000002', 'yield': 2, 'n2o': 3}]}
    monkeypatch.setattr(worker, 'checkpoint_valid', lambda path, meta, point: {'rows': rows[point]})
    worker.consolidate(work, meta, list(rows), [(p, True, 'completed') for p in rows])
    written = pd.read_csv(work / 'results' / meta['output_name'])
    assert list(written) == ['point_id', 'yield', 'n2o']
    assert pd.isna(written['n2o'][0]) and written['n2o'][1] == 3


def test_signed_soc_delta_of_minus_99_is_preserved_not_masked_as_sentinel(sequence):
    work, summary, meta, spatial = sequence
    summary.to_csv(work / 'summary.csv', index=False)
    # Valid start/end SOMCT stocks whose difference is legitimately -99.0 kg C/ha
    soilorg_rows = []
    for run_no in summary['RUNNO']:
        soilorg_rows.append({'RUN': run_no, 'SOMCT': 99185.0})
        soilorg_rows.append({'RUN': run_no, 'SOMCT': 99086.0})
    pd.DataFrame(soilorg_rows).to_csv(work / 'soilorg.csv', index=False)
    rows = worker.parse_summary(work, '00000001', meta, spatial)
    assert all(r['soil_organic_carbon_start_kg_C_ha'] == 99185.0 for r in rows)
    assert all(r['soil_organic_carbon_end_kg_C_ha'] == 99086.0 for r in rows)
    assert all(r['soil_organic_carbon_delta_kg_C_ha'] == -99.0 for r in rows)

    # Whereas an actual -99.0 sentinel in SOMCT_end still yields null delta
    soilorg_sentinel = []
    for run_no in summary['RUNNO']:
        soilorg_sentinel.append({'RUN': run_no, 'SOMCT': 99185.0})
        soilorg_sentinel.append({'RUN': run_no, 'SOMCT': -99.0})
    pd.DataFrame(soilorg_sentinel).to_csv(work / 'soilorg.csv', index=False)
    rows_sentinel = worker.parse_summary(work, '00000001', meta, spatial)
    assert all(r['soil_organic_carbon_end_kg_C_ha'] is None for r in rows_sentinel)
    assert all(r['soil_organic_carbon_delta_kg_C_ha'] is None for r in rows_sentinel)


@pytest.mark.parametrize("keep", [True, False])
def test_failure_retention_independent_of_summary_retention(tmp_path, keep):
    work=tmp_path; run=work/'point'; run.mkdir(); (run/'execution.log').write_text('diagnostic')
    worker.retain_failure(work,run,'00000001',RuntimeError('failed'),
                          {'keep_failed_outputs':keep,'save_raw_summaries':False})
    record=json.loads((work/'results/failures/00000001.json').read_text())
    assert record['keep_failed_outputs']==keep
    archive=work/'results/failures/00000001.tar.gz'
    assert archive.exists()==keep
    if keep:
        import tarfile
        with tarfile.open(archive) as t:
            assert t.extractfile('00000001/execution.log').read()==b'diagnostic'
        assert record['archive_sha256']==worker.sha256_file(archive)


def test_failure_archive_survives_result_export_and_retrieval(tmp_path):
    from cloud_io import export_results, import_results
    work=tmp_path/'worker';run=work/'point';run.mkdir(parents=True)
    (run/'WARNING.OUT').write_bytes(b'warning evidence')
    worker.retain_failure(work,run,'00000001',RuntimeError('bad'),{'keep_failed_outputs':True})
    export_results(work/'results',tmp_path/'transfer.tar.gz')
    import_results(tmp_path/'transfer.tar.gz',tmp_path/'retrieved')
    import tarfile
    with tarfile.open(tmp_path/'retrieved/failures/00000001.tar.gz') as t:
        assert t.extractfile('00000001/WARNING.OUT').read()==b'warning evidence'
