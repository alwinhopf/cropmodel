"""Behavioral contracts for native DayCent staging, parameter records and reports."""
import sys
from pathlib import Path
import pytest
from cropmodel_runtime import RunSpec, run
from cropmodel_runtime.daycent import patch_parameter, clone_crop, read_report


def test_parameter_edit_is_scoped_and_preserves_other_records(tmp_path):
    path=tmp_path/'crop.100'
    path.write_text('CAN canola\n2.5 PRDX(1)\n0.3 HIMAX\nCOT cotton\n1.5 PRDX(1)\n')
    clone_crop(path,'CAN','CAR','reconstructed carinata')
    patch_parameter(path,'PRDX(1)',3.25,'CAR')
    assert 'CAN canola\n2.5 PRDX(1)' in path.read_text()
    assert 'COT cotton\n1.5 PRDX(1)' in path.read_text()
    assert 'CAR reconstructed carinata\n3.25 PRDX(1)' in path.read_text()
    with pytest.raises(ValueError):patch_parameter(path,'MISSING',1.,'CAR')


def spec_fixture(tmp_path,success=True):
    template=tmp_path/'template';template.mkdir()
    (template/'experiment.sch').write_text('fixture schedule')
    (template/'crop.100').write_text('CAR carinata\n2.5 PRDX(1)\n')
    script=template/'simulator.py'
    script.write_text("from pathlib import Path\n"+
        "Path('simulation.bin').write_bytes(b'fixture')\n"+
        "Path('harvest.csv').write_text('time,dayofyr,cgrain\\n2016.33,139,0\\n')\n"+
        f"print({'Execution success.' if success else 'Abnormal Termination'!r})\n")
    return RunSpec('daycent','fixture',str(template),'experiment.sch',[sys.executable,str(script)],
        [dict(kind='event',variable='seed',table='harvest.csv',column='cgrain',date_column='date',unit='g C/m2')])


def test_valid_zero_yield_and_cache(tmp_path):
    spec=spec_fixture(tmp_path)
    first=run(spec,tmp_path/'cache');second=run(spec,tmp_path/'cache')
    assert first.status=='success' and second.status=='cached'
    assert first.records[0]['value']==0
    assert first.records[0]['date']=='2016-05-18'


def test_fortran_zero_exit_failure_is_not_cached(tmp_path):
    spec=spec_fixture(tmp_path,False)
    assert run(spec,tmp_path/'cache').status=='error'
    assert run(spec,tmp_path/'cache').status=='error'


def test_day_of_year_calendar_and_invalid_date(tmp_path):
    report=tmp_path/'bio.out'
    report.write_text('time dayofyr aglivc\n2016.92 366 4\n')
    assert read_report(report).date.iloc[0].date().isoformat()=='2016-12-31'
    report.write_text('time dayofyr aglivc\n2015.92 366 4\n')
    with pytest.raises(ValueError):read_report(report)
