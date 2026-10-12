import dataclasses
import json
import sys
from pathlib import Path
import pandas as pd
import pytest
from cropmodel_runtime import RunSpec, run, daycent_mapping, write_daycent_schedule
from cropmodel_runtime.daycent import read_report


def native_fixture(tmp_path):
    template = tmp_path / 'template'; template.mkdir()
    for name in ('eq', 'history', 'experiment'):
        (template / (name+'.sch')).write_text('native schedule fixture')
    (template / 'crop.100').write_text('C6 corn\n2.5 PRDX(1)\n')
    script = template / 'fixture.py'
    script.write_text("""import sys
from pathlib import Path
p=sys.argv[sys.argv.index('-N')+1]
if '-e' in sys.argv: assert Path(sys.argv[sys.argv.index('-e')+1]+'.bin').is_file()
Path(p+'.bin').write_text(Path('crop.100').read_text())
Path('harvest.csv').write_text('time,dayofyr,cgrain,crpval\\n2000.5,180,10,C620\\n2000.9,300,12,C620\\n')
print('Execution success.')
""")
    mapping = dict(kind='event',variable='grain',table='harvest.csv',column='cgrain',date_column='date',cycle_column='year',unit='g C/m2')
    spec = RunSpec('daycent','fixture',str(template),'experiment.sch',[sys.executable,str(script)],[mapping],
        parameters=[dict(name='growth',lower=1,upper=4,target=dict(file='crop.100',field='PRDX(1)',code='C6'))],theta={'growth':3},
        options={'continuous':True,'initialization':[{'schedule':'eq.sch','output_prefix':'eq'},
                    {'schedule':'history.sch','output_prefix':'history','restart':'eq'}], 'restart':'history'})
    return spec


def test_initialization_chain_patches_all_stages_and_caches(tmp_path):
    spec = native_fixture(tmp_path)
    result = run(spec, tmp_path/'cache')
    assert result.status == 'success', result.message
    for prefix in ('eq','history','simulation'):
        assert '3 PRDX(1)' in (Path(result.run_dir)/(prefix+'.bin')).read_text()
    assert len(list(Path(result.run_dir).glob('stage-*.log'))) == 3
    assert len(result.records) == 2
    assert run(spec,tmp_path/'cache').status == 'cached'
    assert run(dataclasses.replace(spec,theta={'growth':2}),tmp_path/'cache').fingerprint != result.fingerprint


def test_unsafe_restart_and_forward_dependency_rejected(tmp_path):
    spec = native_fixture(tmp_path)
    options = {**spec.options,'restart':'simulation'}
    assert run(dataclasses.replace(spec, options=options),tmp_path/'cache').status == 'error'
    options = {**spec.options,'initialization':[dict(schedule='eq.sch',output_prefix='eq',restart='history')]}
    assert run(dataclasses.replace(spec,options=options),tmp_path/'cache').status == 'error'


def test_native_failure_in_equilibrium_cannot_use_stale_state(tmp_path):
    spec = native_fixture(tmp_path)
    script = Path(spec.command[1]); script.write_text("print('Abnormal Termination')\n")
    (Path(spec.template_dir)/'eq.bin').write_bytes(b'stale')
    result = run(spec,tmp_path/'cache')
    assert result.status == 'error' and 'eq failed' in result.message
    assert not (Path(result.run_dir)/'eq.bin').exists()


def test_native_sitepar_and_soil_layer_calibration_targets(tmp_path):
    from cropmodel_data import write_daycent_soil, read_daycent_soil
    from cropmodel_runtime.daycent import DayCentAdapter, patch_parameter
    spec=native_fixture(tmp_path)
    work=Path(spec.template_dir)
    (work/'sitepar.in').write_text('0.5 / reflec reflectivity\n')
    patch_parameter(work/'sitepar.in','reflec',.3)
    assert (work/'sitepar.in').read_text()=='0.3 / reflec reflectivity\n'
    profile=pd.DataFrame(dict(top_mm=[0],bottom_mm=[20],bulk_density_g_cm3=[1.2],dul=[.3],ll15=[.1],
        evaporation_fraction=[1],root_fraction=[1],sand_fraction=[.4],clay_fraction=[.2],
        organic_matter_fraction=[.02],minimum_water_adjustment=[.01],ksat_cm_s=[.001],ph=[6.5]))
    write_daycent_soil(profile,work/'soils.in')
    spec.parameters=[dict(name='ph',lower=4,upper=8,target=dict(file='soils.in',layer=1,field='ph'))]
    spec.theta={'ph':7}
    DayCentAdapter().prepare(spec,work)
    assert read_daycent_soil(work/'soils.in').ph.iloc[0]==7


def test_management_rotation_uses_explicit_native_header_and_same_day_order(tmp_path):
    header=tmp_path/'header.sch'; header.write_text('1 Start\n2 End\nsite.100 Site\n0 Label\nYear Month Option\n')
    schedule=tmp_path/'rotation.sch'
    write_daycent_schedule(header,schedule,2000,2001,'site.100','weather.wth',[
        {'date':'2000-02-29','operation':'crop','code':'C6'},
        {'date':'2000-02-29','operation':'plant'},
        {'date':'2000-09-01','operation':'harvest','code':'G'}])
    text=schedule.read_text()
    assert '   1   60 CROP C6\n   1   60 PLTM' in text and '-999 -999 X' in text
    with pytest.raises(ValueError): write_daycent_schedule(header,schedule,2000,2001,'site.100','weather.wth',[{'year':1,'day':2,'operation':'fertilize'}])


def test_list_report_and_explicit_carbon_and_gas_units(tmp_path):
    path=tmp_path/'stocks.lis'; path.write_text("simulation.bin\n time crpval somsc\n\n2000.92 'C620' 3000\n")
    frame=read_report(path)
    assert frame.year.iloc[0] == 2000 and frame.crpval.iloc[0] == 'C620'
    with pytest.raises(ValueError): daycent_mapping('yield','harvest.csv','cgrain','g C/m2','event')
    assert daycent_mapping('yield','harvest.csv','cgrain','g C/m2','event',carbon_fraction=.4)['scale'] == 25
    with pytest.raises(ValueError): daycent_mapping('soil_organic_carbon','stocks.lis','somsc','g C/m2','seasonal')
    assert daycent_mapping('n2o','n.out','flux','g N/m2','daily')['scale'] == pytest.approx(10*44/28)


def test_annual_aggregation_rejects_incomplete_year(tmp_path):
    from cropmodel_runtime.adapters import _records
    mapping=dict(kind='seasonal',variable='n2o',table='n.out',column='flux',cycle_column='year',unit='kg N/ha',
                 aggregate={'method':'sum','group_by':['year'],'require_full_year':True})
    spec=native_fixture(tmp_path); spec.mappings=[mapping]
    frame=pd.DataFrame({'date':pd.date_range('2000-01-01','2000-12-31'),'year':2000,'flux':1})
    assert _records(spec,{'n.out':frame})[0]['value'] == 366
    with pytest.raises(ValueError,match='Incomplete'): _records(spec,{'n.out':frame.iloc[:-1]})


def test_binary_postprocessor_preserves_model_log(tmp_path):
    spec=native_fixture(tmp_path)
    script=Path(spec.template_dir)/'list.py'
    script.write_text("#!/usr/bin/env python3\n")
    # Use Python as the postprocessor with an executable wrapper on POSIX only.
    if sys.platform == 'win32': pytest.skip('native postprocessor covered by revision-491 integration tool')
    script.write_text(f'#!{sys.executable}\nimport sys\nfrom pathlib import Path\nPath(sys.argv[2]+".lis").write_text("simulation.bin\\n time somsc\\n2000.92 4000\\n")\n')
    script.chmod(0o755)
    (Path(spec.template_dir)/'vars.txt').write_text('somsc\n')
    spec.options.update(list_executable=str(script),list_reports=[dict(output_prefix='stocks',variables_file='vars.txt')])
    spec.mappings=[dict(kind='seasonal',variable='soc',table='stocks.lis',column='somsc',cycle_column='year',unit='g C/m2')]
    result=run(spec,tmp_path/'cache')
    assert result.status == 'success', result.message
    assert result.records[0]['value'] == 4000
