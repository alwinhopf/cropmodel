"""Checkpointed DSSAT worker shared by general and Bioenergy cloud entry points.

Supports sequence (Q) mode, seasonal experiment (B) mode, and generic RunSpec
task/calibration ensembles. Core parsing and fixed-width batch construction
belong to cropmodel_runtime, not individual studies.
"""
from __future__ import annotations

import csv
import dataclasses
import gzip
import json
import math
import os
import re
import shutil
import subprocess
import tarfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from functools import lru_cache

try:
    from .cloud_io import atomic_json, sha256_file
except ImportError:
    from cloud_io import atomic_json, sha256_file

CLOUD_SCHEMA = 3


@lru_cache(maxsize=1)
def runtime_engine():
    """Load the explicitly bundled shared source, without a competing installed version."""
    import importlib.util
    path = Path(__file__).parent / "shared_runtime" / "engine.py"
    if not path.is_file():
        try:
            import cropmodel_runtime.engine as engine
            return engine
        except ImportError:
            pass
    spec = importlib.util.spec_from_file_location("cloud_shared_engine", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stage_file(source: Path, destination: Path) -> None:
    """Symlink static read-only inputs when supported; fall back to copy2."""
    if destination.is_symlink() or destination.exists():
        destination.unlink()
    try:
        destination.symlink_to(source.resolve())
    except OSError:
        shutil.copy2(source, destination)


EXCLUDE_STATIC_STAGING = {
    "DSSBATCH.V48",
    "OUTPUT.LST",
    "RUNLIST.OUT",
    "ERROR.OUT",
    "SUMMARY.OUT",
    "SUMMARY.CSV",
    "OVERVIEW.OUT",
    "WARNING.OUT",
    "EXECUTION.LOG",
}


METRICS = {
    "rainfall_season_mm": "PRCM", "et_season_mm": "ETCM",
    "transpiration_season_mm": "EPCM", "soil_evaporation_season_mm": "ESCM",
    "runoff_season_mm": "ROCM", "drainage_season_mm": "DRCM",
    "n_uptake_kg_ha": "NUCM", "inorganic_n_maturity_kg_ha": "NIAM",
    "crop_n_maturity_kg_ha": "CNAM", "grain_n_maturity_kg_ha": "GNAM",
    "tmax_avg_c": "TMAXA", "tmin_avg_c": "TMINA", "srad_avg_mj": "SRADA",
    "inorganic_n_applied_kg_ha": "NICM", "nitrate_leaching_kg_ha": "NLCM",
    "final_irrigation_amount_mm": "IRCM",
}


def number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) and value != -99 else None
    except (ValueError, TypeError):
        return None


def dssat_date(value):
    value = number(value)
    if value is None or value != int(value):
        return None
    try:
        text = str(int(value))
        if len(text) != 7:
            return None
        date = datetime.strptime(text, "%Y%j")
        return date if date.year == int(text[:4]) else None
    except ValueError:
        return None


def native_output_template(template):
    """Change only the FMOPT character in a run-local copy, preserving columns."""
    lines = template.splitlines(keepends=True)
    column = None
    changed = 0
    for index, line in enumerate(lines):
        if line.startswith("@N OUTPUTS"):
            column = line.index("FMOPT") + 4
        elif column is not None and line.strip() and not line.startswith(("!", "@")):
            if len(line.rstrip("\r\n")) <= column or line[column] not in "CA":
                raise ValueError("Invalid fixed-width FMOPT field")
            lines[index] = line[:column] + "A" + line[column + 1:]
            column = None
            changed += 1
    if not changed:
        raise ValueError("Native archival requires explicit FMOPT output controls")
    return "".join(lines)


def validate_spatial(spatial, point_ids, require_cropland=True):
    cropland_keys = ("cropland_ha", "gridcell_area_ha", "crop_frac", "crop_pct")
    base_keys = ("latitude", "longitude")
    required = base_keys + cropland_keys if require_cropland else base_keys
    for point in point_ids:
        entry = spatial.get(point)
        if not entry or any(number(entry.get(key)) is None for key in required):
            raise ValueError(f"Missing spatial metadata for {point}")
        for key in base_keys:
            entry[key] = float(entry[key])
        if not (-90 <= entry["latitude"] <= 90 and -180 <= entry["longitude"] <= 180):
            raise ValueError(f"Invalid spatial metadata for {point}")
        has_cropland = require_cropland or any(entry.get(k) is not None for k in cropland_keys)
        if has_cropland:
            if any(number(entry.get(key)) is None for key in cropland_keys):
                raise ValueError(f"Missing spatial metadata for {point}")
            for key in cropland_keys:
                entry[key] = float(entry[key])
            if not (0 <= entry["cropland_ha"] <= entry["gridcell_area_ha"]
                    and entry["gridcell_area_ha"] > 0 and 0 <= entry["crop_frac"] <= 1):
                raise ValueError(f"Invalid spatial metadata for {point}")


def validate_summary(summary, treatments, expected_rows, run_mode="sequence",
                     seq_start=1, seq_end=6):
    is_sequence = (run_mode or "sequence").lower() == "sequence"
    required = {"RUNNO", "TRNO", "CR", "PDAT", "HDAT", "HYEAR", "HWAM", "CWAM"}
    if is_sequence:
        required.add("R#")
    if summary is None or not required <= set(summary.columns):
        raise ValueError("Missing required summary columns")
    if summary["RUNNO"].isna().any() or summary["RUNNO"].duplicated().any():
        raise ValueError("Missing or duplicate run numbers")
    counts = summary.groupby("TRNO").size().to_dict()
    if counts != {t: expected_rows for t in treatments}:
        raise ValueError(f"Incomplete treatment/rotation coverage: {counts}")
    if is_sequence:
        phases = list(range(int(seq_start), int(seq_end) + 1))
        num_phases = len(phases)
        phase_counts = summary.groupby(["TRNO", "R#"]).size().to_dict()
        if num_phases < 1 or expected_rows % num_phases or phase_counts != {
            (t, p): expected_rows // num_phases for t in treatments for p in phases
        }:
            if seq_start == 1 and seq_end == 6:
                raise ValueError("Incomplete six-phase sequence coverage")
            raise ValueError(f"Incomplete {num_phases}-phase sequence coverage")
    if summary["CR"].isin(["", "nan", "None"]).any() or summary["CR"].isna().any():
        raise ValueError("Missing crop identity")
    # Fallow has no planting/harvest dates in some model builds. Cropped phases
    # must have valid endpoints; zero yield remains a valid agronomic outcome.
    cropped = summary[summary["CR"] != "FA"]
    for row in cropped.to_dict("records"):
        start, end = dssat_date(row["PDAT"]), dssat_date(row["HDAT"])
        if start is None or end is None or end < start or number(row["HYEAR"]) != end.year:
            raise ValueError("Incomplete crop chronology")
        if number(row["HWAM"]) is None or number(row["CWAM"]) is None:
            raise ValueError("Missing crop yield/biomass")


def parse_summary(point_dir, point, meta, spatial):
    engine = runtime_engine()
    run_mode = str(meta.get("run_mode", "sequence")).lower()
    is_sequence = run_mode == "sequence"
    seq_start = int(meta.get("sequence_start", 1))
    seq_end = int(meta.get("sequence_end", 6))
    summary = engine._read_csv_safe(str(Path(point_dir) / "summary.csv"))
    validate_summary(
        summary,
        meta["treatments"],
        meta["expected_rows_per_treatment"],
        run_mode=run_mode,
        seq_start=seq_start,
        seq_end=seq_end,
    )
    summary["PYEAR"] = [date.year if date else None for date in map(dssat_date, summary.PDAT)]
    master = engine._merge_supplemental(str(point_dir), summary[["RUNNO"]].copy())
    result = engine._build_result_rows(point, summary, master, is_sequence=is_sequence)
    for column, source in METRICS.items():
        # Supplemental engine values take precedence when populated.
        if column not in result or result[column].isna().all():
            result[column] = summary[source].to_numpy() if source in summary else None
    result["sequence_phase"] = summary["R#"].to_numpy() if "R#" in summary else None
    result["duration_days"] = [
        (end - start).days if start and end and end >= start else None
        for start, end in zip(map(dssat_date, summary.PDAT), map(dssat_date, summary.HDAT))
    ]
    point_spatial = spatial.get(point, {})
    for key in ("latitude", "longitude", "cropland_ha", "gridcell_area_ha", "crop_frac", "crop_pct"):
        result[key] = point_spatial.get(key)
    if point_spatial.get("cropland_ha") is not None:
        result["final_grain_production_kg"] = result.final_grain_kg_ha * result.cropland_ha
        result["top_weight_production_kg"] = result.top_weight_kg_ha * result.cropland_ha
    else:
        result["final_grain_production_kg"] = None
        result["top_weight_production_kg"] = None
    for key in ("weather_source", "soil_source", "resolution_km"):
        result[key] = meta.get(key)
    result["cloud_schema"] = CLOUD_SCHEMA
    result["payload_fingerprint"] = meta["payload_fingerprint"]
    result["status"] = "SUCCESS"
    import numpy as np
    import pandas as pd
    text_columns = {"point_id", "crop_code", "weather_station_id", "soil_profile_id",
                    "dssat_file_id", "dssat_description", "flux_period_basis", "soc_delta_period_basis",
                    "weather_source", "soil_source", "payload_fingerprint", "status"}
    # Derived signed differences and validated coordinates can legitimately equal -99.0
    # (raw DSSAT -99 sentinels on SOMCT_start/end and CO2EM were already masked in _read_csv_safe).
    signed_non_sentinel_columns = {
        "soil_organic_carbon_delta_kg_C_ha",
        "cumulative_net_co2_emissions_kg_CO2_ha",
        "latitude",
        "longitude",
    }
    for column in set(result.columns) - text_columns:
        numeric = pd.to_numeric(result[column], errors="coerce")
        if column in signed_non_sentinel_columns:
            result[column] = numeric.mask(~np.isfinite(numeric))
        else:
            result[column] = numeric.mask(~np.isfinite(numeric) | (numeric == -99))
    # Convert pandas/numpy missing and scalar values to portable JSON null/numbers.
    return json.loads(result.to_json(orient="records"))


def checkpoint_valid(path, meta, point):
    try:
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            record = json.load(stream)
        rows = record["rows"]
        run_mode = str(meta.get("run_mode", "sequence")).lower()
        allowed_fps = {meta["payload_fingerprint"]}
        verify_fp = True
        fp_valid = (record.get("fingerprint") in allowed_fps) if verify_fp else True
        if run_mode == "tasks":
            valid = (fp_valid
                     and record["point_id"] == point and record["cloud_schema"] == CLOUD_SCHEMA
                     and bool(rows)
                     and all(r.get("status") == "SUCCESS" and r.get("point_id") == point
                             and r.get("cloud_schema") == CLOUD_SCHEMA for r in rows))
        else:
            counts = {t: sum(r.get("treatment") == t for r in rows) for t in meta["treatments"]}
            valid = (fp_valid
                     and record["point_id"] == point and record["cloud_schema"] == CLOUD_SCHEMA
                     and len(rows) == len(meta["treatments"]) * meta["expected_rows_per_treatment"]
                     and all(n == meta["expected_rows_per_treatment"] for n in counts.values())
                     and all(r.get("status") == "SUCCESS" and r.get("point_id") == point
                             and r.get("cloud_schema") == CLOUD_SCHEMA for r in rows)
                     and len({(r["treatment"], r["run_number"]) for r in rows}) == len(rows))
        if meta.get("binary_sha256"):
            valid = valid and record.get("binary_sha256") == meta["binary_sha256"]
        valid = valid and record.get("dssat_settings", {}) == meta.get("dssat_settings", {})
        if valid and meta.get("save_raw_summaries"):
            raw = Path(path).parent.parent / "raw_summaries" / f"{point}.tar.gz"
            valid = raw.is_file() and sha256_file(raw) == record.get("raw_sha256")
        return record if valid else None
    except (OSError, EOFError, ValueError, KeyError, TypeError):
        return None


@lru_cache(maxsize=128)
def _read_template_text(path_str: str) -> str:
    return Path(path_str).read_text(encoding="utf-8")


def _resolve_template_and_filex(work: Path, point: str, meta: dict) -> tuple[str, str]:
    """Return (filex_filename, adapted_template_text) for *point*."""
    filex_dir = work / "filex"
    if filex_dir.is_dir():
        matches = sorted(filex_dir.glob(f"{point}.*X"))
        if matches:
            return matches[0].name, _read_template_text(str(matches[0].resolve()))

    template_name = meta.get("template_name")
    if not template_name:
        if (work / "CARINATA1984.SQX").is_file():
            template_name = "CARINATA1984.SQX"
        else:
            candidates = sorted(
                p.name for p in work.iterdir()
                if p.is_file() and len(p.suffix) == 4 and p.suffix.upper().endswith("X")
            )
            if len(candidates) != 1:
                raise FileNotFoundError(
                    f"Expected scenario_meta['template_name'] or a single FileX template in {work}, found {candidates}"
                )
            template_name = candidates[0]

    template_path = work / template_name
    template = _read_template_text(str(template_path.resolve()))
    require_placeholders = bool(meta.get("require_placeholders", True))
    has_wid = bool(re.search(r"WID\d{5}", template))
    has_sid = bool(re.search(r"SID\d{5}", template))
    if require_placeholders and (not has_wid or not has_sid):
        raise ValueError("Template placeholders missing")
    adapted = re.sub(r"[WS]ID\d{5}", point, template) if (has_wid or has_sid) else template
    ext = Path(template_name).suffix or ".SQX"
    return f"{point}{ext}", adapted


def simulate_task(work: Path, task_id: str, meta: dict, binary: str):
    """Execute a generic serialized cropmodel_runtime RunSpec task with checkpointing."""
    checkpoint = work / "results" / "checkpoints" / f"{task_id}.json.gz"
    previous = checkpoint_valid(checkpoint, meta, task_id)
    if previous:
        return task_id, True, "reused"
    started = time.monotonic()
    task_dir = work / f"task_{task_id}"
    task_dir.mkdir(exist_ok=True)
    try:
        tasks_map = json.loads((work / "tasks.json").read_text(encoding="utf-8"))
        if task_id not in tasks_map:
            raise KeyError(f"Task {task_id} not found in tasks.json")
        spec_dict = dict(tasks_map[task_id])
        import importlib.util
        core_path = Path(__file__).parent / "shared_runtime" / "core.py"
        if core_path.is_file():
            pkg_root = Path(__file__).parent / "shared_runtime"
            if str(pkg_root.parent) not in os.sys.path:
                os.sys.path.insert(0, str(pkg_root.parent))
        from cropmodel_runtime import RunSpec, run as run_spec
        template_dir = str((work / spec_dict["template_dir"]).resolve()) if not Path(spec_dict["template_dir"]).is_absolute() else spec_dict["template_dir"]
        spec_dict["template_dir"] = template_dir
        if not spec_dict.get("command"):
            spec_dict["command"] = [binary]
        spec = RunSpec(**spec_dict)
        res = run_spec(spec, task_dir / "cache")
        if res.status not in ("success", "cached"):
            raise RuntimeError(res.message or f"Task {task_id} failed with status {res.status}")
        elapsed = round(time.monotonic() - started, 3)
        rows = []
        for idx, rec in enumerate(res.records, 1):
            rows.append({
                **rec,
                "point_id": task_id,
                "task_id": task_id,
                "run_number": idx,
                "treatment": rec.get("treatment", 1),
                "cloud_schema": CLOUD_SCHEMA,
                "payload_fingerprint": meta["payload_fingerprint"],
                "status": "SUCCESS",
                "sim_seconds": elapsed,
            })
        if not rows:
            raise ValueError(f"Task {task_id} produced no output records")
        checkpoint.parent.mkdir(exist_ok=True)
        with gzip.open(str(checkpoint) + ".tmp", "wt", encoding="utf-8") as stream:
            json.dump({"fingerprint": meta["payload_fingerprint"], "cloud_schema": CLOUD_SCHEMA,
                       "point_id": task_id, "binary_sha256": meta.get("binary_sha256"),
                       "dssat_settings": meta.get("dssat_settings", {}),
                       "raw_sha256": None, "rows": rows}, stream, allow_nan=False)
        os.replace(str(checkpoint) + ".tmp", checkpoint)
        return task_id, True, "completed"
    except Exception as exc:
        retain_failure(work, task_dir, task_id, exc, meta)
        return task_id, False, str(exc)
    finally:
        shutil.rmtree(task_dir, ignore_errors=True)


def retain_failure(work, run_dir, run_id, error, meta):
    """Keep failure metadata always; full diagnostics independently of success cleanup."""
    errors = Path(work) / "results" / "failures"
    errors.mkdir(parents=True, exist_ok=True)
    enabled = meta.get("keep_failed_outputs", True)
    archive_path = errors / f"{run_id}.tar.gz"
    record = {"point_id": run_id, "error": str(error), "keep_failed_outputs": enabled}
    if enabled:
        try:
            # Include actual linked inputs so retrieval is self-contained.
            with tarfile.open(str(archive_path) + ".tmp", "w:gz", dereference=True) as archive:
                archive.add(run_dir, arcname=run_id)
            os.replace(str(archive_path) + ".tmp", archive_path)
            record.update(archive=archive_path.name, archive_sha256=sha256_file(archive_path))
        except Exception as archive_error:
            record["archive_error"] = str(archive_error)
    atomic_json(errors / f"{run_id}.json", record)


def simulate_point(task):
    work, point, meta, spatial, binary = task
    work = Path(work)
    run_mode = str(meta.get("run_mode", "sequence")).lower()
    if run_mode == "tasks":
        return simulate_task(work, point, meta, binary)
    checkpoint = work / "results" / "checkpoints" / f"{point}.json.gz"
    previous = checkpoint_valid(checkpoint, meta, point)
    if previous:
        return point, True, "reused"
    # A terminated process may leave a half-written treatment directory. Only
    # verified checkpoints are reusable; give each attempt fresh scratch space.
    # Keep abandoned attempts available for diagnostics instead of consuming
    # their partial outputs or deleting a concurrently running attempt.
    import tempfile
    point_dir = Path(tempfile.mkdtemp(prefix=f"pt_{point}_", dir=work))
    started = time.monotonic()
    try:
        engine = runtime_engine()
        write_dssbatch_sequence = engine.write_dssbatch_sequence
        write_dssbatch = engine.write_dssbatch
        is_sequence = run_mode == "sequence"
        seq_start = int(meta.get("sequence_start", 1))
        seq_end = int(meta.get("sequence_end", 6))
        mode_flag = "Q" if is_sequence else "B"

        point_soil = work / "soil" / f"{point}.SOL"
        soil_source = point_soil if point_soil.is_file() else (work / "SOIL.SOL")
        _stage_file(work / "weather" / f"{point}.WTH", point_dir / f"{point}.WTH")
        _stage_file(soil_source, point_dir / "SOIL.SOL")
        for source in work.iterdir():
            if (source.is_file() or source.is_symlink()) and source.suffix.upper() in {".CUL", ".ECO", ".SPE", ".SDA", ".WDA", ".CDE", ".L48", ".V48"}:
                if source.name.upper() not in EXCLUDE_STATIC_STAGING:
                    _stage_file(source, point_dir / source.name)

        filex, adapted = _resolve_template_and_filex(work, point, meta)
        # Write the grid location even when a staged template has legacy
        # placeholders or numeric coordinates from its source experiment.
        field_rows = False
        lines = adapted.splitlines(keepends=True)
        for index, line in enumerate(lines):
            if line.startswith(("@", "*")):
                field_rows = line.startswith("@L") and "XCRD" in line and "YCRD" in line
            elif field_rows and line[:2].strip().isdigit():
                site = spatial[point]
                lines[index] = (f"{line[:2]}{float(site['longitude']):16.3f}"
                                f"{float(site['latitude']):16.3f}{line[34:]}")
        adapted = "".join(lines)
        (point_dir / filex).write_text(adapted, encoding="utf-8", newline="\n")
        # Each treatment runs in its own isolated process/directory.
        # A combined sequence treatment batch can silently stop after one sequence.
        from contextlib import nullcontext
        raw_target = work / "results" / "raw_summaries" / f"{point}.tar.gz"
        if meta["save_raw_summaries"]:
            raw_target.parent.mkdir(exist_ok=True)
        raw_context = (tarfile.open(str(raw_target) + ".tmp", "w:gz")
                       if meta["save_raw_summaries"] else nullcontext(None))
        rows = []
        with raw_context as raw_archive:
            for treatment in meta["treatments"]:
                treatment_dir = point_dir / f"treatment_{treatment}"
                treatment_dir.mkdir()
                for source in point_dir.iterdir():
                    if (source.is_file() or source.is_symlink()) and source.name.upper() not in EXCLUDE_STATIC_STAGING:
                        _stage_file(source, treatment_dir / source.name)
                batch = treatment_dir / "DSSBatch.V48"
                if batch.is_symlink() or batch.exists():
                    batch.unlink()
                if is_sequence:
                    write_dssbatch_sequence(filex, treatment, seq_start, seq_end, str(batch))
                else:
                    write_dssbatch(filex, [treatment], str(batch), run_mode="experiment")
                with (treatment_dir / "execution.log").open("w", encoding="utf-8") as log:
                    proc = subprocess.run([binary, mode_flag, batch.name], cwd=treatment_dir,
                                          stdout=log, stderr=subprocess.STDOUT,
                                          timeout=meta.get("point_timeout_seconds", 1800))
                if proc.returncode:
                    raise RuntimeError(f"DSSAT treatment {treatment} exit code {proc.returncode}")
                rows.extend(parse_summary(treatment_dir, point, {**meta, "treatments": [treatment]}, spatial))
                if raw_archive is not None:
                    # DSSAT supports CSV OR native ASCII, not both. Keep the
                    # authoritative CSV run and execute an isolated ASCII replay
                    # only when native archival was explicitly requested.
                    native_dir = treatment_dir / "native"
                    native_dir.mkdir()
                    for source in point_dir.iterdir():
                        if (source.is_file() or source.is_symlink()) and source.name != filex and source.name.upper() not in EXCLUDE_STATIC_STAGING:
                            _stage_file(source, native_dir / source.name)
                    (native_dir / filex).write_text(native_output_template(adapted),
                                                   encoding="utf-8", newline="\n")
                    batch_native = native_dir / "DSSBatch.V48"
                    if batch_native.is_symlink() or batch_native.exists():
                        batch_native.unlink()
                    if is_sequence:
                        write_dssbatch_sequence(filex, treatment, seq_start, seq_end, str(batch_native))
                    else:
                        write_dssbatch(filex, [treatment], str(batch_native), run_mode="experiment")
                    with (native_dir / "execution.log").open("w", encoding="utf-8") as log:
                        native_proc = subprocess.run([binary, mode_flag, batch_native.name], cwd=native_dir,
                            stdout=log, stderr=subprocess.STDOUT,
                            timeout=meta.get("point_timeout_seconds", 1800))
                    if native_proc.returncode:
                        raise RuntimeError(f"Native summary replay exited with {native_proc.returncode}")
                    # FNAME=Y renames Summary.OUT to the experiment's .OSU file.
                    raw = next((p for p in [native_dir / "Summary.OUT", native_dir / f"{point}.OSU"]
                                if p.is_file()), None)
                    if raw is None:
                        raise ValueError("Native Summary.OUT required for requested archive")
                    native_count = sum(bool(re.match(r"^\s*\d+\s+\d+\s+", line))
                                       for line in raw.read_text(encoding="utf-8").splitlines())
                    if native_count != meta["expected_rows_per_treatment"]:
                        raise ValueError("Native summary replay has incomplete coverage")
                    raw_archive.add(raw, arcname=f"treatment_{treatment}_Summary.OUT")
                shutil.rmtree(treatment_dir, ignore_errors=True)
        for row in rows:
            row["sim_seconds"] = round(time.monotonic() - started, 3)
        raw_hash = None
        if meta["save_raw_summaries"]:
            os.replace(str(raw_target) + ".tmp", raw_target)
            raw_hash = sha256_file(raw_target)
        checkpoint.parent.mkdir(exist_ok=True)
        with gzip.open(str(checkpoint) + ".tmp", "wt", encoding="utf-8") as stream:
            json.dump({"fingerprint": meta["payload_fingerprint"], "cloud_schema": CLOUD_SCHEMA,
                       "point_id": point, "binary_sha256": meta.get("binary_sha256"),
                       "dssat_settings": meta.get("dssat_settings", {}),
                       "raw_sha256": raw_hash, "rows": rows}, stream, allow_nan=False)
        os.replace(str(checkpoint) + ".tmp", checkpoint)
        return point, True, "completed"
    except Exception as exc:
        retain_failure(work, point_dir, point, exc, meta)
        return point, False, str(exc)
    finally:
        shutil.rmtree(point_dir, ignore_errors=True)


def consolidate(work, meta, points, outcomes):
    results = work / "results"
    output = results / meta["output_name"]
    temp = Path(str(output) + ".tmp")
    successful = []
    # Treatments and points can report different columns, so the header is the union.
    columns = {}
    for point in points:
        record = checkpoint_valid(results / "checkpoints" / f"{point}.json.gz", meta, point)
        if record:
            for row in record["rows"]:
                columns.update(dict.fromkeys(row))
    with temp.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(columns))
        if columns:
            writer.writeheader()
        for point in points:
            record = checkpoint_valid(results / "checkpoints" / f"{point}.json.gz", meta, point)
            if not record:
                continue
            successful.append(point)
            writer.writerows(record["rows"])
    os.replace(temp, output)
    if meta.get("save_raw_summaries"):
        with tarfile.open(str(results / "raw_summaries.tar.gz") + ".tmp", "w:gz") as archive:
            for point in successful:
                source = results / "raw_summaries" / f"{point}.tar.gz"
                with tarfile.open(source) as point_archive:
                    for member in point_archive.getmembers():
                        stream = point_archive.extractfile(member)
                        member.name = f"{point}/{member.name}"
                        archive.addfile(member, stream)
        os.replace(str(results / "raw_summaries.tar.gz") + ".tmp", results / "raw_summaries.tar.gz")
    complete = len(successful) == len(points) and bool(points)
    report = {"status": "SUCCESS" if complete else "INCOMPLETE", "cloud_schema": CLOUD_SCHEMA,
              "fingerprint": meta["payload_fingerprint"], "treatments": meta.get("treatments", []),
              "expected_rows_per_treatment": meta.get("expected_rows_per_treatment"),
              "run_mode": meta.get("run_mode", "sequence"),
              "study_fingerprint": meta.get("study_fingerprint"),
              "sequence_start": meta.get("sequence_start",1), "sequence_end": meta.get("sequence_end",6 if meta.get("run_mode","sequence")=="sequence" else 1),
              "total_points": len(points), "successful_points": len(successful),
              "expected_point_ids": points, "successful_point_ids": successful,
              "missing_point_ids": sorted(set(points) - set(successful)),
              "excluded_point_ids": meta.get("excluded_point_ids", []),
              "output_sha256": sha256_file(output), "output_name": output.name,
              "raw_sha256": sha256_file(results / "raw_summaries.tar.gz") if meta.get("save_raw_summaries") else None,
              "failures": [list(o) for o in outcomes if not o[1]]}
    atomic_json(results / "completion.json", report)
    return 0 if complete else 2


def main():
    work = Path(os.environ.get("DSSAT_WORK_DIR", "/dev/shm/dssat_work"))
    meta = json.loads((work / "scenario_meta.json").read_text(encoding="utf-8"))
    run_mode = str(meta.get("run_mode", "sequence")).lower()
    points = meta["expected_point_ids"]
    spatial = {}
    if run_mode != "tasks":
        spatial = json.loads((work / "spatial_meta.json").read_text(encoding="utf-8"))
        validate_spatial(spatial, points, require_cropland=bool(meta.get("require_cropland", True)))
    binary = str(Path(os.environ["DSSAT_CSM"]).resolve(strict=True))
    meta["binary_sha256"] = sha256_file(binary)
    # Variables that change results of the Rust version (dssat-csm).
    meta["dssat_settings"] = {name: os.environ[name] for name in ("DSSAT_RELEASE", "DSSAT_METHANE", "DSSAT_FMOPT")
                              if os.environ.get(name)}
    atomic_json(work / "results" / "provenance.json", {
        "payload": json.loads((work / "payload_manifest.json").read_text(encoding="utf-8")),
        "binary_sha256": sha256_file(binary), "dssat_settings": meta["dssat_settings"], "cloud_schema": CLOUD_SCHEMA})
    workers = min(os.cpu_count() or 1, int(meta.get("workers", os.cpu_count() or 1)))
    outcomes = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        tasks = [pool.submit(simulate_point, (str(work), p, meta, spatial, binary)) for p in points]
        for future in as_completed(tasks):
            outcomes.append(future.result())
            print(f"Points completed: {len(outcomes)}/{len(points)} {outcomes[-1]}", flush=True)
    return consolidate(work, meta, points, outcomes)


if __name__ == "__main__":
    raise SystemExit(main())
