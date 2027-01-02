"""Offline regression cases discovered during the November live-provider audit."""
import json
import sys
import zipfile
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest


def era5_archive(path, fault=None):
    dates = pd.date_range('2020-01-01', periods=24, freq='h')
    groups = [dict(t2m=290., d2m=280.), dict(u10=3., v10=4.),
              dict(tp=.001), dict(ssrd=1e6)]
    with zipfile.ZipFile(path, 'w') as archive:
        for i, variables in enumerate(groups):
            df = pd.DataFrame(dict(valid_time=dates, latitude=31., longitude=-83., **variables))
            if i == 1:
                df = df.iloc[::-1]  # Joining must use timestamps, never row order.
                if fault == 'duplicate': df = pd.concat([df, df.iloc[:1]])
                if fault == 'coverage': df = df.iloc[:-1]
                if fault == 'location': df['latitude'] = 32.
            archive.writestr(f'group{i}.csv', df.to_csv(index=False))


def test_era5_current_cds_archive_and_daily_units(tmp_path):
    from cropmodel_data.weather_era5land import _read_era5_land_hourly_csv, _aggregate_era5_land_to_daily
    path = tmp_path/'download.csv'  # Actual response is ZIP despite requested CSV.
    era5_archive(path)
    hourly = _read_era5_land_hourly_csv(path)
    assert len(hourly) == 24 and hourly.DATETIME_UTC.is_monotonic_increasing
    daily, before, after = _aggregate_era5_land_to_daily(hourly, '2020-01-01', '2020-01-01')
    np.testing.assert_allclose(daily[['SRAD', 'RAIN', 'TMAX', 'TMIN', 'WIND']].iloc[0],
                               [24., 24., 16.85, 16.85, 5.])
    assert not any(before.values()) and not any(after.values())


@pytest.mark.parametrize('fault,match', [('duplicate','duplicate'),('coverage','coverage'),('location','coordinates')])
def test_era5_rejects_inconsistent_groups(tmp_path, fault, match):
    from cropmodel_data.weather_era5land import _read_era5_land_hourly_csv
    path=tmp_path/'archive.csv'; era5_archive(path, fault)
    with pytest.raises(ValueError, match=match): _read_era5_land_hourly_csv(path)


def test_era5_request_uses_current_date_range(tmp_path, monkeypatch):
    import cropmodel_data.weather_era5land as e
    calls=[]
    monkeypatch.setitem(sys.modules, 'cdsapi', SimpleNamespace())
    monkeypatch.setattr(e, 'make_cds_client', lambda _: SimpleNamespace(retrieve=lambda *args: calls.append(args)))
    e._download_era5_land_point_csv(31.,-83.,'2019-01-01','2021-12-31',str(tmp_path/'a.csv'))
    assert calls[0][1]['date'] == ['2019-01-01/2021-12-31']


def test_usda_saturation_preserves_source_for_organic_soil():
    from cropmodel_data.soil_hydraulics import usda_layer
    row=dict(wfifteenbar_r=15., wthirdbar_r=52., wsatiated_r=64., bulk_density=.29)
    result=usda_layer(row,12.,15.,60.)
    np.testing.assert_allclose([result[k] for k in ['SLLL','SDUL','SSAT']], [.15,.52,.64])
    provenance=json.loads(result['hydraulic_provenance'])
    assert provenance['SSAT']['method']=='supplied'
    assert provenance['SSAT']['input_method']=='NRCS_wsatiated_r'
    with pytest.raises(ValueError): usda_layer(dict(row,wsatiated_r=40.),12.,15.,60.)


def test_usda_saturation_requires_complete_horizon_coverage():
    from cropmodel_data.soil_ssurgo import _calc_layer_props
    frame=pd.DataFrame(dict(hzdept_r=[0,10],hzdepb_r=[10,20],comppct_r=100,
        claytotal_r=20,sandtotal_r=40,om_r=2,dbthirdbar_r=1.4,wsatiated_r=[40,60]))
    assert _calc_layer_props(frame,0,20)['wsatiated_r']==50
    frame.loc[1,'wsatiated_r']=np.nan
    assert np.isnan(_calc_layer_props(frame,0,20)['wsatiated_r'])


def test_chirps_cog_day_is_opened_once_for_all_points_in_date_order(tmp_path, monkeypatch):
    import cropmodel_data.weather_chirps_v3 as c
    import time
    from datetime import date
    opened=[]
    def day(url,lons,lats):
        opened.append(url)
        first='.01.01.' in url
        time.sleep(.05 if first else 0)      # the first day answers last
        return np.array([1.,10.]) if first else np.array([2.,np.nan])
    monkeypatch.setattr(c,'_cog_dates_for_year',lambda *a:[date(2020,1,1),date(2020,1,2)])
    monkeypatch.setattr(c,'_fetch_cog_day',day)
    result=c._extract_chirps_v3_rain_remote_cog(['P','Q'],[31.,32.],[-83.,-84.],2020,2020,'rnl','final',str(tmp_path))
    assert len(opened)==2
    assert result['P'].to_dict()=={'2020001':1.,'2020002':2.} and result['Q'].to_dict()=={'2020001':10.}
    monkeypatch.setattr(c,'_extract_cog_days',lambda *a:pytest.fail('Valid cache should be reused'))
    assert c._extract_chirps_v3_rain_remote_cog(['P'],[31.],[-83.],2020,2020,'rnl','final',str(tmp_path))['P'].tolist()==[1.,2.]


def test_ghcn_inventory_excludes_rain_only_and_old_stations():
    from cropmodel_data.weather_ghcn import _inventory_eligible
    def line(sid, element, first, last):
        return f'{sid:11s} {31.:8.4f} {-83.:9.4f} {element:4s} {first:4d} {last:4d}'
    lines = [line('RAIN', 'PRCP', 1900, 2025)]
    for sid, last in [('OLD',2018),('GOOD',2025)]:
        lines.extend(line(sid, v, 1950, last) for v in ['TMAX','TMIN','PRCP'])
    lines.extend(['invalid',line('PARTIAL','TMAX',1950,2025)])
    assert _inventory_eligible(lines,2019,2021)=={'GOOD'}


def test_chirps_retries_read_failure_but_not_successful_nodata(monkeypatch):
    import rasterio
    import time
    from cropmodel_data.weather_chirps_v3 import _fetch_cog_day
    calls=[]
    class Raster:
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def sample(self,*args): return iter([[-9999.]])
    def open_raster(*args):
        calls.append(1)
        if len(calls)==1: raise OSError('temporary HTTP read failure')
        return Raster()
    monkeypatch.setattr(rasterio,'open',open_raster)
    monkeypatch.setattr(time,'sleep',lambda _:None)
    assert np.isnan(_fetch_cog_day('https://example.test/day.cog',[-83.],[31.])).all()
    assert len(calls)==2
