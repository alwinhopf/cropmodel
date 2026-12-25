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
        lines = [f'2021{d:03d}' + ''.join(format_wth_value(v,1) for v in [20,15,16 if 10 <= d < 13 else 5,0,4,70,-99]) for d in range(1,366)]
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


def test_daymet_2025_srad_http500_falls_back_to_bristow_campbell_same_coords(tmp_path, monkeypatch):
    import numpy as np
    import pandas as pd
    import cropmodel_data.weather_daymet as daymet
    from cropmodel_data.weather_solar import estimate_srad_bristow_campbell
    from cropmodel_data.weather_validation import is_wth_valid

    def _csv_text(year, include_srad=True):
        cols = ["year", "yday", "dayl (s)", "prcp (mm/day)"]
        if include_srad:
            cols.append("srad (W/m^2)")
        cols.extend(["tmax (deg c)", "tmin (deg c)", "vp (Pa)"])
        lines = ["Latitude: 36.08", ",".join(cols)]
        for yday in range(1, 366):
            row = [str(year), str(yday), "43200.0", "1.5"]
            if include_srad:
                row.append("350.0")
            row.extend(["24.0", "10.0", "1200.0"])
            lines.append(",".join(row))
        return "\n".join(lines) + "\n"

    calls = []

    class Response:
        def __init__(self, status_code, text):
            self.status_code = status_code
            self.text = text

        def raise_for_status(self):
            if self.status_code >= 400:
                raise daymet.requests.HTTPError(f"HTTP {self.status_code}")

    def fake_get(url, **kwargs):
        calls.append(url)
        if "start=2024-01-01&end=2025-12-31" in url:
            return Response(500, "upstream 500")
        if "start=2024-01-01&end=2024-12-31" in url:
            return Response(200, _csv_text(2024, include_srad=True))
        if "start=2025-01-01&end=2025-12-31" in url:
            if "vars=dayl,prcp,tmax,tmin,vp" in url:
                return Response(200, _csv_text(2025, include_srad=False))
            return Response(500, "Tile 11392 srad 500")
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(daymet.requests, "get", fake_get)
    monkeypatch.setattr(daymet.time, "sleep", lambda *_: None)

    res = daymet._process_single_point({
        "latitude": 36.08,
        "longitude": -77.964,
        "point_id": "00000001",
        "output_dir": str(tmp_path),
        "start_year": 2024,
        "end_year": 2025,
        "log_file": str(tmp_path / "dm.log"),
    })
    assert res["status"] == "success"
    assert all("lat=36.08&lon=-77.964" in u for u in calls)
    assert any("vars=dayl,prcp,tmax,tmin,vp" in u for u in calls)

    wth = tmp_path / "00000001.WTH"
    assert is_wth_valid(wth, start_year=2024, end_year=2025)
    rows = [ln.split() for ln in wth.read_text(encoding="utf-8").splitlines() if ln[:4] in ("2024", "2025")]
    df_out = pd.DataFrame(rows, columns=["DATE", "SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND"])
    df_out["SRAD"] = df_out["SRAD"].astype(float)
    r2024 = df_out[df_out["DATE"].str.startswith("2024")]
    r2025 = df_out[df_out["DATE"].str.startswith("2025")]
    assert len(r2024) == 366  # 2024 leap day duplicated
    assert len(r2025) == 365
    assert np.allclose(r2024["SRAD"].to_numpy(), 15.1, atol=0.1)
    expected_2025 = estimate_srad_bristow_campbell(
        df_out["DATE"], np.full(len(df_out), 24.0), np.full(len(df_out), 10.0), 36.08
    )[-365:]
    assert np.all(r2025["SRAD"].to_numpy() > 0.0)
    assert np.allclose(r2025["SRAD"].to_numpy(), expected_2025, atol=0.15)


def test_two_step_raw_weather_and_optional_inversion_repair(tmp_path):
    import pandas as pd
    from cropmodel_data.weather_gridded_common import write_wth
    from cropmodel_data.weather_repair import repair_weather_temperature_inversions
    from cropmodel_data.weather_validation import is_wth_valid

    dates = [f"2024{d:03d}" for d in range(1, 7)]
    df = pd.DataFrame({
        "DATE": dates,
        "YEAR": [2024] * 6,
        "MM": [1] * 6,
        "SRAD": [15.0] * 6,
        "TMAX": [20.0, 22.0, 5.0, 24.0, 26.0, 28.0],
        "TMIN": [10.0, 12.0, 15.0, 14.0, 16.0, 18.0],
        "RAIN": [0.0] * 6,
        "TDEW": [8.0] * 6,
        "RH2M": [60.0] * 6,
        "WIND": [2.0] * 6,
    })

    # Low-level strict default remains intact.
    with pytest.raises(ValueError):
        write_wth(df, "00000002", 34.0, -89.0, str(tmp_path), "TEST", "TEST")

    # Step 1: write raw WTH preserving upstream TMAX < TMIN.
    wth_path = write_wth(
        df, "00000002", 34.0, -89.0, str(tmp_path), "TEST", "TEST",
        allow_temperature_inversion=True,
    )
    assert not is_wth_valid(wth_path, allow_temperature_inversion=False)
    assert is_wth_valid(wth_path, allow_temperature_inversion=True)

    # Step 2 (optional): repair inversions -> strictly valid afterwards.
    repair_weather_temperature_inversions(tmp_path, max_gap_days=3, window_days=2)
    assert is_wth_valid(wth_path, allow_temperature_inversion=False)
