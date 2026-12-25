"""Scientific contracts shared with native R hydraulic gap filling tests."""
import json
import math

import pandas as pd
import pytest

from cropmodel_data import soil_hydraulics as h


def test_preserve_supplied_limits_without_predictors():
    row = dict(SLLL=.10, SDUL=.11, SSAT=.30)
    result = h.resolve_layer(row)
    assert {k: result[k] for k in h.FIELDS} == row
    assert json.loads(result['hydraulic_provenance'])['SDUL']['method'] == 'supplied'


def test_partial_fill_preserves_source_and_scales_estimates_once():
    row = dict(sand=40, clay=20, soc_pct=2/1.724, cfvo=30, SLLL=.10)
    result = h.resolve_layer(row, policy='strict')
    expected = h.saxton_rawls(40, 20, 2, policy='strict')
    assert result['SLLL'] == .10
    assert result['SDUL'] == pytest.approx(expected['SDUL'] * .7)
    assert result['SSAT'] == pytest.approx(expected['SSAT'] * .7)


@pytest.mark.parametrize('units,value', [('fraction', .25), ('percent', 25), ('cm3/dm3', 250)])
def test_units_and_basis(units, value):
    assert h.water_fraction(value, units, 'whole_soil', 30) == .25
    assert h.water_fraction(value, units, 'fine_earth', 30) == pytest.approx(.175)


def test_gravimetric_requires_density():
    assert h.water_fraction(20, 'gravimetric_percent', bulk_density=1.4) == pytest.approx(.28)
    with pytest.raises(ValueError, match='bulk density'):
        h.water_fraction(20, 'gravimetric_percent')


def test_polaris_and_cm_head_conventions_agree():
    assert h.vg_theta(33, .05, .45, .1, 1.5) == pytest.approx(
        h.vg_theta(33, .05, .45, .1/h.CM_PER_KPA, 1.5, alpha_units='cm^-1'))
    assert math.isnan(h.vg_theta(33, .05, .45, -1, 1.5))
    assert h.vg_theta(0, .05, .45, .1, 1.5) == .45


def test_published_and_named_legacy_coefficient():
    published = h.saxton_rawls(40, 20, 2, policy='strict')
    legacy = h.saxton_rawls(40, 20, 2, policy='strict', coefficient='alderman_legacy')
    assert published['SDUL'] == pytest.approx(.2741115403008)
    assert legacy['SDUL'] == pytest.approx(.2818211104768)


def test_alderman_keeps_coarse_ten_kpa_when_thirty_three_is_missing():
    from cropmodel_data.soil_ssurgo_alderman import _calc_sdul_measured
    row = dict(sandtotal_r=90, silttotal_r=5, claytotal_r=5,
               wtenthbar_r=12, wthirdbar_r=float('nan'))
    assert _calc_sdul_measured(row) == .12
    row.update(sandtotal_r=40, silttotal_r=40, claytotal_r=20)
    assert _calc_sdul_measured(row) is None


def test_strict_ordering_is_not_a_capacity_floor():
    row = dict(SLLL=.1, SDUL=.11, SSAT=.2)
    assert h.adjust_limits(row, policy='strict') == row
    assert h.adjust_limits(row, policy='legacy')['SDUL'] == pytest.approx(.14)
    with pytest.raises(ValueError, match='require'):
        h.adjust_limits(dict(SLLL=.1, SDUL=.1, SSAT=.2), policy='strict')


def test_unknown_inputs_and_conflicting_source_values_fail():
    with pytest.raises(ValueError, match='requires finite'):
        h.resolve_layer(dict(sand=40, clay=20))
    with pytest.raises(ValueError, match='require'):
        h.resolve_layer(dict(SLLL=.4, SDUL=.2, SSAT=.5))
    with pytest.raises(ValueError, match='coarse-fragment'):
        h.resolve_layer(dict(sand=40, clay=20, soc_pct=1, cfvo=float('nan')))


def test_mapped_retention_requires_basis_and_keeps_suctions_distinct():
    row = dict(wv0010=310, wv0033=250, wv1500=100, SSAT=.45, retention_basis='whole_soil', dul_kpa=10)
    assert h.resolve_layer(row)['SDUL'] == .31
    row['dul_kpa'] = 33
    assert h.resolve_layer(row)['SDUL'] == .25
    del row['retention_basis']
    with pytest.raises(ValueError, match='explicit retention_basis'):
        h.resolve_layer(row)


def test_raster_gap_filling_preserves_supplied_columns():
    from cropmodel_data.soil_raster_common import add_physics_texture
    frame = pd.DataFrame([dict(SLLL=.1, SDUL=.11, SSAT=.3)])
    result = add_physics_texture(frame)
    pd.testing.assert_frame_equal(result[list(h.FIELDS)], frame)


def test_sidecar_binds_values_to_sol(tmp_path):
    import hashlib
    path = tmp_path / 'site.SOL'
    path.write_text('fixture')
    frame = pd.DataFrame([dict(SLLL=.1, SDUL=.2, SSAT=.4, depth_bottom=20)])
    h.write_provenance(frame, path, 'test')
    record = json.loads((tmp_path / 'site.SOL.hydraulics.json').read_text())
    assert record['sol_sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert record['layers'][0]['depth_bottom_cm'] == 20


def test_alderman_scales_volume_fragments_and_records_legacy_floors():
    from cropmodel_data.soil_ssurgo_alderman import _ptf_saxton_sdul
    assert _ptf_saxton_sdul(40,20,2/1.72,1.4,.3) == pytest.approx(.2818211104768*.7)
    raw = dict(SLLL=.1,SDUL=.11,SSAT=.3)
    assert h.alderman_limits(raw, {}, policy='strict')['SDUL'] == .11
    result = h.alderman_limits(raw, {}, policy='legacy')
    record = json.loads(result['hydraulic_provenance'])
    assert record['raw_limits']['SDUL'] == .11
    assert result['SDUL'] == pytest.approx(.14)
    with pytest.raises(ValueError, match='Missing hydraulic'):
        h.alderman_limits({}, {}, policy='legacy')


def test_usda_retention_requires_full_coverage_and_is_not_fragment_scaled():
    from cropmodel_data.soil_ssurgo import _calc_layer_props
    frame = pd.DataFrame(dict(hzdept_r=[0,0],hzdepb_r=[20,20],comppct_r=[50,50],
        claytotal_r=[5,5],sandtotal_r=[90,90],om_r=[1,1],dbthirdbar_r=[1.4,1.4],
        wfifteenbar_r=[5,5],wtenthbar_r=[12,12],wthirdbar_r=[float('nan'),float('nan')]))
    aggregate = _calc_layer_props(frame,0,20)
    result = h.usda_layer(aggregate,90,5,1)
    assert result['SLLL'] == .05
    assert result['SDUL'] == .12
    frame.loc[1,'wtenthbar_r'] = float('nan')
    assert math.isnan(_calc_layer_props(frame,0,20)['wtenthbar_r'])


def test_alderman_profile_preserves_density_convention_and_whole_soil_observations(monkeypatch):
    from pathlib import Path
    from cropmodel_data.soil_ssurgo_alderman import _build_dssat_profile_from_component
    def unused_fallback(*args):
        raise AssertionError("Supplied conductivity must bypass estimation")
    monkeypatch.setattr('cropmodel_data.soil_ssurgo_alderman._ptf_saxton_ssks', unused_fallback)
    horizons = pd.read_csv(Path(__file__).parent/'fixtures/hydraulic_horizon.csv')
    component = pd.Series(dict(cokey='1',mukey='1',compname='Loam',comppct_r=100,
                              albedodry_r=.13,drainage='Well drained',slope_r=2,hydgrp='B'))
    result = _build_dssat_profile_from_component(component,horizons,'TEST',40,-90)['layers'].iloc[0]
    assert result.SLLL == .12
    assert result.SDUL == .25
    assert result.SBDM == 1.1
    assert result.SSAT == pytest.approx(.95*(1-1.4/2.65))
    assert result.SSKS == pytest.approx(3.6)


def test_conductivity_uses_fragment_volume_and_fine_earth_limits():
    matrix = h.saxton_conductivity(.45, .28, .15)
    whole = h.saxton_conductivity(.45*.7, .28*.7, .15*.7, .3)
    assert whole == pytest.approx(matrix*.7/1.15)
    for bad in (-.1, 1., float('nan')):
        with pytest.raises(ValueError, match='fragment'):
            h.saxton_conductivity(.45, .28, .15, bad)
    with pytest.raises(ValueError, match='fine-earth'):
        h.saxton_conductivity(.45, .28, .15, .8)


def test_conductivity_does_not_treat_ten_kpa_dul_as_thirty_three_kpa():
    aggregate = dict(wtenthbar_r=12., wthirdbar_r=10., wfifteenbar_r=5.)
    limits = h.usda_layer(aggregate, 90, 5, 1)
    assert limits['SDUL'] == .12
    assert h.usda_conductivity(aggregate, limits, 90, 5, 1) == pytest.approx(
        h.saxton_conductivity(limits['SSAT'], .1, .05))


def test_alderman_weighted_fallback_keeps_required_texture_fields():
    from cropmodel_data.soil_ssurgo_alderman import _calculate_soil_properties_fallback
    row = pd.DataFrame(dict(hzdept_r=['0'], hzdepb_r=['20'], comppct_r=['100'],
        claytotal_r=['20'], sandtotal_r=['40'], om_r=['2'], dbthirdbar_r=['1.4']))
    result = _calculate_soil_properties_fallback(row, 0, 20)
    assert result['silt_pct'] == 40
    assert result['depth_range'] == '0-20cm'
    row['claytotal_r'] = float('nan')
    assert math.isnan(_calculate_soil_properties_fallback(row, 0, 20)['silt_pct'])


def test_alderman_extreme_retention_oa_or_and_texture_clamp():
    from cropmodel_data.soil_ssurgo_alderman import _build_dssat_profile_from_component

    capped = h.alderman_limits(dict(SLLL=.95, SDUL=.99, SSAT=1.00), {}, policy='legacy')
    assert 0 < capped['SLLL'] <= .94
    assert capped['SLLL'] + .04 <= capped['SDUL'] <= .98
    assert capped['SDUL'] + .02 <= capped['SSAT'] <= 1.00

    horizons = pd.DataFrame([
        dict(hzdept_r=0, hzdepb_r=20, cokey='1', dbovendry_r=float('nan'), dbtenthbar_r=float('nan'),
             dbthirdbar_r=0.45, dbfifteenbar_r=float('nan'), partdensity=2.65,
             wsatiated_r=100, wtenthbar_r=float('nan'), wthirdbar_r=99,
             wfifteenbar_r=95, ksat_r=15, sandtotal_r=5, claytotal_r=80, silttotal_r=40,
             om_r=30, hzname='Oa or', fragvol_r=None),
        dict(hzdept_r=20, hzdepb_r=60, cokey='1', dbovendry_r=float('nan'), dbtenthbar_r=float('nan'),
             dbthirdbar_r=1.40, dbfifteenbar_r=float('nan'), partdensity=2.65,
             wsatiated_r=45, wtenthbar_r=float('nan'), wthirdbar_r=22,
             wfifteenbar_r=10, ksat_r=15, sandtotal_r=40, claytotal_r=20, silttotal_r=40,
             om_r=1.5, hzname='Bt', fragvol_r=0),
        dict(hzdept_r=60, hzdepb_r=100, cokey='1', dbovendry_r=float('nan'), dbtenthbar_r=float('nan'),
             dbthirdbar_r=1.80, dbfifteenbar_r=float('nan'), partdensity=2.65,
             wsatiated_r=10, wtenthbar_r=float('nan'), wthirdbar_r=5,
             wfifteenbar_r=2, ksat_r=float('nan'), sandtotal_r=90,
             claytotal_r=5, silttotal_r=5,
             om_r=0.1, hzname='R', fragvol_r=None),
    ])
    component = pd.Series(dict(cokey='1', mukey='1', compname='Peat', comppct_r=100,
                               albedodry_r=.13, drainage='Very poorly drained', slope_r=1, hydgrp='D'))
    layers = _build_dssat_profile_from_component(component, horizons, 'TEST', 30, -88)['layers']
    assert layers.iloc[0]['SLMH'] == 'Oaor'
    assert layers.iloc[0]['SLCF'] == 0.0
    assert layers.iloc[0]['SLCL'] + layers.iloc[0]['SLSI'] <= 100.0
    assert 0 < layers.iloc[0]['SLLL'] < layers.iloc[0]['SDUL'] < layers.iloc[0]['SSAT'] <= 1.0
    assert layers.iloc[2]['SLCF'] == 99.0


# One Iowa layer (Harps-like, 14.5% organic matter): measured retention, estimated saturation.
WET_LAYER = dict(sand=24.7, clay=25.05, soc_pct=14.5/1.724, SLLL=.2845, SDUL=.3724)


def test_estimated_saturation_stays_within_pore_space():
    """The same values are checked in tests/testthat/test_soil_hydraulics.R."""
    with pytest.warns(UserWarning, match='development domain'):
        assert h.resolve_layer(WET_LAYER)['SSAT'] == pytest.approx(.7980767336)
        result = h.resolve_layer(dict(WET_LAYER, bdod=1.24))
    assert result['SSAT'] == pytest.approx(1 - 1.24/2.65)
    assert (result['SLLL'], result['SDUL']) == (.2845, .3724)
    record = json.loads(result['hydraulic_provenance'])['SSAT']
    assert record['raw_estimate'] == pytest.approx(.7980767336)
    assert record['pore_space'] == pytest.approx(1 - 1.24/2.65) and record['bulk_density'] == 1.24


def test_density_adjusts_estimated_field_capacity_and_scales_fragments():
    loam = dict(sand=40, clay=20, soc_pct=2/1.724)
    plain = h.resolve_layer(loam)
    dense = h.resolve_layer(dict(loam, bdod=1.7))
    pores = 1 - 1.7/2.65
    assert dense['SSAT'] == pytest.approx(pores)
    assert dense['SDUL'] == pytest.approx(plain['SDUL'] - .2*(plain['SSAT'] - pores))
    assert dense['SLLL'] == plain['SLLL']
    stony = h.resolve_layer(dict(loam, bdod=1.7, cfvo=30))
    assert [stony[k] for k in h.FIELDS] == pytest.approx([.7*dense[k] for k in h.FIELDS])
    # A loose layer is never raised, and a supplied saturation is kept.
    assert h.resolve_layer(dict(loam, bdod=1.))['SSAT'] == plain['SSAT']
    assert h.resolve_layer(dict(loam, bdod=1.7, SSAT=.6))['SSAT'] == .6
    assert h.resolve_layer(dict(loam, bdod=1.7, SSAT=.6))['SDUL'] == plain['SDUL']


def test_supplied_field_capacity_above_pore_space():
    row = dict(sand=30, clay=30, soc_pct=1/1.724, SLLL=.2, SDUL=.36, bdod=1.75)
    assert h.resolve_layer(row, policy='legacy')['SSAT'] == pytest.approx(.40)
    with pytest.raises(ValueError, match='require'):
        h.resolve_layer(row, policy='strict')


def _old_iowa_profile(folder):
    """An SSURGO file as written before saturation was limited."""
    from cropmodel_data.soil_ssurgo import _write_sol
    rows = []
    with pytest.warns(UserWarning, match='development domain'):
        for top, bottom, sdul in ((0, 5, .3724), (5, 20, float('nan'))):
            layer = h.resolve_layer(dict(WET_LAYER, SDUL=sdul))
            rows.append(dict(ID='00000170', latitude=42.345, longitude=-93.388, depth_top=top, depth_bottom=bottom,
                clay_pct=25.05, sand_pct=24.7, silt_pct=50.25, om_pct=14.5, bulk_density=1.24, **layer,
                SSKS=h.saxton_conductivity(layer['SSAT'], layer['SDUL'], layer['SLLL'])))
    _write_sol(pd.DataFrame(rows), str(folder))
    return folder / '00000170.SOL'


def test_existing_profiles_are_flagged_and_repaired_offline(tmp_path):
    from cropmodel_data import audit_input_quality, repair_input_quality, soil_file_issue, soil_file_warning
    from cropmodel_data.input_quality import _layers
    path = _old_iowa_profile(tmp_path)
    assert soil_file_issue(path) is None
    assert soil_file_warning(path) == (
        'saturation 0.798 exceeds the 0.532 pore space of bulk density 1.24 at 5 cm')
    audit = audit_input_quality(path, 'soil')
    assert audit['valid'] and {(i['field'], i['severity']) for i in audit['issues']} == {('SSAT', 'warning')}
    result = repair_input_quality(path, 'soil', policy=dict(pore_space=True), in_place=True)
    assert result['published'] and not result['after']['issues'] and soil_file_warning(path) is None
    with pytest.warns(UserWarning, match='development domain'):
        fresh = [h.resolve_layer(dict(WET_LAYER, SDUL=sdul, bdod=1.24)) for sdul in (.3724, float('nan'))]
    for (_, _, row, _), new in zip(_layers(path), fresh):
        assert [row[k] for k in h.FIELDS] == pytest.approx([new[k] for k in h.FIELDS], abs=.0011)
        assert row['SSKS'] == pytest.approx(h.saxton_conductivity(new['SSAT'], new['SDUL'], new['SLLL']), rel=.02)
    again = repair_input_quality(path, 'soil', policy=dict(pore_space=True), in_place=True)
    assert not again['changes']


def test_offline_repair_needs_a_record_that_saturation_was_estimated(tmp_path):
    from cropmodel_data import repair_input_quality, soil_file_warning
    path = _old_iowa_profile(tmp_path)
    (tmp_path / '00000170.SOL.hydraulics.json').unlink()
    original = path.read_bytes()
    assert not repair_input_quality(path, 'soil', policy=dict(pore_space=True), in_place=True)['changes']
    assert path.read_bytes() == original and soil_file_warning(path)
