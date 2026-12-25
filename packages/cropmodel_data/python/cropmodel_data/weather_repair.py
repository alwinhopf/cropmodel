"""General DSSAT .WTH weather repair utilities.

Short gaps and invalid temperature pairs are fixed after weather retrieval, not
inside individual providers, so optional behavior applies to every weather
source.
"""

from __future__ import annotations

from .input_quality import WEATHER, _bad
from .weather_format import format_wth_value, wind_run

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

DEFAULT_WEATHER_REPAIR_VARS = ("SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND")
# Header written by every provider here; other DSSAT column layouts are also read.
PROVIDER_HEADER = "@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND"
_COLUMN_ALIASES = {"DEWP": "TDEW", "RHUM": "RH2M"}


def _append_log(path: str | Path | None, lines: Iterable[str]) -> None:
    if not path:
        return
    lines = list(lines)
    if not lines:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        for line in lines:
            fh.write(str(line) + "\n")


def _timestamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _header_columns(line: str) -> list[tuple[str, int, int]]:
    """Return (name, start, end) per column; DSSAT values end where their label ends."""
    columns, start = [], 0
    for match in re.finditer(r"[^\s@]+", line.split("!")[0]):
        name = match.group().upper()
        columns.append((_COLUMN_ALIASES.get(name, name), start, match.end()))
        start = match.end()
    return columns


def _find_header(lines: list[str]) -> int | None:
    """Find the daily table: DATE first, then at least one forcing variable, in any order."""
    for i, line in enumerate(lines):
        if line.lstrip().startswith("@"):
            names = [column[0] for column in _header_columns(line)]
            if names[:1] == ["DATE"] and {"SRAD", "TMAX", "TMIN", "RAIN"} & set(names):
                return i
    return None


def _provider_layout(header: str) -> bool:
    return header.upper().split() == PROVIDER_HEADER.split()


def _date_label(value) -> str:
    d = _date_from_code(value)
    if d is not None:
        return str(d)
    return str(value).strip()


def _date_from_code(value):
    txt = str(value).strip()
    if len(txt) < 4 or not txt.isdigit():
        return None
    try:
        year = int(txt[:-3])
        doy = int(txt[-3:])
        if year < 100:
            year = 1900 + year if year >= 80 else 2000 + year
        out = datetime(year, 1, 1).date() + timedelta(days=doy - 1)
        if out.year != year:
            return None
        return out
    except Exception:  # noqa: BLE001
        return None


def _code_from_date(value, digits: int = 7) -> str:
    code = f"{value.year}{value.timetuple().tm_yday:03d}"
    return code[2:] if digits == 5 else code


def _row_cells(line: str, columns):
    """Return the value spans and texts of one row of a non-provider layout.

    Whitespace fields are used when there is one per column. Otherwise (blank
    or touching values) the header's columns are used, as DSSAT does.
    """
    ends = [match.end() for match in re.finditer(r"\S+", line)]
    if len(ends) == len(columns):
        spans = list(zip([0] + ends[:-1], ends))
    else:
        spans = [(start, end) for _, start, end in columns]
    cells = [line[start:end].strip() for start, end in spans]
    try:
        valid = cells[0].isdigit() and len(cells[0]) in (5, 7)
        [float(cell) for cell in cells[1:] if cell and cell not in ("NA", "NaN", "Inf", "-Inf")]
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f"Malformed DSSAT daily weather row: {line!r}")
    return spans, cells


def _parse_layout_rows(data_lines, header: str) -> pd.DataFrame:
    """Read the forcing variables a non-provider header names; absent ones are missing."""
    columns = _header_columns(header)
    names = [column[0] for column in columns]
    raw = pd.DataFrame([_row_cells(line, columns)[1] for line in data_lines])
    dat = pd.DataFrame({"DATE": raw[0]})
    for var in DEFAULT_WEATHER_REPAIR_VARS:
        dat[var] = (pd.to_numeric(raw[names.index(var)], errors="coerce").astype(float)
                    if var in names else np.nan)
        dat.loc[~np.isfinite(dat[var]) | np.isclose(dat[var], -99.0), var] = np.nan
    return dat


def _parse_daily_rows(data_lines):
    """Read fixed columns first; retain legacy whitespace rows without dropping days."""
    rows = []
    missing = {"NA", "NaN", "Inf", "-Inf"}
    for line in data_lines:
        parts = [line[:7].strip()] + [line[i:i + 6].strip() for i in range(7, 49, 6)]
        def valid(fields):
            if len(fields) != 8 or not fields[0].isdigit() or len(fields[0]) not in (5, 7):
                return False
            try:
                for value in fields[1:]:
                    if value not in missing:
                        float(value)
                return True
            except ValueError:
                return False
        if len(line.rstrip()) != 49 or not valid(parts):
            parts = line.split()
        if not valid(parts):
            raise ValueError(f"Malformed DSSAT daily weather row: {line!r}")
        rows.append(parts)
    dat = pd.DataFrame(rows, columns=("DATE", *DEFAULT_WEATHER_REPAIR_VARS))
    for col in DEFAULT_WEATHER_REPAIR_VARS:
        dat[col] = pd.to_numeric(dat[col], errors="coerce")
        dat.loc[~np.isfinite(dat[col]) | np.isclose(dat[col], -99.0), col] = np.nan
    return dat


def _parse_wth(path: str | Path, log_file: str | Path | None = None, issue: str = "WEATHER_QA"):
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Weather file not found: {path}")
    lines = path.read_text(encoding="utf-8").splitlines()
    header_idx = _find_header(lines)
    pid = path.stem
    if header_idx is None or header_idx >= len(lines) - 1:
        _append_log(log_file, [
            f"{_timestamp()} file={path.name} id={pid} issue={issue} "
            "status=skipped reason=no_DSSAT_weather_header"
        ])
        return lines, header_idx, pid, pd.DataFrame(), "skipped_no_header"

    data_lines = [line for line in lines[header_idx + 1:] if line.strip() and line.strip()[0].isdigit()]
    if not data_lines:
        _append_log(log_file, [
            f"{_timestamp()} file={path.name} id={pid} issue={issue} "
            "status=skipped reason=no_weather_rows"
        ])
        return lines, header_idx, pid, pd.DataFrame(), "skipped_no_rows"

    header = lines[header_idx]
    if any(line.lstrip().startswith("@") and line.split() != header.split() for line in lines[header_idx + 1:]):
        raise ValueError(f"{path} has more than one daily table; split it before repair")
    dat = _parse_daily_rows(data_lines) if _provider_layout(header) else _parse_layout_rows(data_lines, header)
    dat["_DATE_OBJ"] = dat["DATE"].map(_date_from_code)
    return lines, header_idx, pid, dat, "ok"


def _selected_variables(variables, header: str) -> list[str]:
    """Requested variables this file has a column for (all forcing variables by default)."""
    wanted = [str(v).upper() for v in variables]
    wanted = [v for v in wanted if v in DEFAULT_WEATHER_REPAIR_VARS] or list(DEFAULT_WEATHER_REPAIR_VARS)
    present = {column[0] for column in _header_columns(header)}
    return [v for v in wanted if v in present]


def _usable(name: str, values) -> np.ndarray:
    """True where a value is present and physically possible, so it may act as a donor."""
    return np.array([not _bad(float(v), WEATHER[name], name == "SRAD") for v in values], dtype=bool)


def _repair_limits(max_gap_days, window_days) -> tuple[int, int]:
    max_gap_days, window_days = int(max_gap_days), int(window_days)
    if max_gap_days < 1:
        raise ValueError("max_gap_days must be >= 1")
    if window_days < 1:
        raise ValueError("window_days must be >= 1")
    return max_gap_days, window_days


def _temperatures_agree(dat: pd.DataFrame, rows: list[int], var: str, fill: float) -> bool:
    """False when a fill would put TMIN or TDEW above that day's TMAX."""
    if var == "TMAX":
        other = dat.loc[rows, "TMIN"]
        return bool((other.isna() | (other <= fill)).all())
    if var in ("TMIN", "TDEW"):
        other = dat.loc[rows, "TMAX"]
        return bool((other.isna() | (fill <= other)).all())
    return True


def _date_order(dates: list):
    """Row numbers in calendar order, or None when a date is invalid or repeated."""
    if any(d is None for d in dates) or len(set(dates)) != len(dates):
        return None
    return sorted(range(len(dates)), key=dates.__getitem__)


def _calendar_runs(mask: np.ndarray, dates: list, order: list[int]):
    """Yield (row numbers, first date, last date, calendar days) per run of flagged days."""
    for start, end, _ in _missing_runs(np.asarray(mask)[order]):
        rows = order[start:end + 1]
        first, last = dates[rows[0]], dates[rows[-1]]
        yield rows, first, last, (last - first).days + 1


def _donor_rows(by_date: dict, first, last, window_days: int):
    """Rows of the days right before and after a gap, or None when one is absent.

    Neighbours are calendar days. The nearest row of a file with missing dates
    can be weeks away and must not stand in for them.
    """
    days = ([first - timedelta(days=i) for i in range(window_days, 0, -1)]
            + [last + timedelta(days=i) for i in range(1, window_days + 1)])
    rows = [by_date.get(day) for day in days]
    return None if None in rows else rows


def _edited_lines(lines: list[str], header_idx: int, dat: pd.DataFrame) -> list[str]:
    """Rewrite only the changed cells of a file that is not in the provider layout."""
    columns = _header_columns(lines[header_idx])
    names = [column[0] for column in columns]
    source, notes = {}, []
    for line in lines[header_idx + 1:]:
        if line.strip()[:1].isdigit():
            spans, cells = _row_cells(line, columns)
            source[cells[0]] = line, spans, cells
        elif line.strip() and not line.lstrip().startswith("@"):
            notes.append(line)
    rows = []
    for _, row in dat.iterrows():
        code = str(row["DATE"])
        if code not in source:  # inserted day: other columns stay missing
            blank = "".join(("-99" if i else code).rjust(end - start)
                            for i, (_, start, end) in enumerate(columns))
            source[code] = blank, [(start, end) for _, start, end in columns], [code] + ["-99"] * (len(columns) - 1)
        line, spans, cells = source[code]
        line = line.ljust(spans[-1][1])
        for index, var in enumerate(names):
            if var not in DEFAULT_WEATHER_REPAIR_VARS or names.index(var) != index:
                continue
            old = pd.to_numeric(cells[index], errors="coerce")
            if abs((old if np.isfinite(old) else -99.0) - row[var]) < 1e-9:
                continue
            start, end = spans[index]
            token = format_wth_value(row[var], 1).strip()
            if len(token) >= end - start:
                raise ValueError(f"{var} value {token} does not fit its column in {code}")
            line = line[:start] + token.rjust(end - start) + line[end:]
        rows.append(line.rstrip())
    return lines[:header_idx + 1] + notes + rows


def _write_wth(path: str | Path, lines: list[str], header_idx: int, dat: pd.DataFrame) -> None:
    write_dat = dat.copy()
    if "_DATE_OBJ" in write_dat.columns:
        write_dat = write_dat.drop(columns=["_DATE_OBJ"])
    for col in DEFAULT_WEATHER_REPAIR_VARS:
        values = write_dat[col].to_numpy(dtype=float).copy()
        values[~np.isfinite(values)] = -99.0
        write_dat[col] = values
    if not _provider_layout(lines[header_idx]):
        Path(path).write_text("\n".join(_edited_lines(lines, header_idx, write_dat)) + "\n", encoding="utf-8")
        return
    formatted = []
    for _, row in write_dat.iterrows():
        # Match the provider safeguard for near-freezing temperature pairs.
        precision = 2 if abs(row["TMAX"]) < 0.05 and abs(row["TMIN"]) < 0.05 else 1
        line = (
            f"{str(row['DATE']):>7s}"
            f"{format_wth_value(row['SRAD'], 1)}{format_wth_value(row['TMAX'], precision)}{format_wth_value(row['TMIN'], precision)}"
            f"{format_wth_value(row['RAIN'], 1)}{format_wth_value(row['TDEW'], 1)}{format_wth_value(row['RH2M'], 1)}"
            f"{format_wth_value(row['WIND'], 1)}"
        )
        formatted.append(line.replace("-99.0", "  -99"))
    Path(path).write_text("\n".join(lines[:header_idx + 1] + formatted) + "\n", encoding="utf-8")


def _missing_runs(mask: np.ndarray) -> list[tuple[int, int, int]]:
    idx = np.flatnonzero(mask)
    if len(idx) == 0:
        return []
    runs: list[tuple[int, int, int]] = []
    start = int(idx[0])
    prev = int(idx[0])
    for value in idx[1:]:
        value = int(value)
        if value == prev + 1:
            prev = value
        else:
            runs.append((start, prev, prev - start + 1))
            start = prev = value
    runs.append((start, prev, prev - start + 1))
    return runs


def repair_weather_file_missing_values(
    wth_file: str | Path,
    max_gap_days: int = 3,
    window_days: int = 2,
    variables: Iterable[str] = DEFAULT_WEATHER_REPAIR_VARS,
    log_file: str | Path | None = None,
    dry_run: bool = False,
) -> pd.DataFrame:
    """Repair short missing-value gaps in one DSSAT weather file.

    Missing values (``-99``) are filled with the mean of the ``window_days``
    calendar days before and after the gap, for the same variable. Zero and
    negative SRAD count as missing and use one day on each side; exclude SRAD
    from ``variables`` to disable that. A gap stays unrepaired, and is counted
    and logged, when it is longer than ``max_gap_days`` calendar days, when a
    neighbouring day is absent, missing or outside the physical range, or when
    the fill would put TMIN or TDEW above TMAX.
    """

    max_gap_days, window_days = _repair_limits(max_gap_days, window_days)
    path = Path(wth_file)
    lines, header_idx, pid, dat, status = _parse_wth(path, log_file, issue="MISSING_VALUES")
    if status != "ok":
        return pd.DataFrame([{
            "file": str(path), "id": pid, "variable": None,
            "repaired_count": 0, "unrepaired_count": 0, "repaired_runs": 0,
            "status": status,
        }])

    dates = dat["_DATE_OBJ"].tolist()
    order = _date_order(dates)
    by_date = {} if order is None else {d: i for i, d in enumerate(dates)}
    log_lines: list[str] = []
    summary: list[dict] = []

    for var in _selected_variables(variables, lines[header_idx]):
        before = dat[var].to_numpy(dtype=float).copy()
        window = 1 if var == "SRAD" else window_days
        missing = ~np.isfinite(before)
        if var == "SRAD":
            missing |= before <= 0
        counts = {"repaired": 0, "unrepaired": 0}
        repaired_runs = 0

        def note(result, first, last, length, detail):
            counts[result] += length
            log_lines.append(
                f"{_timestamp()} file={path.name} id={pid} variable={var} status={result} "
                f"dates={first}..{last} gap_days={length} {detail}"
            )

        if missing.any() and order is None:
            counts["unrepaired"] = int(missing.sum())
            log_lines.append(f"{_timestamp()} file={path.name} id={pid} variable={var} status=unrepaired "
                             f"count={counts['unrepaired']} reason=invalid_or_duplicate_dates")
        elif missing.any():
            usable = ~missing & _usable(var, before)
            for rows, first, last, span in _calendar_runs(missing, dates, order):
                donors = _donor_rows(by_date, first, last, window)
                if span > max_gap_days:
                    note("unrepaired", first, last, len(rows), f"reason=gap_exceeds_max_{max_gap_days}_days")
                elif donors is None or not usable[donors].all():
                    note("unrepaired", first, last, len(rows), f"reason=insufficient_{window}_day_neighbors")
                else:
                    fill = float(np.mean(before[donors]))
                    if not _temperatures_agree(dat, rows, var, fill):
                        note("unrepaired", first, last, len(rows),
                             f"reason=fill_conflicts_with_temperature fill_value={fill:.4f}")
                        continue
                    dat.loc[rows, var] = fill
                    repaired_runs += 1
                    note("repaired", first, last, len(rows),
                         f"fill_value={fill:.4f} method=mean_{window}_days_before_after "
                         f"neighbor_dates={dates[donors[0]]}..{dates[donors[window - 1]]};"
                         f"{dates[donors[window]]}..{dates[donors[-1]]}")

        summary.append({
            "file": str(path), "id": pid, "variable": var,
            "repaired_count": counts["repaired"], "unrepaired_count": counts["unrepaired"],
            "repaired_runs": repaired_runs,
            "status": "repaired" if counts["repaired"] else (
                "unrepaired_missing" if counts["unrepaired"] else "unchanged"),
        })

    _append_log(log_file, log_lines)
    if not dry_run and any(row["repaired_count"] > 0 for row in summary):
        _write_wth(path, lines, header_idx, dat)
    return pd.DataFrame(summary)


def repair_weather_missing_values(
    weather_dir: str | Path,
    ids: Iterable[str] | None = None,
    max_gap_days: int = 3,
    window_days: int = 2,
    variables: Iterable[str] = DEFAULT_WEATHER_REPAIR_VARS,
    log_file: str | Path | None = None,
    dry_run: bool = False,
) -> pd.DataFrame:
    """Repair short missing-value gaps in DSSAT weather files."""

    weather_dir = Path(weather_dir)
    if not weather_dir.exists():
        raise FileNotFoundError(f"Weather directory not found: {weather_dir}")
    if log_file is None:
        log_file = weather_dir / "weather_repair.log"
    files = sorted(weather_dir.glob("*.WTH"))
    if ids:
        wanted = {f"{str(i)}.WTH" for i in ids}
        files = [f for f in files if f.name in wanted]
    if not files:
        _append_log(log_file, [
            f"{_timestamp()} weather_dir={weather_dir} status=skipped reason=no_weather_files"
        ])
        return pd.DataFrame(columns=[
            "file", "id", "variable", "repaired_count", "unrepaired_count", "repaired_runs", "status"
        ])

    _append_log(log_file, [
        "",
        f"{_timestamp()} weather_dir={weather_dir} status=started files={len(files)} "
        f"max_gap_days={int(max_gap_days)} window_days={int(window_days)} "
        f"variables={','.join(variables)} dry_run={dry_run}",
    ])

    parts = [
        repair_weather_file_missing_values(
            f,
            max_gap_days=max_gap_days,
            window_days=window_days,
            variables=variables,
            log_file=log_file,
            dry_run=dry_run,
        )
        for f in files
    ]
    summary = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    repaired = int(summary["repaired_count"].sum()) if "repaired_count" in summary else 0
    unrepaired = int(summary["unrepaired_count"].sum()) if "unrepaired_count" in summary else 0
    _append_log(log_file, [
        f"{_timestamp()} weather_dir={weather_dir} status=finished "
        f"repaired_values={repaired} unrepaired_values={unrepaired} log_file={log_file}"
    ])
    return summary


def repair_weather_file_temperature_inversions(
    wth_file: str | Path,
    max_gap_days: int = 3,
    window_days: int = 2,
    log_file: str | Path | None = None,
    dry_run: bool = False,
    method: str = "neighbor",
    max_inversion_c: float = 2.0,
) -> pd.DataFrame:
    """Repair short runs of days with ``TMIN > TMAX`` in one DSSAT weather file.

    Runs longer than ``max_gap_days`` calendar days are never changed: they
    point to a systematic error, such as exchanged columns. ``method='swap'``
    exchanges the two values of a day when they differ by at most
    ``max_inversion_c``. ``method='neighbor'`` replaces both with the means of
    the ``window_days`` calendar days before and after the run, which must all
    be present, physically possible and not inverted.
    """

    method = str(method or "neighbor").lower()
    if method not in ("neighbor", "swap"):
        raise ValueError(f"Unknown inversion repair method: {method!r}")
    max_gap_days, window_days = _repair_limits(max_gap_days, window_days)
    max_inversion_c = float(max_inversion_c)  # /* VERIFY: study-specific inversion threshold */
    if max_inversion_c <= 0:
        raise ValueError("max_inversion_c must be positive")
    path = Path(wth_file)
    lines, header_idx, pid, dat, status = _parse_wth(path, log_file, issue="TMIN_GT_TMAX")
    if status != "ok":
        return pd.DataFrame([{
            "file": str(path), "id": pid, "issue": "TMIN_GT_TMAX",
            "repaired_count": 0, "unrepaired_count": 0, "repaired_runs": 0,
            "status": status,
        }])

    tmax = dat["TMAX"].to_numpy(dtype=float).copy()
    tmin = dat["TMIN"].to_numpy(dtype=float).copy()
    inversion = np.isfinite(tmax) & np.isfinite(tmin) & (tmin > tmax)
    dates = dat["_DATE_OBJ"].tolist()
    order = _date_order(dates)
    counts = {"repaired": 0, "unrepaired": 0}
    repaired_runs = 0
    log_lines: list[str] = []

    def note(result, first, last, length, detail):
        counts[result] += length
        log_lines.append(
            f"{_timestamp()} file={path.name} id={pid} issue=TMIN_GT_TMAX status={result} "
            f"dates={first}..{last} gap_days={length} {detail}"
        )

    if inversion.any() and order is None:
        counts["unrepaired"] = int(inversion.sum())
        log_lines.append(f"{_timestamp()} file={path.name} id={pid} issue=TMIN_GT_TMAX status=unrepaired "
                         f"count={counts['unrepaired']} reason=invalid_or_duplicate_dates")
    elif inversion.any():
        by_date = {d: i for i, d in enumerate(dates)}
        usable = ~inversion & _usable("TMAX", tmax) & _usable("TMIN", tmin)
        for rows, first, last, span in _calendar_runs(inversion, dates, order):
            if span > max_gap_days:
                note("unrepaired", first, last, len(rows), f"reason=gap_exceeds_max_{max_gap_days}_days")
            elif method == "swap":
                swapped = 0
                for row in rows:
                    gap = tmin[row] - tmax[row]
                    raw = f"raw_TMAX={tmax[row]:.4f} raw_TMIN={tmin[row]:.4f}"
                    if gap <= max_inversion_c:
                        dat.loc[row, ["TMAX", "TMIN"]] = [tmin[row], tmax[row]]
                        swapped += 1
                        note("repaired", dates[row], dates[row], 1,
                             f"{raw} fill_TMAX={tmin[row]:.4f} fill_TMIN={tmax[row]:.4f} "
                             f"magnitude={gap:.4f} method=swap max_inversion_c={max_inversion_c:.2f}")
                    else:
                        note("unrepaired", dates[row], dates[row], 1,
                             f"{raw} magnitude={gap:.4f} reason=inversion_exceeds_max_{max_inversion_c:.2f}_C")
                repaired_runs += swapped > 0
            else:
                donors = _donor_rows(by_date, first, last, window_days)
                if donors is None or not usable[donors].all():
                    note("unrepaired", first, last, len(rows),
                         f"reason=insufficient_{window_days}_day_valid_temperature_neighbors")
                    continue
                fill_tmax, fill_tmin = float(np.mean(tmax[donors])), float(np.mean(tmin[donors]))
                dat.loc[rows, "TMAX"] = fill_tmax
                dat.loc[rows, "TMIN"] = fill_tmin
                repaired_runs += 1
                note("repaired", first, last, len(rows),
                     f"fill_TMAX={fill_tmax:.4f} fill_TMIN={fill_tmin:.4f} "
                     f"method=mean_{window_days}_days_before_after "
                     f"neighbor_dates={dates[donors[0]]}..{dates[donors[window_days - 1]]};"
                     f"{dates[donors[window_days]]}..{dates[donors[-1]]}")

    _append_log(log_file, log_lines)
    if not dry_run and counts["repaired"] > 0:
        _write_wth(path, lines, header_idx, dat)
    return pd.DataFrame([{
        "file": str(path), "id": pid, "issue": "TMIN_GT_TMAX",
        "repaired_count": counts["repaired"], "unrepaired_count": counts["unrepaired"],
        "repaired_runs": int(repaired_runs),
        "status": "repaired" if counts["repaired"] else (
            "unrepaired_temperature_inversion" if counts["unrepaired"] else "unchanged"),
    }])


def repair_weather_temperature_inversions(
    weather_dir: str | Path,
    ids: Iterable[str] | None = None,
    max_gap_days: int = 3,
    window_days: int = 2,
    log_file: str | Path | None = None,
    dry_run: bool = False,
    method: str = "neighbor",
    max_inversion_c: float = 2.0,
) -> pd.DataFrame:
    """Repair short Tmax/Tmin inversion runs in DSSAT weather files."""

    weather_dir = Path(weather_dir)
    if not weather_dir.exists():
        raise FileNotFoundError(f"Weather directory not found: {weather_dir}")
    if log_file is None:
        log_file = weather_dir / "weather_repair.log"
    files = sorted(weather_dir.glob("*.WTH"))
    if ids:
        wanted = {f"{str(i)}.WTH" for i in ids}
        files = [f for f in files if f.name in wanted]
    if not files:
        _append_log(log_file, [
            f"{_timestamp()} weather_dir={weather_dir} issue=TMIN_GT_TMAX "
            "status=skipped reason=no_weather_files"
        ])
        return pd.DataFrame(columns=[
            "file", "id", "issue", "repaired_count", "unrepaired_count", "repaired_runs", "status"
        ])

    _append_log(log_file, [
        "",
        f"{_timestamp()} weather_dir={weather_dir} issue=TMIN_GT_TMAX status=started "
        f"files={len(files)} method={method} max_inversion_c={float(max_inversion_c):.2f} "
        f"max_gap_days={int(max_gap_days)} window_days={int(window_days)} dry_run={dry_run}",
    ])

    parts = [
        repair_weather_file_temperature_inversions(
            f,
            max_gap_days=max_gap_days,
            window_days=window_days,
            log_file=log_file,
            dry_run=dry_run,
            method=method,
            max_inversion_c=max_inversion_c,
        )
        for f in files
    ]
    summary = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    repaired = int(summary["repaired_count"].sum()) if "repaired_count" in summary else 0
    unrepaired = int(summary["unrepaired_count"].sum()) if "unrepaired_count" in summary else 0
    _append_log(log_file, [
        f"{_timestamp()} weather_dir={weather_dir} issue=TMIN_GT_TMAX status=finished "
        f"repaired_values={repaired} unrepaired_values={unrepaired} log_file={log_file}"
    ])
    return summary


def repair_weather_file_date_gaps(
    wth_file: str | Path,
    max_gap_days: int = 3,
    window_days: int = 2,
    variables: Iterable[str] = DEFAULT_WEATHER_REPAIR_VARS,
    log_file: str | Path | None = None,
    dry_run: bool = False,
) -> pd.DataFrame:
    """Insert short missing DATE rows in one DSSAT weather file.

    Missing calendar rows are repaired only when the contiguous missing-date run
    is no longer than ``max_gap_days`` and all ``window_days`` before and after
    the run exist with physically possible values. Inserted rows receive the
    mean of the neighboring values for each requested variable.
    """

    path = Path(wth_file)
    max_gap_days, window_days = _repair_limits(max_gap_days, window_days)
    lines, header_idx, pid, dat, status = _parse_wth(path, log_file, issue="DATE_GAP")
    if status != "ok":
        return pd.DataFrame([{
            "file": str(path), "id": pid, "issue": "DATE_GAP",
            "repaired_count": 0, "unrepaired_count": 0, "repaired_runs": 0,
            "status": status,
        }])
    if dat["_DATE_OBJ"].isna().any():
        bad = int(dat["_DATE_OBJ"].isna().sum())
        _append_log(log_file, [
            f"{_timestamp()} file={path.name} id={pid} issue=DATE_GAP status=unrepaired "
            f"reason=unparseable_date_codes count={bad}"
        ])
        return pd.DataFrame([{
            "file": str(path), "id": pid, "issue": "DATE_GAP",
            "repaired_count": 0, "unrepaired_count": bad, "repaired_runs": 0,
            "status": "unrepaired_unparseable_dates",
        }])
    dup = dat["_DATE_OBJ"].duplicated(keep=False)
    if dup.any():
        bad = int(dup.sum())
        _append_log(log_file, [
            f"{_timestamp()} file={path.name} id={pid} issue=DATE_GAP status=unrepaired "
            f"reason=duplicate_dates count={bad}"
        ])
        return pd.DataFrame([{
            "file": str(path), "id": pid, "issue": "DATE_GAP",
            "repaired_count": 0, "unrepaired_count": bad, "repaired_runs": 0,
            "status": "unrepaired_duplicate_dates",
        }])

    wanted = _selected_variables(variables, lines[header_idx])
    code_digits = len(str(dat["DATE"].iloc[0]))

    original_order = dat["_DATE_OBJ"].tolist()
    dat = dat.sort_values("_DATE_OBJ").reset_index(drop=True)
    sorted_rows = original_order != dat["_DATE_OBJ"].tolist()
    present = set(dat["_DATE_OBJ"].tolist())
    start_date = min(present)
    end_date = max(present)
    expected = [start_date + timedelta(days=i) for i in range((end_date - start_date).days + 1)]
    missing = [d for d in expected if d not in present]

    runs = []
    if missing:
        run_start = run_prev = missing[0]
        for d in missing[1:]:
            if d == run_prev + timedelta(days=1):
                run_prev = d
            else:
                runs.append((run_start, run_prev, (run_prev - run_start).days + 1))
                run_start = run_prev = d
        runs.append((run_start, run_prev, (run_prev - run_start).days + 1))

    by_date = {d: i for i, d in enumerate(dat["_DATE_OBJ"].tolist())}
    new_rows = []
    log_lines: list[str] = []
    repaired_count = 0
    unrepaired_count = 0
    repaired_runs = 0

    for run_start, run_end, length in runs:
        if length <= max_gap_days:
            neighbor_dates = (
                [run_start - timedelta(days=i) for i in range(window_days, 0, -1)]
                + [run_end + timedelta(days=i) for i in range(1, window_days + 1)]
            )
            in_bounds = all(d in by_date for d in neighbor_dates)
            if in_bounds:
                neighbor_idx = [by_date[d] for d in neighbor_dates]
                usable = all(_usable(var, dat.loc[neighbor_idx, var]).all() for var in wanted)
                if {"TMAX", "TMIN"} <= set(wanted):
                    usable = usable and (dat.loc[neighbor_idx, "TMIN"] <= dat.loc[neighbor_idx, "TMAX"]).all()
            else:
                neighbor_idx = []
                usable = False
            if usable:
                fill_values = {var: float(dat.loc[neighbor_idx, var].mean()) for var in wanted}
                for d in [run_start + timedelta(days=i) for i in range(length)]:
                    row = {"DATE": _code_from_date(d, code_digits), "_DATE_OBJ": d}
                    for var in DEFAULT_WEATHER_REPAIR_VARS:
                        row[var] = fill_values.get(var, np.nan)
                    new_rows.append(row)
                repaired_count += length
                repaired_runs += 1
                fill_txt = ",".join(f"{k}={v:.4f}" for k, v in fill_values.items())
                log_lines.append(
                    f"{_timestamp()} file={path.name} id={pid} issue=DATE_GAP status=repaired "
                    f"dates={run_start}..{run_end} gap_days={length} fill_values={fill_txt} "
                    f"method=mean_{window_days}_days_before_after "
                    f"neighbor_dates={neighbor_dates[0]}..{neighbor_dates[window_days - 1]};"
                    f"{neighbor_dates[window_days]}..{neighbor_dates[-1]}"
                )
            else:
                unrepaired_count += length
                log_lines.append(
                    f"{_timestamp()} file={path.name} id={pid} issue=DATE_GAP status=unrepaired "
                    f"dates={run_start}..{run_end} gap_days={length} "
                    f"reason=insufficient_{window_days}_day_neighbors"
                )
        else:
            unrepaired_count += length
            log_lines.append(
                f"{_timestamp()} file={path.name} id={pid} issue=DATE_GAP status=unrepaired "
                f"dates={run_start}..{run_end} gap_days={length} reason=gap_exceeds_max_{max_gap_days}_days"
            )

    _append_log(log_file, log_lines)
    if not dry_run and (new_rows or sorted_rows):
        if new_rows:
            dat = pd.concat([dat, pd.DataFrame(new_rows)], ignore_index=True)
        dat = dat.sort_values("_DATE_OBJ").reset_index(drop=True)
        _write_wth(path, lines, int(header_idx), dat)

    status_out = "repaired" if repaired_count else ("sorted" if sorted_rows else ("unrepaired_date_gap" if unrepaired_count else "unchanged"))
    return pd.DataFrame([{
        "file": str(path), "id": pid, "issue": "DATE_GAP",
        "repaired_count": repaired_count, "unrepaired_count": unrepaired_count,
        "repaired_runs": repaired_runs, "status": status_out,
    }])


def repair_weather_date_gaps(
    weather_dir: str | Path,
    ids: Iterable[str] | None = None,
    max_gap_days: int = 3,
    window_days: int = 2,
    variables: Iterable[str] = DEFAULT_WEATHER_REPAIR_VARS,
    log_file: str | Path | None = None,
    dry_run: bool = False,
) -> pd.DataFrame:
    """Insert short missing DATE rows in DSSAT weather files."""

    weather_dir = Path(weather_dir)
    if not weather_dir.exists():
        raise FileNotFoundError(f"Weather directory not found: {weather_dir}")
    if log_file is None:
        log_file = weather_dir / "weather_repair.log"
    files = sorted(weather_dir.glob("*.WTH"))
    if ids:
        wanted = {f"{str(i)}.WTH" for i in ids}
        files = [f for f in files if f.name in wanted]
    if not files:
        _append_log(log_file, [
            f"{_timestamp()} weather_dir={weather_dir} issue=DATE_GAP status=skipped reason=no_weather_files"
        ])
        return pd.DataFrame(columns=[
            "file", "id", "issue", "repaired_count", "unrepaired_count", "repaired_runs", "status"
        ])

    _append_log(log_file, [
        "",
        f"{_timestamp()} weather_dir={weather_dir} issue=DATE_GAP status=started files={len(files)} "
        f"max_gap_days={int(max_gap_days)} window_days={int(window_days)} "
        f"variables={','.join(variables)} dry_run={dry_run}",
    ])
    parts = [
        repair_weather_file_date_gaps(
            f,
            max_gap_days=max_gap_days,
            window_days=window_days,
            variables=variables,
            log_file=log_file,
            dry_run=dry_run,
        )
        for f in files
    ]
    summary = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    repaired = int(summary["repaired_count"].sum()) if "repaired_count" in summary else 0
    unrepaired = int(summary["unrepaired_count"].sum()) if "unrepaired_count" in summary else 0
    _append_log(log_file, [
        f"{_timestamp()} weather_dir={weather_dir} issue=DATE_GAP status=finished "
        f"repaired_values={repaired} unrepaired_values={unrepaired} log_file={log_file}"
    ])
    return summary


def _add_issue(rows, path, pid, issue, severity, count, first_date="", last_date="", details=""):
    if int(count) <= 0:
        return
    rows.append({
        "file": str(path),
        "id": pid,
        "issue": issue,
        "severity": severity,
        "count": int(count),
        "first_date": str(first_date) if first_date else "",
        "last_date": str(last_date) if last_date else "",
        "details": details,
    })


def _flatline_runs(values: np.ndarray, dates: list, min_days: int):
    out = []
    start = 0
    while start < len(values):
        if not np.isfinite(values[start]):
            start += 1
            continue
        end = start
        while end + 1 < len(values) and np.isfinite(values[end + 1]) and values[end + 1] == values[start]:
            end += 1
        if end - start + 1 >= min_days:
            out.append((start, end, end - start + 1, values[start], dates[start], dates[end]))
        start = end + 1
    return out


def audit_weather_file_quality(
    wth_file: str | Path,
    flatline_days: int = 10,
    log_file: str | Path | None = None,
) -> pd.DataFrame:
    """Flag suspicious DSSAT weather rows without modifying the file."""

    path = Path(wth_file)
    lines, header_idx, pid, dat, status = _parse_wth(path, log_file, issue="WEATHER_QA")
    rows: list[dict] = []
    if status != "ok":
        _add_issue(rows, path, pid, status, "error", 1, details=status)
        return pd.DataFrame(rows)

    date_obj = dat["_DATE_OBJ"].tolist()
    bad_dates = [d is None or pd.isna(d) for d in date_obj]
    _add_issue(rows, path, pid, "unparseable_date_codes", "error", sum(bad_dates))
    if any(bad_dates):
        return pd.DataFrame(rows)

    dup = dat["_DATE_OBJ"].duplicated(keep=False)
    _add_issue(rows, path, pid, "duplicate_dates", "error", int(dup.sum()))
    out_of_order = any(date_obj[i] > date_obj[i + 1] for i in range(len(date_obj) - 1))
    _add_issue(rows, path, pid, "out_of_order_dates", "warning", int(out_of_order))

    unique_dates = sorted(set(date_obj))
    if unique_dates:
        expected = [unique_dates[0] + timedelta(days=i) for i in range((unique_dates[-1] - unique_dates[0]).days + 1)]
        missing_dates = [d for d in expected if d not in set(unique_dates)]
        _add_issue(
            rows, path, pid, "missing_date_rows", "error", len(missing_dates),
            first_date=missing_dates[0] if missing_dates else "",
            last_date=missing_dates[-1] if missing_dates else "",
        )

    for var in DEFAULT_WEATHER_REPAIR_VARS:
        missing = ~np.isfinite(dat[var].to_numpy(dtype=float))
        idx = np.flatnonzero(missing)
        _add_issue(
            rows, path, pid, f"{var}_missing_values", "warning", len(idx),
            first_date=_date_label(dat.loc[int(idx[0]), "DATE"]) if len(idx) else "",
            last_date=_date_label(dat.loc[int(idx[-1]), "DATE"]) if len(idx) else "",
        )

    tmax = dat["TMAX"].to_numpy(dtype=float)
    tmin = dat["TMIN"].to_numpy(dtype=float)
    rain = dat["RAIN"].to_numpy(dtype=float)
    srad = dat["SRAD"].to_numpy(dtype=float)
    rh = dat["RH2M"].to_numpy(dtype=float)
    wind = dat["WIND"].to_numpy(dtype=float)
    tdew = dat["TDEW"].to_numpy(dtype=float)

    checks = [
        ("tmin_gt_tmax", "error", np.isfinite(tmax) & np.isfinite(tmin) & (tmin > tmax), ""),
        ("tmax_out_of_range", "warning", np.isfinite(tmax) & ((tmax < -60) | (tmax > 60)), "bounds=-60..60C"),
        ("tmin_out_of_range", "warning", np.isfinite(tmin) & ((tmin < -70) | (tmin > 50)), "bounds=-70..50C"),
        ("diurnal_range_extreme", "warning", np.isfinite(tmax) & np.isfinite(tmin) & ((tmax - tmin) > 45), "TMAX-TMIN>45C"),
        ("rain_negative", "error", np.isfinite(rain) & (rain < 0), ""),
        ("rain_extreme", "warning", np.isfinite(rain) & (rain > 500), "RAIN>500mm"),
        ("srad_zero", "error", np.isfinite(srad) & (srad == 0), "daily total of 0 is a data gap outside polar night"),
        ("srad_out_of_range", "warning", np.isfinite(srad) & ((srad < 0) | (srad > 40)), "bounds=0..40MJ/m2/day"),
        ("rh2m_out_of_range", "warning", np.isfinite(rh) & ((rh < 0) | (rh > 100)), "bounds=0..100%"),
        ("wind_out_of_range", "warning", np.isfinite(wind) & ((wind < 0) | (wind > 6480)), "bounds=0..6480km/day (75m/s)"),
        ("tdew_gt_tmax", "warning", np.isfinite(tdew) & np.isfinite(tmax) & (tdew > tmax), ""),
    ]
    for issue, severity, mask, details in checks:
        idx = np.flatnonzero(mask)
        _add_issue(
            rows, path, pid, issue, severity, len(idx),
            first_date=_date_label(dat.loc[int(idx[0]), "DATE"]) if len(idx) else "",
            last_date=_date_label(dat.loc[int(idx[-1]), "DATE"]) if len(idx) else "",
            details=details,
        )

    flat_vars = ("SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND")
    for var in flat_vars:
        runs = _flatline_runs(dat[var].to_numpy(dtype=float), dat["_DATE_OBJ"].tolist(), int(flatline_days))
        if runs:
            total = sum(r[2] for r in runs)
            first = runs[0][4]
            last = runs[-1][5]
            values = ",".join(f"{r[3]:.2f}x{r[2]}d" for r in runs[:5])
            _add_issue(rows, path, pid, f"{var}_flatline", "info", total, first, last, f"min_days={flatline_days}; examples={values}")

    return pd.DataFrame(rows, columns=["file", "id", "issue", "severity", "count", "first_date", "last_date", "details"])


def audit_weather_quality(
    weather_dir: str | Path,
    ids: Iterable[str] | None = None,
    audit_csv: str | Path | None = None,
    flatline_days: int = 10,
    log_file: str | Path | None = None,
) -> pd.DataFrame:
    """Write a flag-only QA audit for DSSAT weather files."""

    weather_dir = Path(weather_dir)
    if not weather_dir.exists():
        raise FileNotFoundError(f"Weather directory not found: {weather_dir}")
    if log_file is None:
        log_file = weather_dir / "weather_repair.log"
    if audit_csv is None:
        audit_csv = weather_dir / "weather_quality_audit.csv"
    files = sorted(weather_dir.glob("*.WTH"))
    if ids:
        wanted = {f"{str(i)}.WTH" for i in ids}
        files = [f for f in files if f.name in wanted]
    parts = [audit_weather_file_quality(f, flatline_days=flatline_days, log_file=log_file) for f in files]
    summary = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(
        columns=["file", "id", "issue", "severity", "count", "first_date", "last_date", "details"]
    )
    Path(audit_csv).parent.mkdir(parents=True, exist_ok=True)
    summary.to_csv(audit_csv, index=False)
    _append_log(log_file, [
        f"{_timestamp()} weather_dir={weather_dir} issue=WEATHER_QA status=finished "
        f"files={len(files)} findings={len(summary)} audit_csv={audit_csv}"
    ])
    return summary
