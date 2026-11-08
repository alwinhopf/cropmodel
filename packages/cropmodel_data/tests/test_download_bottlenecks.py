import numpy as np
import pandas as pd
import pytest
import xarray as xr
from cropmodel_data import weather_nasapower_chirps as hybrid
from cropmodel_data.weather_repair import _parse_daily_rows, _parse_wth
from cropmodel_data.weather_gridmet import _gridmet_calendar
from cropmodel_data.provider_retry import provider_retry, ProviderConnectivityError


def wth(path, rows=2):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["$WEATHER DATA: NASA-POWER (Point ID: p)",
             "@ INSI LAT LONG ELEV TAV AMP REFHT WNDHT",
             " NASA 32.0000 -90.0000 -99 20 10 2 2",
             "@ DATE SRAD TMAX TMIN RAIN TDEW RH2M WIND"]
    lines += [f"2024{i:03d}" + "".join(f"{v:6.1f}" for v in [20,30,10,1,5,50,172.8]) for i in range(1,rows+1)]
    path.write_text("\n".join(lines)+"\n")


def test_calendar_metadata(tmp_path):
    path = tmp_path / "calendar.nc"
    xr.Dataset({"pr": ("day", np.zeros(366))}, coords={"day": pd.date_range("1984-01-01", periods=366)}).to_netcdf(path)
    with xr.open_dataset(path) as ds:
        assert _gridmet_calendar(ds, "day").equals(pd.date_range("1984-01-01", periods=366))
    for dates in [["1984-01-01", "1984-01-01"], ["1984-01-01T12:00", "1984-01-02T12:00"]]:
        with pytest.raises(ValueError):
            _gridmet_calendar(xr.Dataset(coords={"day":pd.to_datetime(dates)}), "day")
    with pytest.raises(ValueError):
        _gridmet_calendar(xr.Dataset(coords={"day":[1,2]}), "day")


def test_parser_fixed_width_and_rejection():
    row = "1984001" + "".join(f"{v:6.1f}" for v in [20,-100,-100,0,5,50,100])
    assert _parse_daily_rows([row]).TMIN.iloc[0] == -100
    with pytest.raises(ValueError):
        _parse_daily_rows(["1984001 20 30 10 0 5 50"])


@pytest.mark.parametrize("message", ["SSL connect error", "SSL handshake failed", "TLS handshake failed", "unexpected EOF"])
def test_ssl_backoff(message):
    waits = []
    def fail(): raise OSError(message)
    with pytest.raises(ProviderConnectivityError):
        provider_retry(fail, sleep=waits.append)
    assert waits == [5,10,20,40]


def test_certificate_failure_not_retried():
    waits=[]
    def fail(): raise OSError("SSL certificate verification failed")
    with pytest.raises(OSError): provider_retry(fail, sleep=waits.append)
    assert waits == []


def test_cache_reuse_preserves_wind_and_merges_rain(tmp_path, monkeypatch):
    output = tmp_path / "study_NASA_POWER_CHIRPS_grid1"
    output.mkdir()
    source = tmp_path / "study_NASA_POWER_grid1/p.WTH"
    wth(source)
    original = source.read_bytes()
    def network(*args, **kwargs): raise AssertionError("network used for valid cache")
    monkeypatch.setattr(hybrid, "_fetch_nasa_power", network)
    args=dict(latitude=32,longitude=-90,point_id="p",output_dir=str(output),
              start_date="20240101",end_date="20240102",log_file=str(tmp_path/"error.log"),chirps_rain={"2024001":9})
    hybrid._process_single_point(args)
    df = _parse_wth(output/"p.WTH")[3]
    assert df.WIND.tolist() == [172.8,172.8]
    assert df.RAIN.tolist() == [9,1]
    assert source.read_bytes() == original
    assert hybrid._hybrid_cached_power(str(output),"p",33,-90,"20240101","20240102") is None
    assert hybrid._hybrid_cached_power(str(output),"p",32,-90,"20240101","20240103") is None
    assert hybrid._hybrid_cached_power(str(tmp_path/"study_NASA_POWER_CHIRPS_other"),"p",32,-90,"20240101","20240102") is None


def test_batches_skip_completed_and_bound_extraction(tmp_path, monkeypatch):
    points=pd.DataFrame({"id":["a","b","c","d"],"lat":[32,32,32,60],"lon":[-90]*4})
    out=tmp_path/"out"; out.mkdir(); (out/"a.WTH").write_text("completed")
    extracted=[]; processed=[]
    monkeypatch.setattr(hybrid,"_download_chirps_year",lambda *a,**k:"fixture")
    def extract(paths,ids,lats,lons):
        extracted.append(ids); return {pid:pd.Series({"2024001":1.}) for pid in ids}
    monkeypatch.setattr(hybrid,"_extract_chirps_rain",extract)
    monkeypatch.setattr(hybrid,"_process_single_point",lambda args:processed.append(args))
    hybrid.process_weather_nasapower_chirps(points,2024,2024,str(out),"id","lat","lon",1,str(tmp_path/"log"),str(tmp_path/"nc"),chunk_size=1)
    assert extracted == [["b"],["c"]]
    assert [a["point_id"] for a in processed] == ["b","c","d"]
    assert processed[-1]["chirps_rain"] == {}


def test_invalid_cache_fetches_power_and_converts_wind_once(tmp_path, monkeypatch):
    output = tmp_path / "study_NASA_POWER_CHIRPS_grid1"; output.mkdir()
    wth(tmp_path / "study_NASA_POWER_grid1/p.WTH")
    calls = []
    def fetch(*args):
        calls.append(args)
        return pd.DataFrame(dict(DATE=["2024001","2024002"],YEAR=[2024]*2,MM=[1]*2,
                                 SRAD=[20]*2,TMAX=[30]*2,TMIN=[10]*2,RAIN=[1]*2,
                                 TDEW=[5]*2,RH2M=[50]*2,WIND=[2]*2))
    monkeypatch.setattr(hybrid,"_fetch_nasa_power",fetch)
    hybrid._process_single_point(dict(latitude=33,longitude=-90,point_id="p",output_dir=str(output),
        start_date="20240101",end_date="20240102",log_file=str(tmp_path/"log"),chirps_rain={}))
    assert len(calls) == 1
    assert _parse_wth(output/"p.WTH")[3].WIND.tolist() == [172.8,172.8]
