"""Offline unit tests for payload_builder.py and generalized dssat_worker.py modes."""
from __future__ import annotations

import csv
import importlib.util
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pandas as pd
import pytest

CLOUD = Path(__file__).resolve().parents[1]
if str(CLOUD) not in sys.path:
    sys.path.insert(0, str(CLOUD))

import dssat_worker as worker
import payload_builder as builder


@pytest.fixture
def general_study(tmp_path, monkeypatch):
    shared = CLOUD.parents[1] / "packages/cropmodel_runtime"
    spec = importlib.util.spec_from_file_location("test_cloud_engine_gen", shared / "python/cropmodel_runtime/engine.py")
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    monkeypatch.setattr(worker, "runtime_engine", lambda: engine)

    study = tmp_path / "study"
    weather = study / "weather"
    weather.mkdir(parents=True)
    for pid in ("00000001", "00000002", "00000003"):
        (weather / f"{pid}.WTH").write_bytes(f"*WEATHER: {pid}\r\n@ DATE SRAD TMAX TMIN RAIN TDEW RH2M WIND\r\n2024001 15 25 5 0 -99 -99 -99\r\n".encode())

    soil_file = study / "SOIL.SOL"
    header='@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF  SLNI  SLHW  SLHB  SCEC  SADC'
    vals=['-99','.1','.2','.4','1','1','1.3','1','20','30','-99','-99','7','-99','10','-99']
    soil_file.write_text('*SOILS: General Study Soils\n'+''.join(
        '*'+pid+' GENERIC SCL 100 Profile\n'+header+'\n'+f'{20:6d}'+' '+' '.join(v.rjust(5) for v in vals)+'\n'
        for pid in ('00000001','00000002','00000003')))
    # Non-cropland spatial metadata (latitude/longitude only)
    spatial = {
        "00000001": {"latitude": 42.0, "longitude": -93.5},
        "00000002": {"latitude": 42.1, "longitude": -93.4},
        "00000003": {"latitude": 42.2, "longitude": -93.3},
    }
    spatial_path = study / "spatial.json"
    spatial_path.write_text(json.dumps(spatial), encoding="utf-8")

    source_dir = tmp_path / "dssat_src"
    source_dir.mkdir()
    (source_dir / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.16)\n", encoding="utf-8")

    templates_dir = tmp_path / "templates"
    templates_dir.mkdir()
    mzx = templates_dir / "MAIZE001.MZX"
    mzx.write_text(
        "*EXP.DETAILS: MAIZE001MZ\n"
        "*TREATMENTS\n"
        " 1 1 0 0 Maize Rainfed\n"
        " 2 1 0 0 Maize Irrigated\n"
        "*FIELDS\n"
        "WID00000 SID00000\n"
        "@N OUTPUTS     FMOPT\n"
        " 1 OU              C\n",
        encoding="utf-8",
    )
    (templates_dir / "MZCER048.CUL").write_bytes(b"fixed-width cultivar\r\n")
    return study, weather, soil_file, spatial_path, source_dir, templates_dir, mzx


def test_build_experiment_payload_without_cropland_and_simulate(general_study, tmp_path, monkeypatch):
    _, weather, soil_file, spatial_path, source_dir, _, mzx = general_study
    mapping, manifest, meta = builder.build_payload(
        weather_dir=weather,
        soil_path=soil_file,
        template_path=mzx,
        source_dir=source_dir,
        spatial_meta=spatial_path,
        treatments="1,2",
        expected_rows_per_treatment=2,
        require_cropland=False,
        save_raw_summaries=True,
    )
    assert meta["run_mode"] == "experiment"
    assert meta["template_name"] == "MAIZE001.MZX"
    assert meta["require_cropland"] is False
    assert meta["expected_point_ids"] == ["00000001", "00000002", "00000003"]

    archive_path = tmp_path / "exp_payload.tar.gz"
    builder.write_payload(archive_path, mapping, manifest, meta)

    work = tmp_path / "work"
    work.mkdir()
    with tarfile.open(archive_path, "r:gz") as tar:
        tar.extractall(work, filter="data")
    (work / "results").mkdir(exist_ok=True)

    shared = CLOUD.parents[1] / "packages/cropmodel_runtime"
    base = pd.read_csv(shared / "tests/fixtures/summary.csv").iloc[0].to_dict()

    def fake_dssat(args, cwd, **kwargs):
        assert args[1] == "B"
        trt = int((Path(cwd).parent if Path(cwd).name == "native" else Path(cwd)).name.split("_")[-1])
        rows = [
            {**base, "RUNNO": yr_idx, "TRNO": trt, "CR": "MZ", "PDAT": 2020001 + (yr_idx - 1) * 1000,
             "HDAT": 2020120 + (yr_idx - 1) * 1000, "HYEAR": 2019 + yr_idx, "HWAM": 8500, "CWAM": 16000}
            for yr_idx in (1, 2)
        ]
        pd.DataFrame(rows).to_csv(Path(cwd) / "summary.csv", index=False)
        (Path(cwd) / "Summary.OUT").write_bytes(b"@ header\n 1 1 row1\r\n 2 1 row2\r\n")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(worker.subprocess, "run", fake_dssat)
    spatial = json.loads((work / "spatial_meta.json").read_text(encoding="utf-8"))
    outcome = worker.simulate_point((str(work), "00000001", meta, spatial, "/bin/dssat"))
    assert outcome == ("00000001", True, "completed")

    ckpt = worker.checkpoint_valid(work / "results/checkpoints/00000001.json.gz", meta, "00000001")
    assert ckpt is not None
    assert len(ckpt["rows"]) == 4
    assert all(r["latitude"] == 42.0 and r["cropland_ha"] is None and r["final_grain_production_kg"] is None for r in ckpt["rows"])


def test_custom_sequence_phase_count(general_study, tmp_path):
    _, weather, soil_file, spatial_path, source_dir, templates_dir, _ = general_study
    sqx = templates_dir / "ROT2PHAS.SQX"
    sqx.write_text(
        "*EXP.DETAILS: ROT2PHAS\n"
        "*TREATMENTS\n"
        " 1 1 1 0 Maize\n"
        " 1 2 1 0 Soybean\n"
        "*FIELDS\n"
        "WID00000 SID00000\n"
        "@N OUTPUTS     FMOPT\n"
        " 1 OU              C\n",
        encoding="utf-8",
    )
    _, _, meta = builder.build_payload(
        weather_dir=weather,
        soil_path=soil_file,
        template_path=sqx,
        source_dir=source_dir,
        spatial_meta=spatial_path,
        treatments=[1],
        expected_rows_per_treatment=4,
    )
    assert meta["run_mode"] == "sequence"
    assert meta["sequence_start"] == 1 and meta["sequence_end"] == 2


def test_sharded_payloads_slice_weather_and_soil_and_merge(general_study, tmp_path):
    _, weather, soil_file, spatial_path, source_dir, _, mzx = general_study
    shards_dir = tmp_path / "shards"
    records = builder.build_sharded_payloads(
        shards_dir,
        num_shards=2,
        weather_dir=weather,
        soil_path=soil_file,
        template_path=mzx,
        source_dir=source_dir,
        spatial_meta=spatial_path,
        treatments=[1],
        expected_rows_per_treatment=1,
    )
    assert len(records) == 2
    assert records[0]["point_ids"] == ["00000001", "00000002"]
    assert records[1]["point_ids"] == ["00000003"]

    with tarfile.open(records[1]["payload_path"], "r:gz") as tar:
        names = set(tar.getnames())
        assert "weather/00000003.WTH" in names
        assert "weather/00000001.WTH" not in names
        soil_bytes = tar.extractfile("SOIL.SOL").read()
        assert b"*00000003" in soil_bytes
        assert b"*00000001" not in soil_bytes

    # Simulate completed shard output directories and merge them
    shard_out_dirs = []
    for rec in records:
        sdir = tmp_path / "outputs" / rec["shard_name"]
        sdir.mkdir(parents=True)
        csv_path = sdir / rec["output_name"]
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["point_id", "treatment", "run_number", "final_grain_kg_ha", "cloud_schema", "status"])
            w.writeheader()
            for pid in rec["point_ids"]:
                w.writerow({"point_id": pid, "treatment": 1, "run_number": 1, "final_grain_kg_ha": 5000, "cloud_schema": 3, "status": "SUCCESS"})
        from cloud_io import sha256_file
        (sdir / "completion.json").write_text(json.dumps({
            "status": "SUCCESS",
            "cloud_schema": 3,
            "run_mode": "experiment",
            "treatments": [1],
            "expected_rows_per_treatment": 1,
            "fingerprint": rec["payload_fingerprint"],
            "study_fingerprint": "shared-study",
            "expected_point_ids": rec["point_ids"],
            "successful_point_ids": rec["point_ids"],
            "output_name": rec["output_name"],
            "output_sha256": sha256_file(csv_path),
            "failures": [],
        }), encoding="utf-8")
        shard_out_dirs.append(sdir)

    merged_csv = tmp_path / "merged" / "all_results.csv"
    merged_report = builder.merge_shard_results(
        list(reversed(shard_out_dirs)),
        merged_csv,
        expected_point_ids=["00000001", "00000002", "00000003"],
    )
    assert merged_report["status"] == "SUCCESS"
    assert merged_report["successful_points"] == 3
    df = pd.read_csv(merged_csv, dtype={"point_id": str})
    assert list(df["point_id"]) == ["00000001", "00000002", "00000003"]

    # Reject duplicate keys across shards
    with pytest.raises(ValueError, match="Duplicate row key"):
        builder.merge_shard_results(
            [shard_out_dirs[0], shard_out_dirs[0]],
            tmp_path / "merged" / "dup.csv",
        )


def test_tasks_mode_executes_and_checkpoints_runspecs(general_study, tmp_path):
    _, _, _, _, source_dir, _, _ = general_study
    tpl = tmp_path / "apsim_tpl"
    tpl.mkdir()
    (tpl / "test.apsimx").write_text(json.dumps({"Name": "Simulations", "gain": 2.0, "cycles": 1, "Children": []}), encoding="utf-8")
    fixture_model = CLOUD.parent / "tests" / "fixture_model.py"

    task_spec = {
        "model": "apsim",
        "task_id": "draw_0001",
        "template_dir": "templates/site1",
        "entrypoint": "test.apsimx",
        "command": [sys.executable, str(fixture_model)],
        "mappings": [
            {"table": "Seasonal", "column": "Yield", "variable": "yield", "kind": "seasonal", "unit": "kg/ha", "simulation_column": "SimulationID", "cycle_column": "Cycle"}
        ],
        "parameters": [{"name": "gain", "lower": 0.5, "upper": 4.0, "target": {"node": "Simulations", "property": "gain"}}],
        "theta": {"gain": 2.5},
        "metadata": {"site_id": "site1"},
        "timeout": 10,
    }
    mapping, manifest, meta = builder.build_tasks_payload(
        tasks=[task_spec],
        source_dir=source_dir,
        template_dirs={"templates/site1": tpl},
    )
    archive = tmp_path / "tasks_payload.tar.gz"
    builder.write_payload(archive, mapping, manifest, meta)

    work = tmp_path / "work_tasks"
    work.mkdir()
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(work, filter="data")
    (work / "results").mkdir(exist_ok=True)

    outcome = worker.simulate_point((str(work), "draw_0001", meta, {}, sys.executable))
    assert outcome == ("draw_0001", True, "completed")
    assert worker.consolidate(work, meta, ["draw_0001"], [outcome]) == 0
    report = json.loads((work / "results/completion.json").read_text(encoding="utf-8"))
    assert report["status"] == "SUCCESS" and report["successful_points"] == 1


def test_genotype_fallback_and_bundling(general_study, tmp_path):
    _, weather, soil_file, spatial_path, source_dir, _, mzx = general_study
    # template_path parent does not contain .CUL files
    isolated_dir = tmp_path / "isolated_template"
    isolated_dir.mkdir()
    isolated_template = isolated_dir / "TEST.MZX"
    isolated_template.write_text(mzx.read_text(encoding="utf-8"), encoding="utf-8")

    # Build without genotype_dir: should fall back to bundled runtime templates
    mapping, manifest, meta = builder.build_payload(
        weather_dir=weather,
        soil_path=soil_file,
        template_path=isolated_template,
        source_dir=source_dir,
        spatial_meta=spatial_path,
        treatments="1,2",
        expected_rows_per_treatment=2,
    )
    # Check that root has cultivar and ecotype files
    assert "BCGRO048.CUL" in mapping
    assert "BCGRO048.ECO" in mapping
    assert "BCGRO048.SPE" in mapping
    assert "dssat_worker.py" in mapping
    assert "cloud_io.py" in mapping
