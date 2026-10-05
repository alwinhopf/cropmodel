from pathlib import Path
import pandas as pd
import pytest
import cropmodel_data


def test_provider_exports_are_owned_here():
    for name in cropmodel_data.__all__:
        value = getattr(cropmodel_data, name)
        assert callable(value)
        assert value.__module__.startswith('cropmodel_data')


def test_every_wth_provider_can_be_staged_for_apsim(tmp_path):
    path = tmp_path/'ANY.WTH'
    path.write_text('*WEATHER\n@DATE SRAD TMAX TMIN RAIN TDEW WIND RH2M\n2000001 12 20 10 2 -99 -99 -99\n2000002 14 22 11 0 -99 -99 -99\n')
    frame = cropmodel_data.read_dssat_weather(path)
    assert frame.rain_mm.tolist() == [2,0]
    dest = cropmodel_data.weather_to_met(path, tmp_path/'weather.met', -27,151,tav=15,amp=10)
    assert '2000 2 14.000000 22.000000 11.000000 0.000000' in dest.read_text()
    assert frame.attrs['provenance']['sha256']


def test_shared_soil_download_layers_convert_without_inventing_states(tmp_path):
    path = tmp_path/'soil.SOL'
    header=['SLB','SLLL','SDUL','SSAT','SBDM','SLOC']
    path.write_text('*TEST profile\n@   '+''.join(f'{x:>6}' for x in header)+'\n'+
        ''.join(f'{x:6}' for x in ['20','.10','.20','.40','1.30','1.0'])+'\n'+
        ''.join(f'{x:6}' for x in ['50','.12','.22','.42','1.40','.5'])+'\n')
    soil = cropmodel_data.read_dssat_soil(path)
    assert soil.top_mm.tolist() == [0,200]
    assert soil.bottom_mm.tolist() == [200,500]
    assert 'initial_water' not in soil


def test_additional_chemical_layer_table_is_not_treated_as_a_physical_layer(tmp_path):
    path = tmp_path/'multi-table.SOL'
    path.write_text('*TEST profile\n@   SLB  SLLL  SDUL  SSAT  SBDM  SLOC\n'+
        ''.join(f'{x:6}' for x in ['20','.10','.20','.40','1.30','1.0'])+'\n'+
        '@   SLB  SLPX  SLPT\n'+''.join(f'{x:6}' for x in ['20','3.0','-99'])+'\n')
    soil = cropmodel_data.read_dssat_soil(path)
    assert len(soil) == 1 and soil.bottom_mm.iloc[0] == 200
