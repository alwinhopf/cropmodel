import json
import pandas as pd
import pytest
from test_payload_builder import general_study
from test_reliability_fixes import result
import acceptance_cases


def test_prepare_all_acceptance_modes_offline(general_study,tmp_path):
    _,weather,soil,spatial,source,templates,mzx=general_study
    common=dict(weather_dir=weather,soil_path=soil,spatial_meta=spatial,source_dir=source,
                point_ids=['00000001','00000002'],treatments=[1],expected_rows_per_treatment=1)
    cases={'seasonal':dict(common,run_mode='experiment',template_path=mzx)}
    for name,phases in [('subfield_four_phase',4),('bioenergy_six_phase',6)]:
        template=templates/(name+'.SQX')
        template.write_text('*TREATMENTS\n'+''.join(f'1 {p} 0 0 Phase\n' for p in range(1,phases+1)))
        cases[name]=dict(common,run_mode='sequence',sequence_start=1,sequence_end=phases,
                         expected_rows_per_treatment=phases,template_path=template)
    prepared=acceptance_cases.prepare(cases,tmp_path/'acceptance')
    assert set(prepared)==set(cases)
    assert all(len(case['shards'])==2 for case in prepared.values())
    with pytest.raises(FileExistsError):acceptance_cases.prepare(cases,tmp_path/'acceptance')


def test_acceptance_compares_domain_metrics_and_dates(tmp_path):
    cloud=tmp_path/'cloud';comp=result(cloud)
    frame=pd.read_csv(cloud/'rows.csv',dtype={'point_id':str})
    frame['crop_code']='MZ';frame['yield_kg_ha']=100.;frame['year_planting']=2020
    frame.to_csv(cloud/'rows.csv',index=False)
    from cloud_io import sha256_file
    comp['output_sha256']=sha256_file(cloud/'rows.csv');(cloud/'completion.json').write_text(json.dumps(comp))
    local=tmp_path/'local.csv';frame.to_csv(local,index=False)
    assert acceptance_cases.compare(local,cloud,['yield_kg_ha','year_planting'])['status']=='passed'
    frame.loc[0,'year_planting']=2021;frame.to_csv(local,index=False)
    with pytest.raises(ValueError,match='Numerical'):acceptance_cases.compare(local,cloud,['year_planting'])


@pytest.mark.parametrize('value', [float('nan'), float('inf'), -float('inf')])
def test_matching_missing_or_infinite_values_are_not_numerical_evidence(tmp_path, value):
    cloud=tmp_path/'cloud';comp=result(cloud)
    frame=pd.read_csv(cloud/'rows.csv',dtype={'point_id':str})
    frame['crop_code']='MZ';frame['yield_kg_ha']=value
    frame.to_csv(cloud/'rows.csv',index=False)
    from cloud_io import sha256_file
    comp['output_sha256']=sha256_file(cloud/'rows.csv')
    (cloud/'completion.json').write_text(json.dumps(comp))
    local=tmp_path/'local.csv';frame.to_csv(local,index=False)
    with pytest.raises(ValueError,match='nonfinite'):
        acceptance_cases.compare(local,cloud,['yield_kg_ha'])


@pytest.mark.parametrize('kwargs', [dict(metrics=[]), dict(metrics=['x','x']),
    dict(metrics=['x'],rtol=float('inf')),dict(metrics=['x'],atol=-1)])
def test_acceptance_requires_metrics_and_bounded_tolerances(tmp_path, kwargs):
    with pytest.raises(ValueError):
        acceptance_cases.compare(tmp_path/'local.csv',tmp_path/'cloud',**kwargs)
