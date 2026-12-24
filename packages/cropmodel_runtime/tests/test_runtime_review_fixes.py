"""Regressions for the December 2026 runtime review fixes."""
import os
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import Point

from cropmodel_runtime import engine, process


def test_run_dssat_missing_executable_raises_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        engine.run_dssat(str(tmp_path), "definitely_missing_dscsm048")


def test_wth_row_keeps_six_column_fields_for_missing_values():
    row = engine._format_wth_row(2020001, np.array([12.3, -99.0, 5.1, 0.0]), "YYYYDDD")
    assert row == "2020001  12.3   -99   5.1   0.0"
    assert len(row) == 7 + 4 * 6


def _write_wth(path, years, missing_day=None):
    lines = ["*WEATHER DATA : test", "",
             "@ INSI      LAT      LONG  ELEV   TAV   AMP REFHT WNDHT",
             "  TEST  40.0000  -90.0000   200  10.0  20.0   -99   -99",
             "@  DATE  SRAD  TMAX  TMIN  RAIN"]
    for year in years:
        days = 366 if engine._is_leap(year) else 365
        for doy in range(1, days + 1):
            rain = -99.0 if missing_day == (year, doy) else 1.0
            lines.append(engine._format_wth_row(year * 1000 + doy,
                                                np.array([15.0, 25.0, 10.0, rain]), "YYYYDDD"))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_weather_extension_keeps_columns_aligned_after_missing_value(tmp_path):
    path = tmp_path / "TEST.WTH"
    _write_wth(path, [2019, 2020], missing_day=(2020, 10))
    assert engine.extend_weather_repeat_single_ignore_partial(
        str(path), 2019, 2020, 2022, verbose=False)
    data = [line for line in path.read_text().splitlines() if line[:1].isdigit()]
    assert {len(line) for line in data} == {31}
    assert data[-1].startswith("2022365")
    missing = [line for line in data if line.startswith(("2020010", "2021010", "2022010"))]
    assert missing and all(line.endswith("   -99") for line in missing)


def _points(tmp_path, ids):
    gdf = gpd.GeoDataFrame({"ID": ids},
                           geometry=[Point(-93 - i / 10, 42) for i in range(len(ids))],
                           crs=4326)
    source = tmp_path / "in.gpkg"
    gdf.to_file(source)
    return engine.load_existing_points(str(source), str(tmp_path / "out" / "out.gpkg"))


def test_integral_float_ids_are_preserved(tmp_path):
    out = _points(tmp_path, [105.0, 7.0, 33.0])
    assert out["ID"].tolist() == ["00000105", "00000007", "00000033"]
    assert out["ORIG_ID"].tolist() == ["105", "7", "33"]


def test_text_ids_are_remapped_with_original_kept(tmp_path):
    out = _points(tmp_path, ["F-12", "F-3", "F-7"])
    assert out["ID"].tolist() == ["00000001", "00000002", "00000003"]
    assert out["ORIG_ID"].tolist() == ["F-12", "F-3", "F-7"]


def test_already_canonical_ids_add_no_column(tmp_path):
    out = _points(tmp_path, ["00000001", "00000002"])
    assert "ORIG_ID" not in out.columns


@pytest.mark.skipif(os.name == "nt", reason="POSIX launcher")
def test_launcher_falls_back_when_spawn_setsid_is_unsupported(tmp_path, monkeypatch):
    real_spawn = os.posix_spawn
    calls = []

    def spawn(path, argv, env, *, setsid=False, **kwargs):
        calls.append(setsid)
        if setsid:
            raise NotImplementedError("posix_spawn: setsid unavailable on this platform")
        return real_spawn(path, argv, env, **kwargs)

    monkeypatch.setattr(os, "posix_spawn", spawn)
    script = tmp_path / "probe.py"
    script.write_text(
        "import os, pathlib\n"
        "pathlib.Path('session.txt').write_text(f'{os.getsid(0)} {os.getpid()} '"
        " + str('CROPMODEL_WORKER_SETSID' in os.environ))\n")
    process.execute([sys.executable, str(script)], tmp_path, timeout=30)
    assert calls == [True, False]
    sid, pid, leaked = (tmp_path / "session.txt").read_text().split()
    # The worker exec()s the command, so the model is the session leader.
    assert sid == pid
    assert leaked == "False"
