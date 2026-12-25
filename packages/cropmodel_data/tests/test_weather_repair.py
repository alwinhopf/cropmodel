import json
import re
import sys
from pathlib import Path

import pandas as pd
import pytest

def test_zero_radiation_uses_adjacent_days_and_can_be_excluded(tmp_path):
    from cropmodel_data.weather_repair import repair_weather_file_missing_values
    p = tmp_path / 'zero.WTH'
    _write_wth(p)
    p.write_text(p.read_text().replace('2024003  15.0', '2024003   0.0').replace('2024002  15.0', '2024002   4.8').replace('2024004  15.0', '2024004  13.0'))
    before = p.read_bytes()
    repair_weather_file_missing_values(p, variables=['TMIN'])
    assert p.read_bytes() == before
    result = repair_weather_file_missing_values(p, variables=['SRAD'], dry_run=True)
    assert result.repaired_count.sum() == 1 and p.read_bytes() == before
    repair_weather_file_missing_values(p, variables=['SRAD'])
    row = next(l.split() for l in p.read_text().splitlines() if l.startswith('2024003'))
    assert float(row[1]) == 8.9
    assert float(row[2]) == 5.0 and float(row[3]) == 15.0


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

from cropmodel_data.weather_repair import (  # noqa: E402
    audit_weather_file_quality,
    repair_weather_file_date_gaps,
    repair_weather_file_temperature_inversions,
)


def _write_wth(path: Path) -> None:
    path.write_text(
        "\n".join([
            "$WEATHER DATA: TEST",
            "@ INSI      LAT     LONG  ELEV   TAV   AMP REFHT WNDHT",
            "  TEST   0.0000   0.0000   -99  20.0  10.0   2.0   2.0",
            "@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
            "2024001  15.0  20.0  10.0   0.0   8.0  60.0   2.0",
            "2024002  15.0  22.0  12.0   0.0   9.0  60.0   2.0",
            "2024003  15.0   5.0  15.0   0.0  10.0  60.0   2.0",
            "2024004  15.0  24.0  14.0   0.0  11.0  60.0   2.0",
            "2024005  15.0  26.0  16.0   0.0  12.0  60.0   2.0",
            "2024006  15.0  28.0  18.0   0.0  13.0  60.0   2.0",
        ]) + "\n",
        encoding="utf-8",
    )


def test_repair_weather_temperature_inversion_uses_neighbor_means(tmp_path):
    wth = tmp_path / "00000001.WTH"
    log = tmp_path / "weather_repair.log"
    _write_wth(wth)

    summary = repair_weather_file_temperature_inversions(
        wth,
        max_gap_days=3,
        window_days=2,
        log_file=log,
    )

    assert summary.loc[0, "status"] == "repaired"
    assert int(summary.loc[0, "repaired_count"]) == 1

    rows = []
    for line in wth.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("2024"):
            rows.append(line.split())
    dat = pd.DataFrame(rows, columns=["DATE", "SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND"])
    dat[["TMAX", "TMIN"]] = dat[["TMAX", "TMIN"]].astype(float)

    repaired = dat.loc[dat["DATE"] == "2024003"].iloc[0]
    assert repaired["TMAX"] == 23.0
    assert repaired["TMIN"] == 13.0
    assert repaired["TMIN"] <= repaired["TMAX"]
    assert "issue=TMIN_GT_TMAX status=repaired" in log.read_text(encoding="utf-8")


def test_repair_weather_temperature_inversion_swap(tmp_path):
    wth = tmp_path / "00000001.WTH"
    log = tmp_path / "weather_repair.log"
    # Create file with one small inversion (diff <= 2.0) and one large inversion (diff > 2.0)
    wth.write_text(
        "\n".join([
            "$WEATHER DATA: TEST",
            "@ INSI      LAT     LONG  ELEV   TAV   AMP REFHT WNDHT",
            "  TEST   0.0000   0.0000   -99  20.0  10.0   2.0   2.0",
            "@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
            "2024001  15.0  20.0  10.0   0.0   8.0  60.0   2.0",
            "2024002  15.0  14.0  15.0   0.0   9.0  60.0   2.0",  # diff = 1.0 <= 2.0 -> swap
            "2024003  15.0  10.0  15.0   0.0  10.0  60.0   2.0",  # diff = 5.0 > 2.0 -> unrepaired
            "2024004  15.0  24.0  14.0   0.0  11.0  60.0   2.0",
        ]) + "\n",
        encoding="utf-8",
    )

    summary = repair_weather_file_temperature_inversions(
        wth,
        method="swap",
        max_inversion_c=2.0,
        log_file=log,
    )

    assert summary.loc[0, "status"] == "repaired"
    assert int(summary.loc[0, "repaired_count"]) == 1
    assert int(summary.loc[0, "unrepaired_count"]) == 1

    rows = []
    for line in wth.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("2024"):
            rows.append(line.split())
    dat = pd.DataFrame(rows, columns=["DATE", "SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND"])
    dat[["TMAX", "TMIN"]] = dat[["TMAX", "TMIN"]].astype(float)

    day2 = dat.loc[dat["DATE"] == "2024002"].iloc[0]
    assert day2["TMAX"] == 15.0
    assert day2["TMIN"] == 14.0

    day3 = dat.loc[dat["DATE"] == "2024003"].iloc[0]
    assert day3["TMAX"] == 10.0
    assert day3["TMIN"] == 15.0



def test_repair_weather_date_gap_inserts_neighbor_mean_row(tmp_path):
    wth = tmp_path / "00000002.WTH"
    log = tmp_path / "weather_repair.log"
    _write_wth(wth)
    lines = [line for line in wth.read_text(encoding="utf-8").splitlines() if not line.startswith("2024003")]
    wth.write_text("\n".join(lines) + "\n", encoding="utf-8")

    summary = repair_weather_file_date_gaps(
        wth,
        max_gap_days=3,
        window_days=2,
        log_file=log,
    )

    assert summary.loc[0, "status"] == "repaired"
    assert int(summary.loc[0, "repaired_count"]) == 1
    rows = []
    for line in wth.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("2024"):
            rows.append(line.split())
    dat = pd.DataFrame(rows, columns=["DATE", "SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND"])
    dat[["TMAX", "TMIN"]] = dat[["TMAX", "TMIN"]].astype(float)
    inserted = dat.loc[dat["DATE"] == "2024003"].iloc[0]
    assert inserted["TMAX"] == 23.0
    assert inserted["TMIN"] == 13.0
    assert "issue=DATE_GAP status=repaired" in log.read_text(encoding="utf-8")


def test_audit_weather_quality_flags_suspicious_rows(tmp_path):
    wth = tmp_path / "00000003.WTH"
    _write_wth(wth)

    audit = audit_weather_file_quality(wth, flatline_days=3)

    assert "tmin_gt_tmax" in set(audit["issue"])
    assert "RAIN_flatline" in set(audit["issue"])


def test_all_repairs_preserve_adjacent_full_width_wind(tmp_path):
    import shutil
    from cropmodel_data.weather_repair import _parse_wth, repair_weather_file_missing_values
    wth = tmp_path / "wind.WTH"
    shutil.copyfile(ROOT / "tests/fixtures/weather_adjacent_wind.txt", wth)
    wth.write_text("\n".join(line + "  " for line in wth.read_text().splitlines()) + "\n")
    dat = _parse_wth(wth)[3]
    assert len(dat) == 7
    assert dat["WIND"].tolist() == [1062.7] * 7
    repair_weather_file_missing_values(wth)
    repair_weather_file_temperature_inversions(wth, method="swap")
    # Force the date-gap writer to run as well as the value/inversion writers.
    wth.write_text("\n".join(line for line in wth.read_text().splitlines()
                             if not line.startswith("1984004")) + "\n")
    gap = repair_weather_file_date_gaps(wth)
    assert int(gap.iloc[0]["repaired_count"]) == 1
    audit_weather_file_quality(wth)
    dat = _parse_wth(wth)[3]
    assert len(dat) == 7
    assert dat["WIND"].tolist() == [1063.0] * 7
    assert dat["RH2M"].tolist() == [76.9] * 7
    assert dat.iloc[3]["RAIN"] == 1.7
    assert dat.iloc[2]["TMAX"] == 19.0
    assert dat.iloc[0]["TMAX"] == 0.04
    assert dat.iloc[0]["TMIN"] == 0.01


def test_malformed_weather_row_is_not_silently_dropped():
    import pytest
    from cropmodel_data.weather_repair import _parse_daily_rows
    with pytest.raises(ValueError, match="Malformed"):
        _parse_daily_rows(["1984001 broken"])


_CASES = json.loads((ROOT / "tests/fixtures/weather_repair_cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", _CASES, ids=[case["name"] for case in _CASES])
def test_shared_repair_cases(tmp_path, case):
    """The same cases run in tests/testthat/test_weather_repair.R."""
    from cropmodel_data import weather_repair
    wth = tmp_path / "00000001.WTH"
    log = tmp_path / "repair.log"
    wth.write_text("\n".join(["$WEATHER DATA: TEST", case["header"], *case["rows"]]) + "\n", encoding="utf-8")
    original = wth.read_bytes()
    repair = getattr(weather_repair, f"repair_weather_file_{case['function']}")
    summary = repair(wth, log_file=log, **case.get("args", {}))
    assert summary["repaired_count"].sum() == case["repaired"]
    assert summary["unrepaired_count"].sum() == case["unrepaired"]
    assert log.read_text(encoding="utf-8").count("status=unrepaired") == (case["unrepaired"] > 0)
    if case["expected"] is None:
        assert wth.read_bytes() == original
    else:
        assert wth.read_text(encoding="utf-8").splitlines()[2:] == case["expected"]


def test_physical_limits_match_the_r_twin():
    from cropmodel_data.input_quality import WEATHER
    source = (ROOT / "R/cropmodeldata/R/weather_repair.R").read_text(encoding="utf-8")
    block = source.split(".weather_repair_bounds <- list(")[1].split("))")[0] + ")"
    limits = {name: (float(low), float(high))
              for name, low, high in re.findall(r"(\w+) = c\((-?[\d.]+), (-?[\d.]+)\)", block)}
    assert limits == {name: tuple(map(float, bounds)) for name, bounds in WEATHER.items()}


def test_layouts_without_a_daily_table_are_reported(tmp_path):
    from cropmodel_data.weather_repair import repair_weather_file_missing_values
    wth = tmp_path / "x.WTH"
    wth.write_text("@ INSI  LAT\n TEST  1.0\n", encoding="utf-8")
    assert repair_weather_file_missing_values(wth).loc[0, "status"] == "skipped_no_header"
    wth.write_text("@DATE  SRAD\n82001   5.0\n@DATE  RAIN\n82001   1.0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="more than one daily table"):
        repair_weather_file_missing_values(wth)


def test_quality_repair_leaves_long_inversion_runs(tmp_path):
    from cropmodel_data.input_quality import repair_input_quality
    wth = tmp_path / "x.WTH"
    case = next(c for c in _CASES if c["name"] == "swap leaves a long run alone")
    wth.write_text("\n".join([case["header"], *case["rows"]]) + "\n", encoding="utf-8")
    result = repair_input_quality(wth, "weather", tmp_path / "fixed.WTH")
    assert not result["changes"] and not result["after"]["valid"]
