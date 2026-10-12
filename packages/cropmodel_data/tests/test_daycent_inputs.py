import numpy as np
import pandas as pd
import pytest
from cropmodel_data import (write_daycent_weather, read_daycent_weather, validate_daycent_weather,
    write_daycent_soil, read_daycent_soil, daycent_soil_from_profile, stage_daycent_inputs, refine_daycent_soil)


def weather():
    return pd.DataFrame({'date': pd.date_range('2000-01-01', '2000-12-31'),
                         'tmax_c': '20', 'tmin_c': '10', 'rain_mm': '12.5'})


def soil():
    return pd.DataFrame({'top_mm': [0, 20], 'bottom_mm': [20, 50],
        'bulk_density_g_cm3': [1.2, 1.3], 'dul': [.3, .31], 'll15': [.1, .11],
        'evaporation_fraction': [.8, .2], 'root_fraction': [.3, .7],
        'sand_fraction': [.4, .3], 'clay_fraction': [.2, .25],
        'organic_matter_fraction': [.02, .01], 'minimum_water_adjustment': [.01, .01],
        'ksat_cm_s': [.0005, .0003], 'ph': [6.5, 6.2]})


def test_weather_base_does_not_require_radiation_and_roundtrips_leapday(tmp_path):
    path = tmp_path / 'forcing.wth'
    write_daycent_weather(weather(), path)
    row = path.read_text().splitlines()[59].split()
    assert row[:4] == ['29', '2', '2000', '60']
    assert row[-1] == '1.25'
    actual = read_daycent_weather(path)
    assert actual.rain_mm.eq(12.5).all() and len(actual) == 366
    assert (tmp_path / 'forcing.wth.provenance.json').is_file()


def test_pet_units_and_missing_driver_rejected(tmp_path):
    data = weather().assign(radiation_mj_m2=20.92, relative_humidity_percent=60, wind_m_s=.44704)
    path = tmp_path / 'pet.wth'
    write_daycent_weather(data, path, driver=1)
    assert path.read_text().splitlines()[0].split()[-3:] == ['500', '60', '1']
    assert np.allclose(read_daycent_weather(path, 1).radiation_mj_m2, 20.92)
    with pytest.raises(ValueError): write_daycent_weather(weather(), path, driver=1)


@pytest.mark.parametrize('change', ['gap', 'partial', 'inversion', 'sentinel'])
def test_bad_weather_does_not_silently_become_zero_rain(change):
    data = weather()
    if change == 'gap': data = data.drop(60)
    elif change == 'partial': data = data.iloc[1:]
    elif change == 'inversion': data.loc[0, 'tmin_c'] = '25'
    else: data.loc[0, 'rain_mm'] = '-99'
    with pytest.raises(ValueError): validate_daycent_weather(data)


def test_soil_native_columns_roundtrip_and_no_hidden_carbon_conversion(tmp_path):
    path = tmp_path / 'soils.in'
    write_daycent_soil(soil(), path)
    assert len(path.read_text().splitlines()[0].split()) == 13
    assert path.read_text().splitlines()[0].split()[:2] == ['0', '2']
    pd.testing.assert_frame_equal(read_daycent_soil(path), soil(), check_dtype=False)
    neutral = soil().drop(columns='organic_matter_fraction').assign(soc_percent=1)
    with pytest.raises(ValueError, match='organic_matter_fraction'): daycent_soil_from_profile(neutral)
    assert daycent_soil_from_profile(neutral, soc_to_organic_matter_factor=2).organic_matter_fraction.eq(.02).all()


def test_soil_root_and_water_properties_are_checked(tmp_path):
    with pytest.raises(ValueError): write_daycent_soil(soil().assign(root_fraction=.9), tmp_path/'bad')
    with pytest.raises(ValueError): write_daycent_soil(soil().assign(minimum_water_adjustment=.5), tmp_path/'bad')


def test_layer_refinement_conserves_root_fractions_and_preserves_depth():
    original=soil()
    refined=refine_daycent_soil(original,[0,10,20,50])
    assert refined.root_fraction.tolist()==pytest.approx([.15,.15,.7])
    assert refined.evaporation_fraction.sum()==pytest.approx(original.evaporation_fraction.sum())
    assert refined.bottom_mm.iloc[-1]==50
    with pytest.raises(ValueError): refine_daycent_soil(original,[0,50])


def test_stage_updates_site_climate_and_driver_without_touching_template(tmp_path):
    source = tmp_path / 'source'; source.mkdir()
    lines = [f'0 {name}({i})' for i in range(1, 13) for name in ('TMN2M','TMX2M','PRECIP')]
    (source / 'site.100').write_text('\n'.join(lines + ['0 SITLAT', '0 SITLNG', '77 SOM1CI(1,1)']))
    (source / 'sitepar.in').write_text('0 / usexdrvrs extra drivers\n')
    result = stage_daycent_inputs(source, tmp_path/'staged', weather(), soil(), 'site.100', 40, -82)
    staged = tmp_path / 'staged'
    text = (staged/'site.100').read_text()
    assert '77 SOM1CI(1,1)' in text and '-82 SITLNG' in text
    assert '38.75 PRECIP(1)' in text
    assert '0 SITLNG' in (source/'site.100').read_text()
    assert result['weather_sha256']
    with pytest.raises(FileExistsError): stage_daycent_inputs(source, staged, weather(), soil(), 'site.100', 40, -82)
