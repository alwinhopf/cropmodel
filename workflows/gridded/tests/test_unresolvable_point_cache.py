"""Exclusion caches decide which points are retried; they must be testable."""
import ast
import json
import os
from datetime import datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("load_unresolvable_point_ids", "load_weather_exclusions", "load_soil_exclusions",
         "save_unresolvable_point_ids", "remove_unresolvable_point_ids")


def _helpers():
    source = (ROOT / "dssat_main_pipeline.py").read_text(encoding="utf-8")
    nodes = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name in NAMES]
    assert {n.name for n in nodes} == set(NAMES), "helpers must stay at module level"
    module = ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[]))
    namespace = {"os": os, "json": json, "pd": pd, "datetime": datetime}
    exec(compile(module, "dssat_main_pipeline.py", "exec"), namespace)
    return namespace


def test_permanent_soil_failures_are_excluded_but_retryable_ones_are_not(tmp_path):
    h = _helpers()
    cache = tmp_path / "soil" / "unresolvable.json"
    assert h["save_unresolvable_point_ids"](str(cache), ["00000001", "00000002"],
                                            ["no-soil: outside SSURGO", "timeout"])
    data = json.loads(cache.read_text())
    assert data["00000001"]["status"] == "permanent"
    assert data["00000002"]["status"] == "retryable"
    assert h["load_soil_exclusions"](str(cache)) == {"00000001"}
    assert h["load_unresolvable_point_ids"](str(cache)) == {"00000001", "00000002"}


def test_weather_failed_after_retries_is_not_a_durable_exclusion(tmp_path):
    h = _helpers()
    cache = tmp_path / "weather.json"
    cache.write_text(json.dumps({
        "00000001": {"reason": "ocean pixel", "status": "permanent"},
        "00000002": {"reason": "failed_after_3_attempts"},
        "00000003": {"reason": "x", "status": "retryable"},
    }))
    assert h["load_weather_exclusions"](str(cache)) == {"00000001"}


def test_remove_and_csv_caches(tmp_path):
    h = _helpers()
    cache = tmp_path / "c.json"
    h["save_unresolvable_point_ids"](str(cache), ["1", "2"], "no-layers: empty")
    assert h["remove_unresolvable_point_ids"](str(cache), ["1"])
    assert set(json.loads(cache.read_text())) == {"2"}
    csv = tmp_path / "c.csv"
    csv.write_text("point_id\n00000007\n00000008\n")
    assert h["load_unresolvable_point_ids"](str(csv)) == {"00000007", "00000008"}
    assert h["load_unresolvable_point_ids"](str(tmp_path / "missing.json")) == set()
