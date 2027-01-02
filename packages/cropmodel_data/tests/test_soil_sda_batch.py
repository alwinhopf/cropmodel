"""Batched Soil Data Access lookups must equal the per-point path and never hide a failure.

R twin: tests/testthat/test_soil_sda_batch.R
"""
import re

import geopandas as gpd
import pandas as pd
import pytest

from cropmodel_data import soil_gnatsgo, soil_sda_batch, soil_ssurgo, soil_ssurgo_alderman
from cropmodel_data.spatial_fallback import provider_outcomes, spatial_fallback_provider

PROVIDERS = {
    "ssurgo": soil_ssurgo.process_soils_ssurgo,
    "gnatsgo": soil_gnatsgo.process_soils_gnatsgo,
    "alderman": soil_ssurgo_alderman.process_soils_ssurgo_alderman,
}
# Longitude -> map unit: 101 deep, 102 bedrock at 95 cm, 103 water, 104 dominant
# component without horizons, 105 no sand data. Longitude -60 is offshore.
UNITS = {-90: "101", -91: "102", -92: "103", -93: "104", -94: "105", -60: None}
BEDROCK = {"101": None, "102": "95", "103": None, "104": "60", "105": None}
COMPONENTS = {"101": [("11", "80"), ("12", "20")], "102": [("21", "90")], "103": [],
              "104": [("41", "70"), ("42", "30")], "105": [("51", "90")]}
HORIZONS = {"11": [(0, 30, 22, 30), (30, 200, 28, 25)], "12": [(0, 200, 15, 50)],
            "21": [(0, 40, 18, 40), (40, 95, 30, 20)], "41": [], "42": [(0, 60, 12, 60)], "51": [(0, 200, 20, None)]}


class FakeSda:
    """Answers the providers' queries. Queries for which ``fail(sql)`` is true raise."""

    def __init__(self):
        self.queries = []
        self.fail = lambda sql: False

    def post(self, url, data=None, **kwargs):
        sql = data["query"]
        self.queries.append(sql)
        if self.fail(sql):
            raise ConnectionError("HTTP 503 (test)")
        table = self.answer(sql)

        class Response:
            status_code = 200
            headers = {}
            raise_for_status = staticmethod(lambda: None)
            json = staticmethod(lambda: {"Table": table} if len(table) > 1 else {})
        return Response

    def answer(self, sql):
        keys = re.findall(r"'(\d+)'", sql)
        points = re.findall(r"(?:SELECT (\d+) AS pid, mukey FROM )?SDA_Get_Mukey\w+\('POINT\((\S+) (\S+)\)'", sql)
        if points:
            hits = [(pid, UNITS[round(float(lon))]) for pid, lon, _ in points]
            hits = [(pid, mukey) for pid, mukey in hits if mukey]
            return [["pid", "mukey"], *map(list, hits)] if points[0][0] else [["mukey"], *[[m] for _, m in hits]]
        if "muaggatt" in sql:
            return [["mukey", "brockdepmin"], *[[k, BEDROCK[k]] for k in keys]]
        if "muname" in sql:
            return [["mukey", "muname"], *[[k, "Water" if k == "103" else "Loam"] for k in keys]]
        if "component.compname" in sql:
            return [["compname", "cokey", "mukey", "comppct_r", "hydgrp", "slope_r", "drainage", "albedodry_r"],
                    *[[f"C{c}", c, k, pct, "B", "2", "Well drained", ".2"] for k in keys for c, pct in COMPONENTS[k]]]
        if "chfrags" in sql:
            return [["hzdept_r", "hzdepb_r", "dbovendry_r", "dbtenthbar_r", "dbthirdbar_r", "dbfifteenbar_r",
                     "wsatiated_r", "wtenthbar_r", "wthirdbar_r", "partdensity", "ksat_r", "wfifteenbar_r",
                     "sandtotal_r", "claytotal_r", "silttotal_r", "om_r", "hzname", "fragvol_r", "cokey"],
                    *[[str(t), str(b), "1.45", None, "1.4", None, "45", "33", "29", "2.65", "9", "14", str(sand),
                       str(clay), str(100 - sand - clay), "1.5", "H", None, c]
                      for c in keys for t, b, clay, sand in HORIZONS[c]]]
        if "chorizon" in sql:
            return [["mukey", "cokey", "comppct_r", "hzdept_r", "hzdepb_r", "claytotal_r", "sandtotal_r", "om_r",
                     "dbthirdbar_r", "wfifteenbar_r", "wthirdbar_r", "wtenthbar_r", "wsatiated_r"],
                    *[[k, c, pct, str(t), str(b), str(clay), str(sand), "1.5", "1.4", "14", "29", "33", "45"]
                      for k in keys for c, pct in COMPONENTS[k] for t, b, clay, sand in HORIZONS[c]]]
        if "legend" in sql:  # source filter of the per-point Alderman fallback
            return [["mukey"], *[[k] for k in keys]]
        raise AssertionError(f"unexpected query: {sql}")


@pytest.fixture
def sda(monkeypatch):
    fake = FakeSda()
    monkeypatch.setattr("requests.post", fake.post)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    monkeypatch.setattr(soil_gnatsgo, "_gnatsgo_mukeys", lambda points, workers=1: [
        {"ok": True, "mukey": UNITS[round(lon)], "error": None} for _, lon in points])
    return fake


def grid(lons):
    return gpd.GeoDataFrame({"ID": [f"P{i}" for i in range(len(lons))], "LAT": 40.0, "LONG": [float(x) for x in lons]},
                            geometry=gpd.points_from_xy(lons, [40.0] * len(lons)), crs=4326)


def run(provider, points, folder):
    """Return {ID: .SOL text} and {ID: failure reason}."""
    folder.mkdir(exist_ok=True)
    try:
        PROVIDERS[provider](points, str(folder / "map.csv"), str(folder / "sol"), 2, "ID", "LAT", "LONG")
    except (RuntimeError, ValueError):
        pass  # no profile at all; the failure log below says why
    log = folder / "map_download_failures.csv"
    reasons = pd.read_csv(log).set_index("ID")["reason"].to_dict() if log.exists() else {}
    return {p.stem: p.read_text() for p in (folder / "sol").glob("*.SOL")}, reasons


def one_by_one(provider, points, folder):
    """The plain per-point path: a run with a single point is never batched."""
    profiles, reasons = {}, {}
    for i in range(len(points)):
        found, failed = run(provider, points.iloc[[i]].reset_index(drop=True), folder / f"single{i}")
        profiles.update(found)
        reasons.update(failed)
    return profiles, reasons


@pytest.fixture
def folder(tmp_path):
    return tmp_path


@pytest.mark.parametrize("provider", PROVIDERS)
def test_batched_run_equals_single_point_runs(provider, sda, folder):
    points = grid([-90, -91, -92, -93, -60, -90, -91])
    expected = one_by_one(provider, points, folder)
    assert not any("UNION ALL" in sql for sql in sda.queries)
    per_point = len(sda.queries)
    sda.queries.clear()
    assert run(provider, points, folder / "batched") == expected
    assert set(expected[0]) == {"P0", "P1", "P3", "P5", "P6"}
    assert len(sda.queries) <= 5 < per_point  # a handful per block, not per point


@pytest.mark.parametrize("provider", PROVIDERS)
def test_failed_batches_fall_back_to_point_queries(provider, sda, folder):
    points = grid([-90, -91, -92, -93, -60])
    expected = one_by_one(provider, points, folder)
    sda.fail = lambda sql: "UNION ALL" in sql or len(re.findall(r"'\d+'", sql)) > 1
    assert run(provider, points, folder / "batched") == expected


@pytest.mark.parametrize("provider", ["ssurgo", "gnatsgo"])
@pytest.mark.parametrize("lons", [[-91], [-91, -91, -90]])
def test_bedrock_query_failure_is_retryable_not_a_200_cm_profile(provider, lons, sda, folder):
    sda.fail = lambda sql: "muaggatt" in sql
    profiles, reasons = run(provider, grid(lons), folder)
    assert profiles == {}
    assert len(reasons) == len(lons)
    assert all(reason.startswith("network: SDA bedrock query failed") for reason in reasons.values())
    sda.fail = lambda sql: False
    profiles, _ = run(provider, grid(lons), folder)
    last_layer = [line.split() for line in profiles["P0"].splitlines() if line.strip()][-1]
    assert int(last_layer[0]) == 95


def outcome(folder, point="P0"):
    return provider_outcomes(str(folder / "sol"))[point]["status"]


@pytest.mark.parametrize("provider", ["ssurgo", "gnatsgo"])
def test_point_with_missing_sand_is_logged_and_the_run_carries_on(provider, sda, folder):
    profiles, reasons = run(provider, grid([-90, -94, -91]), folder)
    assert set(profiles) == {"P0", "P2"}
    assert list(reasons) == ["P1"]
    assert reasons["P1"].startswith("invalid_data: worker failed (") and "sand_pct" in reasons["P1"]
    assert set(read_mapping(folder)["ID"]) == {"P0", "P2"}
    assert outcome(folder, "P1") == "no_data"


@pytest.mark.parametrize("provider,module", [("ssurgo", soil_ssurgo), ("gnatsgo", soil_gnatsgo)])
def test_unexpected_error_is_logged_as_retryable(provider, module, sda, folder, monkeypatch):
    write = module._write_sol

    def full_disk(profile, output_dir):
        if profile["ID"].iloc[0] == "P1":
            raise OSError("disk full")
        write(profile, output_dir)
    monkeypatch.setattr(module, "_write_sol", full_disk)
    profiles, reasons = run(provider, grid([-90, -90, -91]), folder)
    assert set(profiles) == {"P0", "P2"}
    assert reasons == {"P1": "worker_error: worker failed (disk full)"}
    assert outcome(folder, "P1") == "retryable"


@pytest.mark.parametrize("provider", ["ssurgo", "gnatsgo"])
@pytest.mark.parametrize("query", ["muaggatt", "chorizon", "SDA_Get_Mukey"])
def test_spatial_fallback_does_not_move_a_point_during_an_outage(provider, query, sda, folder):
    if provider == "gnatsgo" and query == "SDA_Get_Mukey":
        pytest.skip("gNATSGO does not use this query")
    attempts = []

    def short_outage(sql):
        attempts.extend([sql] if query in sql else [])
        return query in sql and len(attempts) <= 3
    sda.fail = short_outage
    options = {"enabled": True, "mode": "nearest_valid", "max_distance_m": 100, "search_step_m": 50}
    spatial_fallback_provider(PROVIDERS[provider], options)(
        grid([-91]), str(folder / "map.csv"), str(folder / "sol"), 1, "ID", "LAT", "LONG")
    assert not (folder / "sol" / "P0.SOL").exists()
    assert outcome(folder) == "retryable"


def test_alderman_fallback_bedrock_failure_writes_no_profile(sda, folder):
    sda.fail = lambda sql: "muaggatt" in sql
    profiles, _ = run("alderman", grid([-93, -90]), folder)
    assert set(profiles) == {"P1"}


def test_batch_that_may_be_truncated_is_not_used(monkeypatch):
    frame = pd.DataFrame({"mukey": ["1", "2"]})
    def query(sql):
        return {"ok": True, "data": frame, "error": None}
    assert set(soil_sda_batch.rows_by_key(["1", "2"], "{keys}", "mukey", query)) == {"1", "2"}
    monkeypatch.setattr(soil_sda_batch, "SDA_ROW_LIMIT", 2)
    assert soil_sda_batch.rows_by_key(["1", "2"], "{keys}", "mukey", query) == {}


def test_empty_answer_differs_from_missing_answer():
    def query(sql):
        if "'7'" in sql:
            return {"ok": False, "data": None, "error": "test"}
        return {"ok": True, "data": None, "error": None}
    answered = soil_sda_batch.rows_by_key(["6"], "{keys}", "mukey", query)
    assert soil_sda_batch.rows_for({"t": answered}, "t", ["6"]).empty
    assert soil_sda_batch.rows_for({"t": answered}, "t", ["6", "7"]) is None
    assert soil_sda_batch.rows_by_key(["7"], "{keys}", "mukey", query) == {}


def read_mapping(folder):
    return pd.read_csv(folder / "map.csv", dtype=str)


def test_alderman_mapping_has_one_row_per_point_across_chunks_and_resumes(sda, folder, monkeypatch):
    monkeypatch.setattr(soil_ssurgo_alderman, "POINTS_PER_BLOCK", 2)
    points = grid([-90, -91, -60, -93, -90, -91, -90])
    run("alderman", points.iloc[:3], folder)
    assert read_mapping(folder)["ID"].tolist() == ["P0", "P1", "P2"]
    run("alderman", points, folder)  # four new points in two chunks
    first = read_mapping(folder)
    assert first["ID"].tolist() == [f"P{i}" for i in range(7)]
    assert first["mukey"].fillna("-").tolist() == ["101", "102", "-", "104", "101", "102", "101"]
    assert first["SOIL_ID"].equals(first["ID"])
    run("alderman", points.drop(index=2).reset_index(drop=True), folder)  # nothing left to do
    assert read_mapping(folder)["mukey"].tolist() == ["101", "102", "104", "101", "102", "101"]
    assert not list(folder.glob(".soil-map-*"))


def test_alderman_mapping_heals_files_with_repeated_grids(sda, folder):
    points = grid([-90, -91])
    run("alderman", points, folder)
    good = read_mapping(folder)
    empty = good.assign(mukey=None, cokey=None, compname=None, comppct_r=None)
    # What earlier versions wrote: the whole grid once per chunk, filled only for that chunk.
    pd.concat([empty.iloc[[0]], good.iloc[[1]], good.iloc[[0]], empty.iloc[[1]]]).to_csv(folder / "map.csv", index=False)
    run("alderman", points, folder)
    pd.testing.assert_frame_equal(read_mapping(folder), good)
