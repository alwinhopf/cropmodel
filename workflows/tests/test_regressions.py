"""Behavioral regressions found during the migration/portability review."""
import copy
import json
from pathlib import Path
import shutil
import sys

import pandas as pd
import pytest
from cropmodel_runtime import RunSpec, run
from cropmodel_runtime.adapters import APSIMAdapter
from cropmodel_data import nasa_power, soilgrids, write_met, write_wth, stage_apsim_inputs

ROOT = Path(__file__).resolve().parents[1]
RESPONSES = json.loads((Path(__file__).parent / 'fixtures/character_providers.json').read_text())


@pytest.mark.parametrize('table,filename', [('soilwat', 'SoilWat.CSV'), ('custom_report', 'custom_report.csv')])
def test_old_mapped_dssat_csv_cannot_satisfy_a_new_run(tmp_path, table, filename):
    template = tmp_path / 'template'
    template.mkdir()
    (template / 'TEST0001.MZX').write_text('No-op subprocess fixture, not a DSSAT model.')
    (template / filename).write_text('YEAR,DOY,VALUE\n2000,1,123\n')
    (template / 'management_input.csv').write_text('setting,value\na,1\n')
    spec = RunSpec('dssat', 'stale', str(template), 'TEST0001.MZX',
                   [sys.executable, '-c', 'pass'],
                   [dict(table=table, column='VALUE', variable='water', kind='daily', unit='mm', date_column='date')])
    result = run(spec, tmp_path / 'cache')
    assert result.status == 'error' and not result.records
    assert 'Required output table missing' in result.message
    assert not (Path(result.run_dir).parent / 'result.json').exists()
    assert (Path(result.run_dir) / 'management_input.csv').read_bytes() == (template / 'management_input.csv').read_bytes()
    assert (template / filename).exists()


def test_character_weather_is_normalized_and_writable(tmp_path):
    response = copy.deepcopy(RESPONSES['power'])
    weather = nasa_power(-27, 151, '2000-01-01', '2000-01-02', tmp_path, response=response)
    assert weather.tmin_c.tolist() == [9, 10]
    assert weather.rain_mm.tolist() == [0, 2]
    assert response == RESPONSES['power']
    # Direct caller-provided string frames must also work in both native writers.
    strings = weather.astype(str)
    for writer, name in [(write_met, 'weather.met'), (write_wth, 'CM010001.WTH')]:
        writer(strings, tmp_path / name, -27, 151, tav=15, amp=10)
        assert (tmp_path / name).is_file()
        assert (tmp_path / (name + '.provenance.json')).exists()


@pytest.mark.parametrize('value', ['-999', 'nan', 'inf', 'missing'])
def test_character_weather_missing_values_fail_before_serialization(tmp_path, value):
    response = copy.deepcopy(RESPONSES['power'])
    response['properties']['parameter']['T2M_MAX']['20000101'] = value
    with pytest.raises(ValueError, match='Missing core weather'):
        nasa_power(-27, 151, '2000-01-01', '2000-01-02', tmp_path, response=response)


def test_character_soilgrids_values_use_real_shared_physics(tmp_path):
    # The local installer and CI supply cropmodel_data; no network or model is used.
    df = soilgrids(-27, 151, tmp_path, response=RESPONSES['soilgrids'])
    assert df.bottom_mm.tolist() == [50]
    assert df.bulk_density_g_cm3.tolist() == [1.3]
    assert 0 <= df.ll15.iloc[0] < df.dul.iloc[0] < df.sat.iloc[0] <= 1


@pytest.mark.parametrize('value', ['nan', 'inf', 'not-a-number', None])
def test_soilgrids_nonfinite_values_are_rejected(tmp_path, value):
    response = copy.deepcopy(RESPONSES['soilgrids'])
    response['properties']['layers'][0]['depths'][0]['values']['mean'] = value
    with pytest.raises(ValueError, match='missing data'):
        soilgrids(-27, 151, tmp_path, response=response)


def test_staging_nested_entrypoint_resolves_weather_from_model_directory(tmp_path):
    source = tmp_path / 'source'
    (source / 'nested').mkdir(parents=True)
    example = ROOT / 'examples/apsim_wheat'
    for name in ('Wheat.apsimx', 'Dalby.met'):
        shutil.copy2(example / name, source / 'nested' / name)
    weather = nasa_power(-27, 151, '2000-01-01', '2000-01-02', tmp_path, response=RESPONSES['power'])
    soil = pd.read_csv(ROOT / 'examples/apsim_grid/providers/r0c0-soil.csv').astype(str)
    staged = stage_apsim_inputs(source, 'nested/Wheat.apsimx', weather, soil, tmp_path / 'staged',
        latitude=-27, longitude=151, soil_path='Simulations/Simulation/Field/Soil',
        weather_path='Simulations/Simulation/Weather', tav=15, amp=10)
    config = json.loads((example / 'task.json').read_text())
    config.update(template_dir=str(staged), entrypoint='nested/Wheat.apsimx', command=[sys.executable])
    APSIMAdapter().prepare(RunSpec(**config), staged)
    assert (staged / 'nested/cell.met').is_file()
    assert not (staged / 'cell.met').exists()
    assert not (source / 'nested/cell.met').exists()
