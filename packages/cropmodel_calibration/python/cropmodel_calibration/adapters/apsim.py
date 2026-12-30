"""APSIM Next Generation adapter.

Candidate parameters are applied with APSIM's supported command language rather
than by editing the version-sensitive ``.apsimx`` JSON representation.  Each run
is isolated in a hash/provenance directory and parsed into the shared tidy
simulation schema.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import shutil
from contextlib import closing
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pandas as pd

from .base import AdapterSetup, SIMULATED_SCHEMA, empty_simulated
from cropmodel_calibration.observations import Observations
from ..spawn import SpawnResult
from cropmodel_calibration.spawn import _effective_theta, theta_hash
import logging

_LOG = logging.getLogger(__name__)


def _sha1(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _apsim_config(cfg: dict) -> dict:
    return cfg.get("apsim", cfg.get("model", {}).get("apsim", {})) or {}


def resolve_apsim_executable(cfg: dict) -> Path:
    """Resolve configured/PATH executables, then installed macOS app bundles."""
    block = _apsim_config(cfg)
    command = block.get('command')
    if command is not None:
        if not isinstance(command, list) or not command or not all(isinstance(x, str) and x for x in command):
            raise ValueError('apsim.command must be a nonempty list of strings')
        executable = Path(command[0]).expanduser()
        if not executable.is_absolute() or not executable.is_file():
            raise ValueError('apsim.command[0] must be an absolute executable path')
        # Keep virtual-environment interpreter symlinks intact.
        return executable.absolute()
    configured = (
        block.get("executable")
        or (cfg.get("model", {}) or {}).get("executable")
        or os.environ.get("CROPMODELCAL_APSIM_EXE")
        or os.environ.get("APSIM_MODELS_EXE")
    )
    candidates = []
    if configured:
        candidates.append(Path(str(configured)).expanduser())
    for name in ("Models", "Models.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    candidates.extend(sorted(Path("/Applications").glob("APSIM*.app/Contents/Resources/bin/Models")))
    candidates.extend(sorted(Path("/Applications").glob("APSIM*.app/Contents/MacOS/Models")))
    candidates.extend(sorted(Path("/Applications").glob("APSIM*.app/Contents/Resources/bin/Models.exe")))
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise FileNotFoundError(
        "APSIM Next Generation command-line executable was not found. Set "
        "apsim.executable or CROPMODELCAL_APSIM_EXE."
    )


def _experiment_record(cfg: dict, exp_id: str) -> dict:
    records = _apsim_config(cfg).get("experiments", {}) or {}
    record = records.get(str(exp_id))
    if isinstance(record, str):
        record = {"file": record}
    if not isinstance(record, dict):
        raise ValueError(
            f"APSIM experiment {exp_id!r} needs apsim.experiments.{exp_id}.file."
        )
    if not record.get("file"):
        raise ValueError(f"APSIM experiment {exp_id!r} has no .apsimx file.")
    return dict(record)


def _launch_command(cfg, executable):
    command = _apsim_config(cfg).get('command')
    return [str(executable), *(command[1:] if command else [])]


def _resolve_model_path(cfg: dict, value: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        config_path = cfg.get("_config_path")
        base = Path(config_path).resolve().parent if config_path else Path.cwd()
        path = base / path
    return path.resolve()


def _format_value(value: Any, spec: dict) -> str:
    value_type = str(spec.get("apsim_type", spec.get("type", "number"))).lower()
    if value_type in {"bool", "boolean"}:
        text = str(value).lower()
        if text in {"true", "1", "1.0"}:
            return "true"
        if text in {"false", "0", "0.0"}:
            return "false"
        raise ValueError("APSIM boolean values must be true/false or 0/1.")
    if value_type in {"int", "integer"}:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("APSIM integer parameter must be finite")
        return str(int(round(number)))
    if value_type in {"str", "string", "date"}:
        text = str(value)
        if "\n" in text or "\r" in text:
            raise ValueError("APSIM command values cannot contain newlines.")
        return text
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("APSIM numeric values must be finite.")
    return format(number, ".15g")


def _overrides(cfg: dict, exp_id: str) -> dict[str, Any]:
    """Return fixed APSIM path overrides, with experiment values taking priority."""
    common = _apsim_config(cfg).get("overrides", {}) or {}
    record = _experiment_record(cfg, exp_id)
    local = record.get("overrides", {}) or {}
    if not isinstance(common, dict) or not isinstance(local, dict):
        raise ValueError("APSIM overrides must map model paths to values.")
    return {**common, **local}


def _render_override(target: str, raw: Any) -> str:
    spec: dict[str, Any] = {}
    value = raw
    if isinstance(raw, dict):
        if "value" not in raw:
            raise ValueError(f"APSIM override {target!r} needs a value.")
        value = raw["value"]
        spec = dict(raw)
        if "type" in spec and "apsim_type" not in spec:
            spec["apsim_type"] = spec["type"]
    else:
        spec["apsim_type"] = (
            "boolean" if isinstance(value, bool)
            else "number" if isinstance(value, (int, float))
            else "string"
        )
    operation = str(spec.get("operation", spec.get("apsim_operation", "set"))).lower()
    operator = {"set": "=", "append": "+=", "remove": "-="}.get(operation)
    if operator is None:
        raise ValueError(f"Unsupported APSIM override operation {operation!r}.")
    target = str(target)
    if not target or "\n" in target or "\r" in target:
        raise ValueError("APSIM override paths must be non-empty single-line strings.")
    return f"{target}{operator}{_format_value(value, spec)}"


def render_commands(
    source_file: Path,
    candidate_file: Path,
    theta: dict,
    param_specs: list[dict],
    exp_id: str,
    overrides: dict[str, Any] | None = None,
) -> str:
    """Render a deterministic APSIM command-language candidate."""
    effective = _effective_theta(theta, param_specs, exp_id, None)
    lines = [f"load {source_file}"]
    lines.extend(_render_override(target, value) for target, value in (overrides or {}).items())
    applied = set()
    for spec in param_specs:
        name = spec["name"]
        base = spec.get("base_name", name)
        if name not in effective and base not in effective:
            continue
        target = spec.get("apsim_path", spec.get("target"))
        if not target:
            continue
        value = effective.get(name, effective.get(base))
        operation = str(spec.get("apsim_operation", "set")).lower()
        operator = {"set": "=", "append": "+=", "remove": "-="}.get(operation)
        if operator is None:
            raise ValueError(
                f"Unsupported apsim_operation {operation!r} for parameter {name}."
            )
        lines.append(f"{target}{operator}{_format_value(value, spec)}")
        applied.add(name)
    requested = {
        spec["name"] for spec in param_specs
        if spec["name"] in effective and spec.get("active", False)
    }
    missing = sorted(requested - applied)
    if missing:
        raise ValueError(
            "Active APSIM parameters have no apsim_path/target: " + ", ".join(missing)
        )
    lines.extend([f"save {candidate_file}", "run"])
    return "\n".join(lines) + "\n"


def _report_blocks(cfg: dict) -> list[dict]:
    reports = _apsim_config(cfg).get("reports", {}) or {}
    if isinstance(reports, list):
        return [dict(block) for block in reports]
    blocks = []
    for kind in ("timeseries", "scalar", "phenology"):
        raw = reports.get(kind)
        if not raw:
            continue
        for block in raw if isinstance(raw, list) else [raw]:
            record = dict(block)
            record.setdefault("kind", kind)
            blocks.append(record)
    return blocks


def _read_sqlite_table(database: Path, table: str) -> pd.DataFrame:
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.execute("PRAGMA query_only=ON")
        escaped = table.replace('"', '""')
        return pd.read_sql_query(f'SELECT * FROM "{escaped}"', connection)


def _read_report(run_dir: Path, candidate_stem: str, table: str) -> pd.DataFrame:
    # APSIM CSV exports round report values; retain database precision when available.
    db_candidates = [run_dir / f"{candidate_stem}.db"]
    db_candidates.extend(sorted(run_dir.glob("*.db")))
    for database in dict.fromkeys(db_candidates):
        if not database.is_file():
            continue
        try:
            return _read_sqlite_table(database, table)
        except (sqlite3.Error, pd.errors.DatabaseError) as exc:
            logging.getLogger(__name__).debug("SQLite report %s in %s unavailable (%s); trying next source", table, database, exc)
            continue
    csv_candidates = [run_dir / f"{candidate_stem}.{table}.csv", run_dir / f"{table}.csv"]
    csv_candidates.extend(sorted(run_dir.glob(f"*.{table}.csv")))
    for path in dict.fromkeys(csv_candidates):
        if path.is_file() and path.stat().st_size:
            return pd.read_csv(path)
    raise FileNotFoundError(f"APSIM report table {table!r} was not exported in {run_dir}.")


def parse_reports(
    run_dir: Path,
    candidate_stem: str,
    cfg: dict,
    exp_id: str,
    units: list[int] | None,
) -> tuple[pd.DataFrame, dict[str, pd.DataFrame]]:
    """Read configured APSIM reports and normalize them to tidy rows."""
    rows = []
    raw_outputs: dict[str, pd.DataFrame] = {}
    default_treatment = int((units or [1])[0])
    engine = cfg.get("engine", {}) or {}
    outputs_by_kind = {
        "timeseries": set((engine.get("timeseries_outputs", {}) or {}).values()),
        "scalar": set((engine.get("scalar_outputs", {}) or {}).values()),
        "phenology": set((engine.get("scalar_outputs", {}) or {}).values()),
    }

    for block in _report_blocks(cfg):
        table = str(block.get("table", block.get("name", "Report")))
        kind = str(block.get("kind", "timeseries")).lower()
        try:
            frame = _read_report(run_dir, candidate_stem, table)
        except FileNotFoundError:
            if block.get("optional"):
                continue
            raise
        raw_outputs[table] = frame
        date_col = block.get("date_column", "Date")
        treatment_col = block.get("treatment_column")
        columns = block.get("variables") or block.get("columns")
        if isinstance(columns, dict):
            variable_columns = {str(output): str(column) for output, column in columns.items()}
        elif columns:
            variable_columns = {str(column): str(column) for column in columns}
        else:
            variable_columns = {
                str(output): str(output) for output in outputs_by_kind.get(kind, set())
            }
        if kind in {"scalar", "phenology"} and block.get("row", "last") == "last":
            frame = (frame.groupby(treatment_col, sort=False).tail(1)
                     if treatment_col and treatment_col in frame else frame.tail(1))
        for _, record in frame.iterrows():
            treatment = default_treatment
            if treatment_col and treatment_col in frame.columns:
                parsed = pd.to_numeric(pd.Series([record.get(treatment_col)]), errors="coerce").iloc[0]
                if pd.notna(parsed):
                    treatment = int(parsed)
            date = pd.NaT
            if date_col and date_col in frame.columns:
                date = pd.to_datetime(record.get(date_col), errors="coerce")
            for variable, column in variable_columns.items():
                if column not in frame.columns:
                    continue
                value = pd.to_numeric(pd.Series([record.get(column)]), errors="coerce").iloc[0]
                if pd.isna(value) or not math.isfinite(float(value)):
                    continue
                unit_map = block.get("units", {}) or {}
                scale_map = block.get("scale", {}) or {}
                offset_map = block.get("offset", {}) or {}
                scaled = float(value) * float(scale_map.get(variable, 1.0)) + float(offset_map.get(variable, 0.0))
                if not math.isfinite(scaled):
                    raise ValueError(f"Nonfinite converted APSIM report value: {variable}")
                rows.append({
                    "exp_id": str(exp_id),
                    "treatment": treatment,
                    "variable": variable,
                    "kind": kind,
                    "date": date if kind == "timeseries" else pd.NaT,
                    "value": scaled,
                    "unit": str(unit_map.get(variable, "")),
                })
    simulated = pd.DataFrame(rows, columns=SIMULATED_SCHEMA) if rows else empty_simulated()
    return simulated, raw_outputs


def _input_files(cfg, exp_id):
    """Track template file references, file overrides and explicit extra inputs."""
    source = _resolve_model_path(cfg, _experiment_record(cfg, exp_id)["file"])
    refs = {}
    def add(value, base, required=True):
        if not isinstance(value, str) or not value:
            return
        path = Path(value).expanduser()
        path = (base / path).resolve() if not path.is_absolute() else path.resolve()
        if not path.is_file():
            if required:
                raise FileNotFoundError(f"APSIM input file not found: {path}")
            return
        refs[str(path)] = _sha1(path)
    def visit(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key.lower() in {"filename", "fullfilename"}:
                    add(value, source.parent, required=False)
                else:
                    visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)
    visit(json.loads(source.read_text(encoding="utf-8-sig")))
    for target, value in _overrides(cfg, exp_id).items():
        if isinstance(value, dict):
            value = value.get("value")
        if str(target).lower().endswith("filename"):
            add(value, source.parent)
    for value in _experiment_record(cfg, exp_id).get("input_files", []):
        add(value, source.parent)
    return refs


def _complete(simulated, cfg, units):
    if simulated.empty:
        return False
    required = []
    engine = cfg.get("engine", {})
    for block in _report_blocks(cfg):
        if block.get("optional"):
            continue
        kind = block.get("kind", "timeseries")
        variables = block.get("variables", block.get("columns"))
        if variables is None:
            variables = list(engine.get("timeseries_outputs" if kind == "timeseries"
                                        else "scalar_outputs", {}).values())
        required.extend((kind, variable) for variable in variables)
    return all(not simulated[(simulated["treatment"] == unit)
                             & (simulated["kind"] == kind)
                             & (simulated["variable"] == variable)].empty
               for unit in (units or [1]) for kind, variable in required)


def _model_nodes(model: dict, model_type: str) -> list[tuple[str, dict]]:
    """``(command-language path, node)`` of every enabled model of one type."""
    found = []

    def visit(node, parent):
        if not isinstance(node, dict) or node.get("Enabled") is False:
            return
        path = f"{parent}.{node.get('Name', '')}"
        if str(node.get("$type", "")).split(",")[0].strip() in (
                f"Models.{model_type}", f"Models.Climate.{model_type}"):
            found.append((path, node))
        for child in node.get("Children") or []:
            visit(child, path)

    visit(model, "")
    return found


def _overridden(overrides: dict, node: dict, fields: tuple[str, ...]):
    """Value of ``fields`` in one model, after the configured overrides."""
    value = next((node[name] for name in fields if node.get(name)), None)
    name = re.escape(str(node.get("Name", "")))
    for target, raw in overrides.items():
        if re.search(rf"(^|[.\[]){name}\]?\.({'|'.join(fields)})$", str(target).strip()):
            value = raw.get("value") if isinstance(raw, dict) else raw
    return value


def last_weather_day(path: str | Path) -> pd.Timestamp | None:
    """Date of the last record in an APSIM ``.met`` or ``.csv`` weather file.

    ``None`` when the file has no ``year`` and ``day`` columns and no ``date`` column.
    """
    header, last, first = None, None, 0
    for line in Path(path).read_text(encoding="latin-1").splitlines():
        line = line.split("!")[0].strip()
        values = [value for value in re.split(r"[,\s]+", line.lower()) if value]
        if not values or "=" in line:
            continue
        if header is None:
            if {"year", "day"} <= set(values) or "date" in values:
                header = values
                first = header.index("date" if "date" in header else "year")
        elif len(values) > first and values[first][0].isdigit():
            last = values
    if last is None:
        return None
    if "date" in header:
        text = last[header.index("date")]
        year_first = re.match(r"\d{4}\D", text) is not None
        day = pd.to_datetime(text, dayfirst=not year_first, errors="coerce")
        return None if pd.isna(day) else day.normalize()
    year, day = (int(float(last[header.index(name)])) for name in ("year", "day"))
    return pd.Timestamp(year, 1, 1) + pd.Timedelta(days=day - 1)


def _weather_ends(cfg: dict, exp_id: str, model: dict, executable: Path) -> pd.Timestamp | None:
    """Last day with weather for every simulation of one ``.apsimx`` file."""
    source = _resolve_model_path(cfg, _experiment_record(cfg, exp_id)["file"])
    days = []
    for _, node in _model_nodes(model, "Weather"):
        name = _overridden(_overrides(cfg, exp_id), node, ("FileName", "FullFileName"))
        if not name:
            continue
        # %root% is the APSIM installation folder, which holds bin/Models.
        path = Path(str(name).replace("%root%", str(Path(executable).parent.parent)).replace("\\", "/"))
        path = path if path.is_absolute() else source.parent / path
        day = last_weather_day(path) if path.is_file() else None
        if day is None:
            _LOG.warning("%s: the last day of weather file %s is unknown; the simulation end "
                         "date stays as it is.", exp_id, name)
            continue
        days.append(day)
    return min(days) if days else None


def limit_to_weather(cfg: dict, executable: Path) -> dict[str, pd.Timestamp]:
    """End every simulation that outlasts its weather file on the last day with weather.

    APSIM stops with an error when the clock passes the weather record. The end date is
    set in ``cfg`` (changed in place) as a fixed override of the experiment. End-of-season
    reports become optional, because an unharvested crop does not fill them. Returns the
    last day with weather of the experiments that were shortened.
    """
    block = _apsim_config(cfg)
    ends = {}
    for exp_id in [str(value) for value in cfg.get("experiments", []) or block.get("experiments", {})]:
        record = _experiment_record(cfg, exp_id)
        model = json.loads(_resolve_model_path(cfg, record["file"]).read_text(encoding="utf-8-sig"))
        overrides = _overrides(cfg, exp_id)
        clocks = []
        for path, node in _model_nodes(model, "Clock"):
            end = _overridden(overrides, node, ("End", "EndDate"))
            if not end:                     # APSIM then ends with the weather file
                continue
            end = str(end)
            if re.match(r"\d{4}-\d{2}-\d{2}", end):
                clocks.append((path, pd.Timestamp(end[:10])))
            else:
                _LOG.warning("%s: the end date '%s' of %s is not a YYYY-MM-DD date; it stays as it is.",
                             exp_id, end, path)
        last = _weather_ends(cfg, exp_id, model, executable) if clocks else None
        late = [path for path, end in clocks if last is not None and end > last]
        if not late:
            continue
        record["overrides"] = {**(record.get("overrides") or {}),
                               **{f"{path}.End": last.strftime("%Y-%m-%d") for path in late}}
        block["experiments"][exp_id] = record
        ends[exp_id] = last
    if ends:
        block["reports"] = [
            report if report.get("kind", "timeseries") == "timeseries" else {**report, "optional": True}
            for report in _report_blocks(cfg)]
    return ends


def _provenance(
    cfg: dict,
    source_file: Path,
    executable: Path,
    exp_id: str,
    param_specs: list[dict],
    effective_theta: dict,
) -> dict:
    return {
        "schema": 2,
        "inputs": _input_files(cfg, exp_id),
        "implementation": _sha1(Path(__file__)),
        "process_implementation": _process_fingerprint(),
        "platform": "apsim_ng",
        "source": {"path": str(source_file), "sha1": _sha1(source_file)},
        "executable": {"path": str(executable), "sha1": _sha1(executable)},
        "command": _launch_command(cfg, executable),
        "command_files": {arg: _sha1(Path(arg)) for arg in _launch_command(cfg, executable)[1:]
                          if Path(arg).is_file()},
        "experiment": str(exp_id),
        "parameter_specs": param_specs,
        "effective_theta": effective_theta,
        "reports": _report_blocks(cfg),
        "overrides": _overrides(cfg, exp_id),
    }


def spawn_and_run_apsim(
    theta: dict,
    *,
    exp_id: str,
    cfg: dict,
    crop: dict,
    param_specs: list[dict],
    run_root: Path,
    treatments: list[int] | None = None,
    exe: Path,
    timeout: int = 600,
) -> SpawnResult:
    """Materialize, run, and parse one APSIM candidate."""
    record = _experiment_record(cfg, exp_id)
    source_file = _resolve_model_path(cfg, record["file"])
    if not source_file.is_file():
        return SpawnResult(
            status="error", run_dir=Path(run_root), theta=theta,
            message=f"APSIM source file not found: {source_file}",
        )
    effective = _effective_theta(theta, param_specs, exp_id, None)
    try:
        provenance = _provenance(cfg, source_file, Path(exe), exp_id, param_specs, effective)
    except (OSError, ValueError) as exc:
        return SpawnResult(status="error", run_dir=Path(run_root), theta=theta, message=str(exc))
    provenance["units"] = list(treatments or [1])
    blob = json.dumps(provenance, sort_keys=True, separators=(",", ":"), default=str)
    provenance_hash = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]
    run_dir = Path(run_root).resolve() / str(exp_id) / f"s_{theta_hash(theta)}_{provenance_hash}"
    candidate = run_dir / "candidate.apsimx"
    commands = run_dir / "commands.txt"
    manifest = run_dir / "spawn_manifest.json"
    run_dir.mkdir(parents=True, exist_ok=True)

    from filelock import FileLock
    with FileLock(str(run_dir) + ".lock", timeout=timeout or 600) as lock:
        try:
            recorded = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            recorded = None
        if cfg.get("calibrator", {}).get("cache_spawns", True) and recorded == provenance:
            try:
                simulated, outputs = parse_reports(
                    run_dir, candidate.stem, cfg, exp_id, treatments
                )
                if _complete(simulated, cfg, treatments):
                    return SpawnResult(
                        status="cached", run_dir=run_dir, theta=theta,
                        simulated=simulated, outputs=outputs,
                        effective_theta=effective,
                    )
            except Exception as exc:  # noqa: BLE001 - any unreadable cache means rerun
                _LOG.warning("APSIM cache in %s is unreadable (%s); rerunning", run_dir, exc)

        # Remove stale outputs and success markers before retrying or bypassing cache.
        for stale in run_dir.iterdir():
            if stale.is_file():
                stale.unlink()
        try:
            # Stage relative template inputs without modifying the template JSON.
            for name in provenance["inputs"]:
                src = Path(name)
                if src.is_relative_to(source_file.parent):
                    relative = src.relative_to(source_file.parent)
                    dst = run_dir / relative
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
            # APSIM names its database/CSV outputs after the first loaded file even
            # when a command later saves under another name. Copy the immutable
            # template first, then load and edit that isolated candidate.
            shutil.copy2(source_file, candidate)
            command_text = render_commands(
                candidate, candidate, theta, param_specs, exp_id,
                overrides=_overrides(cfg, exp_id),
            )
            commands.write_text(command_text, encoding="utf-8")
        except Exception as exc:
            return SpawnResult(
                status="error", run_dir=run_dir, theta=theta,
                message=f"APSIM command generation failed: {exc}",
                effective_theta=effective,
            )

        invocation = [*_launch_command(cfg, exe), "--apply", str(commands), "--csv", "--single-threaded"]
        try:
            from cropmodel_runtime.process import execute
            class LockDescriptor:
                def fileno(self):
                    return lock._context.lock_file_fd
            execute(invocation, run_dir, timeout,
                    lock_stream=LockDescriptor() if os.name != "nt" else None)
        except Exception as exc:
            return SpawnResult(
                status="error", run_dir=run_dir, theta=theta,
                message=f"APSIM execution failed: {exc}", effective_theta=effective,
            )
        try:
            simulated, outputs = parse_reports(
                run_dir, candidate.stem, cfg, exp_id, treatments
            )
        except Exception as exc:
            return SpawnResult(
                status="error", run_dir=run_dir, theta=theta,
                message=f"APSIM output parsing failed: {exc}", effective_theta=effective,
            )
        if not _complete(simulated, cfg, treatments):
            return SpawnResult(
                status="error", run_dir=run_dir, theta=theta,
                message="APSIM produced no configured calibration output rows.",
                outputs=outputs, effective_theta=effective,
            )
        temporary_manifest = manifest.with_suffix(".tmp")
        temporary_manifest.write_text(
            json.dumps(provenance, indent=2, sort_keys=True, default=str) + "\n",
            encoding="utf-8",
        )
        temporary_manifest.replace(manifest)
        return SpawnResult(
            status="success", run_dir=run_dir, theta=theta, simulated=simulated,
            outputs=outputs, effective_theta=effective,
        )


class APSIMAdapter:
    def residuals(self, results, obs_table, cfg):
        from ..neutral_objective import _adapter_residuals
        return _adapter_residuals(results, obs_table, cfg)

    name = "apsim_ng"

    def setup(self, cfg: dict) -> AdapterSetup:
        executable = resolve_apsim_executable(cfg)
        experiments = [str(value) for value in cfg.get("experiments", [])]
        if not experiments:
            experiments = [str(value) for value in _apsim_config(cfg).get("experiments", {})]
        if not experiments:
            raise ValueError("At least one APSIM experiment must be configured.")
        for exp_id in experiments:
            _experiment_record(cfg, exp_id)
        source = cfg.get("source", {}) or {}
        if "table" in source:
            observations = Observations(source["table"])
        elif cfg.get('observation_sources'):
            observations = Observations.from_sources(cfg, experiments)
        else:
            observation_path = source.get("observations")
            if not observation_path or observation_path == "dssat":
                raise ValueError(
                    "APSIM currently requires source.observations as a tidy CSV path "
                    "or source.table as an in-memory table."
                )
            observations = Observations.from_csv(_resolve_model_path(cfg, observation_path))
        units = {}
        for exp_id in experiments:
            raw = _experiment_record(cfg, exp_id).get("units", [1])
            if isinstance(raw, (str, int)):
                raw = [raw]
            units[exp_id] = [int(value) for value in raw]
        model = {"platform": self.name, "apsim": _apsim_config(cfg)}
        return AdapterSetup(
            model=model,
            executable=executable,
            observations=observations,
            experiments=experiments,
            units=units,
        )

    def limit_to_weather(self, cfg: dict) -> dict[str, pd.Timestamp]:
        return limit_to_weather(cfg, resolve_apsim_executable(cfg))

    def run(self, theta: dict, **job):
        return spawn_and_run_apsim(theta, **job)

    def fingerprint(self, cfg: dict, setup: AdapterSetup) -> dict:
        return {
            "platform": self.name,
            "experiments": {
                exp_id: _provenance(cfg, _resolve_model_path(cfg, _experiment_record(cfg, exp_id)["file"]),
                                    setup.executable, exp_id, [], {})
                for exp_id in setup.experiments
            },
        }

    def collect_outputs(self, result, output_files=None):
        return neutral_output_tables(result, output_files)


def neutral_output_tables(result, output_files=None):
    """Collect adapter reports using the shared impact-atlas schema."""
    frames, manifest = [], []
    for name, table in (getattr(result, 'outputs', None) or {}).items():
        if not isinstance(table, pd.DataFrame):
            continue
        if output_files and name not in output_files and f'{name}.csv' not in output_files:
            continue
        manifest.append({'source_file': name, 'exists': not table.empty, 'size_bytes': int(table.memory_usage(deep=True).sum())})
        date = next((c for c in ('Date', 'date', 'Clock.Today') if c in table), None)
        treatment = next((c for c in ('Treatment', 'treatment', 'TRNO') if c in table), None)
        for column in table:
            if column in {date, treatment, 'SimulationID', 'Cycle'}:
                continue
            values = pd.to_numeric(table[column], errors='coerce')
            if not values.notna().any():
                continue
            frames.append(pd.DataFrame({'source_file': name, 'variable': column,
                                        'value': values, 'row_index': range(len(table)),
                                        'date': pd.to_datetime(table[date], errors='coerce') if date else pd.NaT,
                                        'treatment': table[treatment] if treatment else 1}))
    if not frames and isinstance(getattr(result, 'simulated', None), pd.DataFrame):
        long = result.simulated.copy()
        if not long.empty:
            long['source_file'] = long['kind']
            long['row_index'] = range(len(long))
            manifest = [{'source_file': name, 'exists': True, 'size_bytes': 0} for name in long.kind.unique()]
    else:
        long = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return {'long': long, 'manifest': pd.DataFrame(manifest)}


def _process_fingerprint():
    from cropmodel_runtime import process
    directory = Path(process.__file__).parent
    return {name: _sha1(directory / name) for name in
            ('process.py', '_posix_worker.py', '_windows.py', '_windows_worker.py')}
