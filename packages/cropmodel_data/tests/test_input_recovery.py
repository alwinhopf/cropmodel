import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python'))
import subprocess
import pytest
import geopandas as gpd
from shapely.geometry import Point
from cropmodel_data.spatial_fallback import spatial_fallback_provider, repair_fallback_weather, classify_provider_error
from cropmodel_data.weather_validation import is_wth_valid


@pytest.mark.parametrize('missing_original', [False, True])
def test_repair_before_fallback_validation(tmp_path, missing_original):
    grid = gpd.GeoDataFrame({'ID':['A']}, geometry=[Point(-85,32)], crs=4326)
    calls = []
    def provider(gridfile, output_dir, id_col, start_year, end_year):
        calls.append(gridfile.geometry.iloc[0])
        if missing_original and len(calls) == 1:
            return
        from cropmodel_data.weather_format import format_wth_value
        lines = [f'2021{d:03d}' + ''.join(format_wth_value(v,1) for v in [20,15,16,0,10,70,-99]) for d in range(1,366)]
        Path(output_dir).mkdir(exist_ok=True)
        Path(output_dir,'A.WTH').write_text('$WEATHER DATA: test\n@ INSI LAT LONG ELEV TAV AMP REFHT WNDHT\n TEST 32 -85 -99 15 2 -99 -99\n@ DATE SRAD TMAX TMIN RAIN TDEW RH2M WIND\n'+'\n'.join(lines)+'\n')
    settings = dict(enabled=True, mode='nearest_valid', max_candidates=2,
        repair=lambda directory, ids: repair_fallback_weather(directory, ids, dict(repair_weather_temperature_inversions=True, weather_repair_inversion_method='swap', weather_repair_max_inversion_c=2)))
    spatial_fallback_provider(provider,settings)(grid,str(tmp_path),'ID',2021,2021)
    assert len(calls) == (2 if missing_original else 1)
    assert is_wth_valid(tmp_path/'A.WTH',start_year=2021,end_year=2021)


def test_daymet_server_error_splits_years_same_coordinates(monkeypatch):
    import cropmodel_data.weather_daymet as daymet
    calls=[]
    class Response:
        def __init__(self, status, text): self.status_code,self.text=status,text
        def raise_for_status(self):
            if self.status_code>=400: raise RuntimeError('HTTP '+str(self.status_code))
    def get(url, **kw):
        calls.append(url)
        if 'start=1984-01-01&end=1985' in url: return Response(500,'server error')
        year = 1984 if 'start=1984' in url else 1985
        return Response(200, f'year,yday,tmax\n{year},1,20\n')
    monkeypatch.setattr(daymet.requests,'get',get)
    got=daymet._download_daymet(36.08,-77.964,1984,1985)
    assert got.year.tolist()==[1984,1985]
    assert len(calls)==3 and all('lat=36.08&lon=-77.964' in x for x in calls)


def test_polaris_nodata_and_transport_remain_distinct():
    assert classify_provider_error('No usable POLARIS data for any point.')=='no_data'
    assert classify_provider_error('POLARIS connection timed out')=='retryable'


def test_alderman_failed_query_is_not_empty_soil(monkeypatch):
    import cropmodel_data.soil_ssurgo_alderman as a
    def fail(*args,**kwargs): raise ConnectionError('offline')
    monkeypatch.setattr(a.requests,'post',fail)
    with pytest.raises(RuntimeError,match='SDA query failed'):
        a._sda_query('query',max_retries=1)


def test_input_lock_excludes_another_process_and_releases(tmp_path):
    from cropmodel_data.input_lock import acquire_input_lock,release_input_lock
    code='from cropmodel_data.input_lock import acquire_input_lock,release_input_lock; import sys; h=acquire_input_lock(sys.argv[1],0);release_input_lock(h)'
    import os
    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'python'))
    lock=acquire_input_lock(tmp_path)
    try:
        blocked=subprocess.run([sys.executable,'-c',code,str(tmp_path)],env=env,capture_output=True)
        assert blocked.returncode!=0 and b'TimeoutError' in blocked.stderr
    finally: release_input_lock(lock)
    assert subprocess.run([sys.executable,'-c',code,str(tmp_path)],env=env,capture_output=True).returncode==0


def test_daymet_failed_year_does_not_restart_entire_range(monkeypatch):
    import cropmodel_data.weather_daymet as daymet
    calls = []
    class Response:
        status_code = 500
        text = 'server error'
        def raise_for_status(self):
            raise daymet.requests.HTTPError('HTTP 500')
    def get(url, **kwargs):
        calls.append(url)
        return Response()
    monkeypatch.setattr(daymet.requests, 'get', get)
    with pytest.raises(Exception, match='1984-1984'):
        daymet._download_daymet(36.08, -77.964, 1984, 1985, retries=2, backoff=0)
    assert len(calls) == 3
    assert sum('end=1985' in url for url in calls) == 1
