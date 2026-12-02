from pathlib import Path
import pytest
from cropmodel_data.input_quality import repair_input_quality

def wth(p, rows):
 p.write_text('@ DATE SRAD TMAX TMIN RAIN TDEW RH2M WIND\n'+'\n'.join(rows)+'\n')

def test_repeatable_in_place_backup(tmp_path):
 p=tmp_path/'a.WTH';wth(p,['2001001 0 0 0 0 1 -99 -99','2001002 10 20 10 0 10 -99 -99'])
 raw=p.read_bytes();policy=dict(zero_temperature_pair=True,radiation_floor=True,dewpoint_cap=True)
 r=repair_input_quality(p,'weather',policy=policy,in_place=True)
 assert r['published'] and len(r['changes'])==3
 assert Path(r['backup']).read_bytes()==raw
 repaired=p.read_bytes()
 r2=repair_input_quality(p,'weather',policy=policy,in_place=True)
 assert r2['published'] and not r2['changes'] and p.read_bytes()==repaired

def test_no_missing_radiation_fabrication(tmp_path):
 p=tmp_path/'a.WTH';wth(p,['2001001 -99 20 10 0 -99 -99 -99'])
 raw=p.read_bytes();r=repair_input_quality(p,'weather',policy={'radiation_floor':True},in_place=True)
 assert not r['published'] and p.read_bytes()==raw

def test_linear_only_isolated_hole(tmp_path):
 p=tmp_path/'a.WTH';wth(p,['2001001 10 20 10 0 -99 -99 -99','2001002 -99 20 10 0 -99 -99 -99','2001003 30 20 10 0 -99 -99 -99'])
 r=repair_input_quality(p,'weather',policy={'interpolate_single_missing':True},in_place=True)
 assert r['published'] and r['changes'][0]['new']==20

def test_dry_run_no_mutation(tmp_path):
 p=tmp_path/'a.WTH';wth(p,['2001001 0 20 10 0 -99 -99 -99'])
 raw=p.read_bytes();r=repair_input_quality(p,'weather',policy={'radiation_floor':True},in_place=True,dry_run=True)
 assert not r['published'] and r['changes'] and p.read_bytes()==raw
 assert len(list(tmp_path.iterdir()))==1

def test_policy_typo_rejected(tmp_path):
 p=tmp_path/'a.WTH';wth(p,['2001001 0 20 10 0 -99 -99 -99'])
 with pytest.raises(ValueError):repair_input_quality(p,'weather',policy={'radiaton_floor':True},in_place=True)

def soil(p, layers):
 header='@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF  SLNI  SLHW  SLHB  SCEC  SADC'
 rows=[]
 for depth,ll,dul,sat,bd,oc,clay,silt,cf in layers:
  vals=['-99',str(ll),str(dul),str(sat),'1','1',str(bd),str(oc),str(clay),str(silt),str(cf),'-99','7','-99','10','-99']
  rows.append(f'{depth:6d}'+' '+' '.join(v.rjust(5) for v in vals))
 p.write_text('*TEST\n'+header+'\n'+'\n'.join(rows)+'\n')

def test_soil_explicit_policy_and_idempotence(tmp_path):
 p=tmp_path/'a.SOL';soil(p,[(20,.1,.2,.21,.3,1,70,40,-99),(40,-99,-99,-99,1,1,20,30,95)])
 policy=dict(truncate_bedrock=True,normalize_texture=True,saturation_gap=True,bulk_density_floor=True)
 r=repair_input_quality(p,'soil',policy=policy,in_place=True)
 assert r['published'] and r['after']['valid']
 assert {x['field'] for x in r['changes']}=={'LAYER','SLCL','SLSI','SSAT','SBDM'}
 assert not repair_input_quality(p,'soil',policy=policy,in_place=True)['changes']

def test_all_bedrock_is_not_a_valid_empty_profile(tmp_path):
 p=tmp_path/'a.SOL';soil(p,[(20,-99,-99,-99,1,1,20,30,95)])
 original=p.read_bytes()
 with pytest.raises(ValueError,match='entire profile'):
  repair_input_quality(p,'soil',policy={'truncate_bedrock':True},in_place=True)
 assert p.read_bytes()==original

def test_hurricane_acceptance_boundary(tmp_path):
 from cropmodel_data.input_quality import audit_input_quality
 p=tmp_path/'a.WTH';wth(p,['2001001 10 20 10 1000 -99 -99 -99'])
 assert audit_input_quality(p,'weather')['valid']
 wth(p,['2001001 10 20 10 1000.1 -99 -99 -99'])
 assert not audit_input_quality(p,'weather')['valid']

def test_dataset_donor_overlay_and_summary_reject_garbage(tmp_path):
 from cropmodel_data import repair_input_dataset
 src=tmp_path/'src.WTH';rain=tmp_path/'rain.WTH';dest=tmp_path/'dest.WTH'
 wth(src,['2001001 10 20 10 0 -99 -99 -99']);wth(rain,['2001001 10 20 10 12 -99 -99 -99'])
 manifest=[dict(operation='weather_copy_or_overlay',source=str(src),rain_source=str(rain),target=str(dest))]
 result=repair_input_dataset(manifest,dry_run=False)
 assert result['valid'] and dest.exists()
 from cropmodel_data.weather_repair import _parse_wth
 assert _parse_wth(dest)[3].RAIN.iloc[0]==12
 bad=tmp_path/'bad.SOL';bad.write_text('*BAD\n'+'garbage '*100)
 report=repair_input_dataset([dict(operation='soil_summary',sources=[str(bad)],ids=['BAD'],target=str(tmp_path/'map.CSV'))],dry_run=False)
 assert not report['valid'] and not (tmp_path/'map.CSV').exists()

def test_daymet_calendar_statistics_and_second_pass(tmp_path):
 import pandas as pd
 from cropmodel_data.weather_repair import _parse_wth
 p=tmp_path/'daymet.WTH'
 dates=pd.date_range('2000-01-01','2000-12-30')
 p.write_text('$WEATHER DATA: Daymet\n@ INSI      LAT      LONG  ELEV   TAV   AMP REFHT WNDHT\n DMET   25.3975  -80.5574   -99  -9.0  -9.0   -99   -99\n@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND\n'+'\n'.join(f'{d.strftime("%Y%j")} 10 20 10 0 -99 -99 -99' for d in dates)+'\n')
 policy=dict(daymet_calendar=True,temperature_statistics=True)
 r=repair_input_quality(p,'weather',policy=policy,in_place=True)
 assert r['published'] and len(_parse_wth(p)[3])==366
 assert {x['field'] for x in r['changes']}=={'DATE','TAV','AMP'}
 assert not repair_input_quality(p,'weather',policy=policy,in_place=True)['changes']

def test_local_chirps_and_transfer_summary(tmp_path):
 import numpy as np
 import xarray as xr
 from cropmodel_data import repair_input_dataset
 nc=tmp_path/'rain.nc';csv=tmp_path/'rain.csv'
 xr.Dataset({'precip':(('time','latitude','longitude'),np.array([[[2.]],[[3.]]]))},coords={'time':np.array(['2001-01-01','2001-01-02'],dtype='datetime64[ns]'),'latitude':[30.],'longitude':[-90.]}).to_netcdf(nc)
 r=repair_input_dataset([dict(operation='extract_local_chirps',sources=[str(nc)],points=[dict(id='TEST',latitude=30.,longitude=-90.,target=str(csv))])],dry_run=False)
 assert r['valid'] and '2001001,2.0' in csv.read_text()
 src=tmp_path/'soil.SOL';soil(src,[(20,.1,.2,.4,1.3,1,20,30,-99)])
 dest=tmp_path/'combined.SOL';summary=tmp_path/'summary.CSV'
 r=repair_input_dataset([dict(operation='soil_transfer',source=str(src),target=str(dest),ids=['TEST']),dict(operation='soil_summary',sources=[str(dest)],ids=['TEST','MISSING'],target=str(summary),schema='layers')],dry_run=False)
 assert r['valid'] and 'TEST' in summary.read_text()
 assert r['results'][1]['report']['evidence']['missing']==['MISSING']

def test_no_implicit_temperature_swap(tmp_path):
 p=tmp_path/'a.WTH';wth(p,['2001001 10 0 40 0 -99 -99 -99'])
 original=p.read_bytes()
 r=repair_input_quality(p,'weather',policy={'zero_temperature_pair':True},in_place=True)
 assert not r['published'] and p.read_bytes()==original

def test_soil_repair_provenance_hash(tmp_path):
 import hashlib,json
 p=tmp_path/'a.SOL';soil(p,[(20,.1,.2,.4,.3,1,20,30,-99)])
 r=repair_input_quality(p,'soil',policy={'bulk_density_floor':True},in_place=True)
 side=json.loads(Path(str(p)+'.hydraulics.json').read_text())
 assert side['sol_sha256']==hashlib.sha256(p.read_bytes()).hexdigest()
 assert not side['original_provenance_available']

def test_unaffected_weather_precision_preserved(tmp_path):
 p=tmp_path/'a.WTH'
 row='2001001'+''.join(f'{x:6.3f}' for x in [0,20.123,10.321,0,5,60,10])
 wth(p,[row]);r=repair_input_quality(p,'weather',policy={'radiation_floor':True},in_place=True)
 assert r['published']
 fixed=p.read_text().splitlines()[1]
 assert fixed[13:]==row[13:]


def test_soil_repair_handles_slmh_oa_or_missing_sbdm_negative_silt_and_world_site(tmp_path):
 p = tmp_path / '00309734.SOL'
 p.write_text(
  '*SOILS: test\n\n'
  '*00309734    SSURGO      -99     150 SSURGO Alderman profile\n'
  '@SITE        COUNTRY          LAT     LONG SCS FAMILY\n'
  ' 00309734    World            28.427   -99.055 \n'
  '@ SCOM  SALB\n'
  '    BN   .13\n'
  '@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF\n'
  '     5 Oa or  .120  .250  .255  0.01  1.20   -99  1.50  80.0  30.0    99\n'
  '    20 A, AB  .120  .250  .420  0.80  1.20  0.30  1.00  30.0  -0.2     0\n'
  '    40    Cg  .120  .250  .420  0.60  1.20  0.29 34.00  15.0  20.0     0\n'
  '   150     R   -99   -99   -99  0.01  0.00   -99   -99   -99   -99    99\n',
  encoding='utf-8',
 )
 policy = {
  'truncate_bedrock': True,
  'normalize_texture': True,
  'saturation_gap': True,
  'bulk_density_floor': True,
  'site_spacing': True,
  'compact_slmh': True,
 }
 r = repair_input_quality(p, 'soil', policy=policy, in_place=True)
 assert r['published'] and r['after']['valid']
 lines = p.read_text(encoding='utf-8').splitlines()
 assert lines[2].split()[3] == '40'
 assert float(lines[4][25:33]) == 28.427
 assert float(lines[4][34:42]) == -99.055
 hdr = lines[7].split()
 rows = [line.split() for line in lines[8:]]
 assert len(rows) == 3
 assert rows[0][hdr.index('SLMH') - 1] == 'Oaor'
 assert rows[1][hdr.index('SLMH') - 1] == 'A,AB'
 assert float(rows[0][hdr.index('SLCF') - 1]) == 0.0
 assert float(rows[0][hdr.index('SRGF') - 1]) == 1.0
 assert float(rows[0][hdr.index('SBDM') - 1]) == 1.40
 assert float(rows[1][hdr.index('SBDM') - 1]) == 0.80
 assert float(rows[2][hdr.index('SBDM') - 1]) == 0.40
 assert float(rows[0][hdr.index('SSAT') - 1]) >= float(rows[0][hdr.index('SDUL') - 1]) + 0.02
 assert float(rows[0][hdr.index('SLCL') - 1]) + float(rows[0][hdr.index('SLSI') - 1]) <= 100.0
 assert float(rows[1][hdr.index('SLSI') - 1]) == 0.0


def test_soil_repair_preserves_already_aligned_soilgrids_10k_site(tmp_path):
 p = tmp_path / 'sg10k.SOL'
 orig_site = ' -99              US       24.708  -81.291     HC_GEN0011'
 p.write_text(
  '*00003893    USA   SandClayL   200    ISRIC soilgrids + HC27\n'
  '@SITE        COUNTRY          LAT     LONG SCS Family\n'
  f'{orig_site}\n'
  '@ SCOM  SALB\n'
  '    BK  0.10\n'
  '@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF\n'
  '     5     A  .150  .261  .404  1.00  0.82  1.30 10.34  24.8  26.8   -99\n',
  encoding='utf-8',
 )
 r = repair_input_quality(p, 'soil', policy={'site_spacing': True}, in_place=True)
 assert r['changes'] == []
 assert p.read_text(encoding='utf-8').splitlines()[2] == orig_site
