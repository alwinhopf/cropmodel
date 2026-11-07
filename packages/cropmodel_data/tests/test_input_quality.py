from pathlib import Path
import pytest
from cropmodel_data.input_quality import audit_input_quality, repair_input_quality

def weather(path, radiation, dates=None):
    dates=dates or [f"2001{i+1:03d}" for i in range(len(radiation))]
    path.write_text("@ DATE SRAD TMAX TMIN RAIN TDEW RH2M WIND\n"+"\n".join(f"{d} {v} 25 15 0 -99 -99 -99" for d,v in zip(dates,radiation))+"\n")

def test_check_only_and_opt_in_repair(tmp_path):
    p=tmp_path/'x.WTH';weather(p,[10,0,30]);original=p.read_bytes()
    assert not audit_input_quality(p,'weather')['valid']
    assert p.read_bytes()==original
    result=repair_input_quality(p,'weather',tmp_path/'fixed.WTH')
    assert result['after']['valid'] and result['changes'][0]['new']==20
    assert p.read_bytes()==original

def test_invalid_donors_not_used(tmp_path):
    p=tmp_path/'x.WTH';weather(p,[-4,0,2])
    result=repair_input_quality(p,'weather',tmp_path/'fixed.WTH')
    assert not result['after']['valid'] and not result['changes']

def test_calendar_adjacency(tmp_path):
    p=tmp_path/'x.WTH';weather(p,[10,0,30],['2001001','2001003','2001009'])
    with pytest.raises(ValueError,match='date coverage'):
        repair_input_quality(p,'weather',tmp_path/'fixed.WTH')
    assert not (tmp_path/'fixed.WTH').exists()

def test_rain_is_opt_in(tmp_path):
    p=tmp_path/'x.WTH';weather(p,[10]*3)
    p.write_text(p.read_text().replace('2001002 10 25 15 0','2001002 10 25 15 -99'))
    assert not repair_input_quality(p,'weather',tmp_path/'a.WTH')['after']['valid']
    assert repair_input_quality(p,'weather',tmp_path/'b.WTH',repair_rain=True)['after']['valid']

def test_soil_texture_and_density(tmp_path):
    p=tmp_path/'x.SOL'
    header='@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF  SLNI  SLHW  SLHB  SCEC  SADC'
    vals=['-99','.1','.2','.4','1','1','1.3','1','100','100','-99','-99','7','-99','10','-99']
    p.write_text('*TEST\n'+header+'\n'+f'{20:6d}'+' '+ ' '.join(v.rjust(5) for v in vals)+'\n')
    report=audit_input_quality(p,'soil')
    assert any(x['field']=='TEXTURE' for x in report['issues'])
    result=repair_input_quality(p,'soil',tmp_path/'fixed.SOL')
    assert not result['after']['valid'] and not result['changes']
