# Internal helpers for local/cache-backed gridded weather sources.

from .weather_format import tav_amp_from_frame
from .weather_format import format_wth_station, format_wth_value, wind_run

import glob
import os
import re
import tempfile
import warnings
from datetime import date, timedelta

import numpy as np
import pandas as pd
from typing import Optional


def calc_tav(df) -> float:
    """Annual mean temperature (shared definition, see weather_format.tav_amp)."""
    return tav_amp_from_frame(df)[0]


def calc_amp(df) -> float:
    """Annual temperature amplitude (shared definition, see weather_format.tav_amp)."""
    return tav_amp_from_frame(df)[1]


def tdew_from_rh(tmean_c, rh_pct):
    t = np.asarray(tmean_c, dtype=float)
    rh = np.asarray(rh_pct, dtype=float)
    rh = np.where(np.isfinite(rh) & (rh >= 0) & (rh <= 100), np.clip(rh, 1, 100), np.nan)
    a, b = 17.625, 243.04
    with np.errstate(invalid="ignore", divide="ignore"):
        gamma = np.log(rh / 100.0) + (a * t) / (b + t)
        return (b * gamma) / (a - gamma)


def write_wth(df: pd.DataFrame, pid: str, lat: float, lon: float,
              output_dir: str, source_label: str, insi: str,
              refht: float = 2.0, wndht: float = 2.0, allow_missing_srad=False,
              allow_temperature_inversion: bool = False) -> str:
    df = validate_daily_forcing(
        df,
        allow_missing_srad=allow_missing_srad,
        allow_temperature_inversion=allow_temperature_inversion,
    )
    tav = calc_tav(df)
    amp = calc_amp(df)
    header = (
        f"$WEATHER DATA: {source_label} (Point ID: {pid})\n"
        f"{format_wth_station(insi, lat, lon, None, tav, amp, refht, wndht)}\n"
        f"@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND"
    )
    lines = []
    adjusted_dates = []
    for _, row in df.iterrows():
        tmax = format_wth_value(row["TMAX"])
        tmin = format_wth_value(row["TMIN"])
        if insi == "PRSM" and float(tmax) == float(tmin) == 0:
            if row["TMAX"] < row["TMIN"]:
                raise ValueError(f"Inverted near-zero PRISM temperatures on {row['DATE']}")
            tmax = format_wth_value(row["TMAX"], 2)
            tmin = format_wth_value(row["TMIN"], 2)
            if float(tmax) == float(tmin) == 0:
                tmax = format_wth_value(0.1)
                adjusted_dates.append(str(row["DATE"]))
        line = (
            f"{row['DATE']:>7s}"
            f"{format_wth_value(row['SRAD'], 1)}{tmax}{tmin}"
            f"{format_wth_value(row['RAIN'], 1)}{format_wth_value(row['TDEW'], 1)}{format_wth_value(row['RH2M'], 1)}"
            f"{format_wth_value(wind_run(row['WIND']), 1)}"
        )
        line = line.replace(" -99.0", "   -99")
        lines.append(line)
    if adjusted_dates:
        warnings.warn(f"PRISM {pid}: DSSAT zero-pair adjustment, TMAX=0.1 C on "
                      + ", ".join(adjusted_dates), stacklevel=2)
    os.makedirs(output_dir, exist_ok=True)
    out = os.path.join(output_dir, f"{pid}.WTH")
    handle, stage = tempfile.mkstemp(prefix=f".{pid}-", suffix=".WTH", dir=output_dir)
    try:
        with os.fdopen(handle, "w") as fh:
            fh.write(header + "\n" + "\n".join(lines) + "\n")
        os.replace(stage, out)
    finally:
        if os.path.exists(stage):
            os.unlink(stage)
    return out


def find_nc_files(nc_dir: str, tokens) -> list[str]:
    if not nc_dir or not os.path.isdir(nc_dir):
        return []
    tokens = [str(t).lower().strip("_.-") for t in tokens]
    matches = []
    for f in sorted(glob.glob(os.path.join(nc_dir, "**", "*.nc"), recursive=True)):
        stem = os.path.splitext(os.path.basename(f).lower())[0]
        if any(re.search(r"(?<![a-z0-9])" + r"[^a-z0-9]+".join(map(re.escape, re.split(r"[^a-z0-9]+", t))) + r"(?![a-z0-9])", stem) for t in tokens):
            matches.append(f)
    return matches


def find_nc_file(nc_dir: str, tokens) -> Optional[str]:
    """Compatibility wrapper returning the first exact-token match."""
    matches = find_nc_files(nc_dir, tokens)
    return matches[0] if matches else None


def _pick_var(ds, aliases):
    aliases = [a.lower() for a in aliases]
    lower = {v.lower(): v for v in ds.data_vars}
    for a in aliases:
        if a in lower:
            return lower[a]
    matches = [v for v in ds.data_vars if any(re.search(r"(?<![a-z0-9])" + re.escape(a.strip("_.-")) + r"(?![a-z0-9])", v.lower()) for a in aliases)]
    if len(matches) > 1:
        raise ValueError(f"Ambiguous weather variable aliases {aliases}: {matches}")
    return matches[0] if matches else None


def _coord_names(ds):
    lat = next((c for c in ("lat", "latitude") if c in ds.coords), None)
    lon = next((c for c in ("lon", "longitude") if c in ds.coords), None)
    return lat, lon


def convert_units(values, units: str, kind: str, wind_height_m=None):
    """Convert declared daily-forcing units; reject ambiguous units/height."""
    u = re.sub(r"[\s_^*]", "", (units or "").lower()).replace("per", "/")
    arr = np.asarray(values, dtype=float)
    # Normalize provider sentinels before arithmetic can disguise them as data.
    arr = np.where(np.isfinite(arr) & ~np.isin(arr, [-99, -999, -9999]), arr, np.nan)
    def unsupported():
        raise ValueError(f"Unsupported or missing {kind} units: {units!r}")
    if kind == "temp":
        if u in {"k", "kelvin", "degk", "degreek", "degreeskelvin"}:
            return arr - 273.15
        if u in {"c", "degc", "celsius", "degreecelsius", "degreescelsius", "°c"}:
            return arr
        unsupported()
    if kind == "rain":
        if u in {"mm", "mm/day", "mmday-1", "mmd-1", "kgm-2", "kg/m2"}: return arr
        if u in {"kgm-2s-1", "kg/m2/s", "mms-1", "mm/s"}: return arr * 86400
        if u in {"m", "m/day", "mday-1"}: return arr * 1000
        unsupported()
    if kind == "srad":
        if u in {"wm-2", "w/m2"}: return arr * 0.0864
        for prefix, scale in (("mj", 1.0), ("kj", 0.001), ("j", 1e-6)):
            if u in {prefix + tail for tail in ("m-2", "/m2", "m-2day-1", "m-2d-1", "/m2/day", "m-2/day")}:
                return arr * scale
        unsupported()
    if kind == "wind":
        if u in {"km/h", "kmh-1"}: arr = arr / 3.6
        elif u not in {"m/s", "ms-1"}: unsupported()
        if wind_height_m is None or not np.isfinite(float(wind_height_m)) or float(wind_height_m) < 0.1:
            raise ValueError("Wind requires an explicit height_m in metres")
        h = float(wind_height_m)
        return arr if h == 2 else arr * np.log(67.8 * 2 - 5.42) / np.log(67.8 * h - 5.42)
    if kind == "vp":
        if u == "pa": arr = arr / 100
        elif u == "kpa": arr = arr * 10
        elif u not in {"hpa", "mbar"}: unsupported()
        e = np.where(arr > 0, arr, np.nan)
        ln = np.log(e / 6.1094)
        return (243.04 * ln) / (17.625 - ln)
    if kind in {"rh", "rh2m"}:
        if u in {"1", "fraction"}: return arr * 100
        if u in {"%", "percent", "percentage"}: return arr
        unsupported()
    return arr


def extract_netcdf_series(path, aliases, ids, lats, lons,
                          start_year: int, end_year: int, kind: str, wind_height_m=None) -> dict:
    """Daily values per point as ``{point_id: {YYYYDOY: value}}``.

    A point outside the grid gets no values; it is an error only when no point is inside.
    """
    import xarray as xr

    out = {pid: {} for pid in ids}
    paths = [path] if isinstance(path, (str, os.PathLike)) else list(path)
    datasets = [xr.open_dataset(p) for p in paths]
    try:
        declared = []
        for dataset in datasets:
            variable = _pick_var(dataset, aliases)
            if variable is None:
                raise KeyError(f"No matching variable for aliases {aliases} in a weather chunk")
            declared.append(str(dataset[variable].attrs.get("units", "")))
        if len(set(declared)) != 1:
            raise ValueError("Weather chunks have inconsistent units")
        ds = xr.concat(datasets, dim="time").sortby("time") if len(datasets) > 1 else datasets[0]
        var = _pick_var(ds, aliases)
        if var is None:
            raise KeyError(
                f"No matching variable for aliases {aliases} found in dataset. "
                f"Available variables: {list(ds.data_vars)}"
            )
        latname, lonname = _coord_names(ds)
        if latname is None or lonname is None or "time" not in ds.coords:
            raise ValueError(
                f"Dataset missing required coordinates (lat, lon, time). Found: {list(ds.coords)}"
            )
        da = ds[var]
        for coordinate, accepted in ((latname, {"degrees_north", "degree_north", "degrees_n", "degree_n"}),
                                     (lonname, {"degrees_east", "degree_east", "degrees_e", "degree_e"})):
            axis = ds[coordinate]
            axis_units = str(axis.attrs.get("units", "")).lower()
            if axis.ndim != 1 or (axis_units and axis_units not in accepted):
                raise ValueError("Weather coordinates must be one-dimensional geographic degrees")
        if da.attrs.get("grid_mapping"):
            mapping = ds.get(da.attrs["grid_mapping"])
            if mapping is not None and mapping.attrs.get("grid_mapping_name", "latitude_longitude") != "latitude_longitude":
                raise ValueError("Projected weather grids must be reprojected to geographic latitude/longitude")
        units = str(da.attrs.get("units", ""))
        times = pd.to_datetime(ds["time"].values)
        keep = (times.year >= start_year) & (times.year <= end_year)
        if not keep.any():
            return out
        da = da.isel(time=np.where(keep)[0])
        times = times[keep]
        # These adapters consume daily forcing. Without interval bounds and
        # accumulation metadata, subdaily integration is ambiguous.
        if times.has_duplicates:
            raise ValueError("Duplicate weather timestamps; remove overlapping records before extraction")
        if times.normalize().has_duplicates:
            raise ValueError("Subdaily weather data is unsupported; provide one daily record per date")
        qlons = np.asarray(lons, dtype=float).copy()
        grid_lons = np.asarray(ds[lonname].values, dtype=float)
        grid_lats = np.asarray(ds[latname].values, dtype=float)
        if np.nanmin(grid_lons) >= 0:
            qlons = np.where(qlons < 0, qlons + 360, qlons)
        elif np.nanmax(grid_lons) <= 180:
            qlons = np.where(qlons > 180, qlons - 360, qlons)

        min_lat, max_lat = float(np.nanmin(grid_lats)), float(np.nanmax(grid_lats))
        min_lon, max_lon = float(np.nanmin(grid_lons)), float(np.nanmax(grid_lons))
        qlats = np.asarray(lats, dtype=float)
        inside = ((qlats >= min_lat) & (qlats <= max_lat)
                  & (qlons >= min_lon) & (qlons <= max_lon))
        if not inside.all():
            first = int(np.argmin(inside))
            message = (f"Point {ids[first]} ({qlats[first]:.4f}, {qlons[first]:.4f}) is outside grid "
                       f"domain: lat [{min_lat:.4f}, {max_lat:.4f}], lon [{min_lon:.4f}, {max_lon:.4f}]")
            if not inside.any():
                raise ValueError(message)
            print(f"  {int((~inside).sum())} of {len(ids)} points get no values. {message}")

        pts_lat = xr.DataArray(qlats[inside], dims="points")
        pts_lon = xr.DataArray(qlons[inside], dims="points")
        sel = da.sel({latname: pts_lat, lonname: pts_lon}, method="nearest")
        # Dimension lengths cannot identify axes when point and day counts match.
        # Reject unresolved ensemble/height axes instead of silently mixing them.
        if set(sel.dims) != {"time", "points"}:
            raise ValueError(f"Unexpected weather dimensions: {sel.dims}; select a single daily field")
        vals = np.asarray(sel.transpose("time", "points").values)
        height = wind_height_m if wind_height_m is not None else da.attrs.get("height_m", da.attrs.get("height"))
        vals = convert_units(vals, units, kind, wind_height_m=height)
        date_codes = [f"{t.year}{t.day_of_year:03d}" for t in times]
        for j, pid in enumerate(np.asarray(ids, dtype=object)[inside]):
            col = vals[:, j]
            good = np.isfinite(col)
            out[pid].update({dc: float(v) for dc, v, g in zip(date_codes, col, good) if g})
    finally:
        for dataset in datasets:
            dataset.close()
    return out


def process_local_netcdf_weather(shapefile, start_year, end_year, output_dir,
                                 id_col, lat_col, lon_col, log_file,
                                 nc_dir, var_specs, source_label, insi,
                                 refht=2.0, wndht=2.0, srad_method=None) -> int:
    if not nc_dir or not os.path.isdir(nc_dir):
        raise FileNotFoundError(f"{source_label} needs a local NetCDF directory: {nc_dir}")
    os.makedirs(output_dir, exist_ok=True)
    end_year = min(int(end_year), date.today().year)

    pts = shapefile.copy()
    if hasattr(pts, "geometry"):
        pts = pts.to_crs("EPSG:4326")
        pts[lat_col] = pts.geometry.y
        pts[lon_col] = pts.geometry.x
    ids = [str(r[id_col]) for _, r in pts.iterrows()]
    lats = np.array([float(r[lat_col]) for _, r in pts.iterrows()])
    lons = np.array([float(r[lon_col]) for _, r in pts.iterrows()])

    per_var = {}
    for dssat_var, spec in var_specs.items():
        paths = find_nc_files(nc_dir, spec["tokens"])
        if not paths:
            if spec.get("required", False):
                raise FileNotFoundError(f"{source_label} required variable {dssat_var} not found in {nc_dir}")
            print(f"  {source_label}: no NetCDF for {dssat_var}; writing -99 where needed.")
            continue
        per_var[dssat_var] = extract_netcdf_series(
            paths, spec.get("aliases", spec["tokens"]), ids, lats, lons,
            start_year, end_year, spec["kind"], wind_height_m=spec.get("height_m"))

    if "SRAD" not in per_var and srad_method == "bristow_campbell":
        from .weather_solar import estimate_srad_bristow_campbell
        per_var["SRAD"] = {}
        for pid, lat in zip(ids, lats):
            codes = sorted(per_var["TMAX"][pid])
            vals = estimate_srad_bristow_campbell(codes, [per_var["TMAX"][pid][d] for d in codes], [per_var["TMIN"][pid].get(d, np.nan) for d in codes], lat)
            per_var["SRAD"][pid] = dict(zip(codes, vals))
        source_label += " (SRAD estimated: Bristow-Campbell 1984)"
    for required in ("TMAX", "TMIN", "RAIN", "SRAD"):
        if required not in per_var:
            raise FileNotFoundError(
                f"{source_label} requires {required}; refusing to write a WTH with missing forcing"
            )

    from .spatial_fallback import record_provider_outcome
    expected_end = last_local_day(per_var, end_year)
    written = 0
    for pid, lat, lon in zip(ids, lats, lons):
        try:
            if not any(per_var[v].get(pid) for v in ("TMAX", "TMIN", "RAIN")):
                record_provider_outcome(output_dir, pid, "no_data",
                                        f"{source_label} has no values at this point")
            cols = {}
            for dssat_var in set(var_specs) | {"SRAD"}:
                cols[dssat_var] = pd.Series(per_var.get(dssat_var, {}).get(pid, {}), dtype="float64")
            expected = {f"{d.year}{d.day_of_year:03d}" for d in
                        pd.date_range(pd.Timestamp(start_year, 1, 1), expected_end, freq="D")}
            for required in ("TMAX", "TMIN", "RAIN", "SRAD"):
                actual = set(cols[required].dropna().index.astype(str))
                missing = expected - actual
                if missing:
                    raise ValueError(
                        f"{required} is incomplete for requested period ({len(missing)} missing day(s))"
                    )
            frame = pd.DataFrame(cols)
            frame.index.name = "DATE"
            frame = frame.reset_index()
            dts = pd.to_datetime(frame["DATE"], format="%Y%j")
            frame["YEAR"] = dts.dt.year
            frame["MM"] = dts.dt.month
            if "TDEW" not in frame or frame["TDEW"].isna().any():
                if "TMEAN" in frame and "RH2M" in frame:
                    derived = pd.Series(tdew_from_rh(frame["TMEAN"].values, frame["RH2M"].values), index=frame.index)
                    frame["TDEW"] = frame["TDEW"].fillna(derived) if "TDEW" in frame else derived
                else:
                    frame["TDEW"] = frame["TDEW"].fillna(-99.0) if "TDEW" in frame else -99.0
            for need in ("SRAD", "RAIN", "RH2M", "WIND"):
                if need not in frame:
                    frame[need] = -99.0
            frame = frame[frame["TMAX"].notna() & frame["TMIN"].notna()].fillna(-99)
            write_wth(frame, pid, lat, lon, output_dir, source_label, insi, refht, wndht,
                      allow_temperature_inversion=True)
            written += 1
        except Exception as exc:  # noqa: BLE001
            msg = f"\n--- ERROR ---\n{source_label} point {pid} ({lat:.3f},{lon:.3f}): {exc}\n"
            print(msg)
            with open(log_file, "a", encoding="utf-8") as lf:
                lf.write(msg)
    return written


def last_local_day(per_var, end_year, variables=("TMAX", "TMIN", "RAIN", "SRAD")) -> pd.Timestamp:
    """Last day required from local files: 31 December, or earlier if not published yet.

    Trailing days may be missing from every point only within ``LATENCY_WINDOW_DAYS`` of
    today; anything older is a gap in the local files and rejects the point.
    """
    end = min(pd.Timestamp(end_year, 12, 31), pd.Timestamp(date.today()))
    newest = [max((max(series) for series in per_var.get(v, {}).values() if series), default=None)
              for v in variables]
    if None in newest:
        return end
    last = pd.to_datetime(min(newest), format="%Y%j")
    recent = pd.Timestamp(date.today()) - pd.Timedelta(days=LATENCY_WINDOW_DAYS)
    if recent <= last < end:
        print(f"NOTICE: the local files end on {last.date()}; later days are not published yet.")
        return last
    return end


def validate_daily_forcing(df, start=None, end=None, allow_missing_srad=False,
                           allow_temperature_inversion: bool = False):
    """Return a numeric copy with ordered, gap-free, physical core forcing."""
    if df.empty:
        raise ValueError("Empty weather history")
    df = df.copy()
    for column in ("TMAX", "TMIN", "RAIN", "SRAD", "TDEW", "RH2M", "WIND", "YEAR", "MM"):
        if column in df:
            df[column] = pd.to_numeric(df[column], errors="coerce")
            df[column] = df[column].replace([-999, -9999], np.nan)
    df["DATE"] = df["DATE"].astype(str)
    codes = df["DATE"].astype(str)
    times = pd.to_datetime(codes, format="%Y%j", errors="raise")
    if list(times.dt.strftime("%Y%j")) != list(codes):
        raise ValueError("Invalid weather date code")
    expected = pd.date_range(start or times.iloc[0], end or times.iloc[-1], freq="D")
    if list(times) != list(expected):
        raise ValueError("Weather calendar is incomplete, duplicated or unordered")
    core = ["TMAX", "TMIN", "RAIN"] + ([] if allow_missing_srad else ["SRAD"])
    values = df[core].apply(pd.to_numeric, errors="coerce")
    if not np.isfinite(values.to_numpy()).all() or (values == -99).any().any():
        raise ValueError("Missing core weather forcing")
    if (((not allow_temperature_inversion) and (df["TMAX"] < df["TMIN"]).any()) or
            (df["TMIN"] < -90).any() or (df["TMAX"] > 70).any() or (df["RAIN"] < 0).any() or
            (not allow_missing_srad and (df["SRAD"] < 0).any())):
        raise ValueError("Invalid core weather forcing")
    return df


def published_period(start_year, end_year, latency_days):
    """First and last day to request, capped at the newest day a provider can have."""
    start, requested = date(int(start_year), 1, 1), date(int(end_year), 12, 31)
    end = min(requested, date.today() - timedelta(days=latency_days))
    if end < start:
        raise ValueError(f"No daily weather is published yet for {start_year}")
    if end < requested:
        print(f"NOTICE: requesting data up to {end}; later days are not published yet.")
    return start, end


# Satellite products reach NASA POWER with a delay (solar radiation the longest).
LATENCY_WINDOW_DAYS = 60


def trim_latency_days(df, end):
    """Drop the trailing days a provider has not published yet.

    Returns ``(frame, last_date)``. Only days missing a core forcing at the very end
    of the record *and* within ``LATENCY_WINDOW_DAYS`` of today are dropped (or may be
    absent); gaps anywhere else stay in place so that ``validate_daily_forcing`` rejects them.
    """
    end = pd.Timestamp(end)
    recent = pd.Timestamp(date.today()) - pd.Timedelta(days=LATENCY_WINDOW_DAYS)
    if end <= recent or df.empty:
        return df, end
    core = df[["TMAX", "TMIN", "RAIN", "SRAD"]].apply(pd.to_numeric, errors="coerce")
    complete = (np.isfinite(core) & ~core.isin([-99, -999, -9999])).all(axis=1).to_numpy()
    times = pd.to_datetime(df["DATE"].astype(str), format="%Y%j")
    keep = np.ones(len(df), dtype=bool)
    for i in range(len(df) - 1, -1, -1):
        if complete[i] or times.iloc[i] <= recent:
            break
        keep[i] = False
    if not keep.any() or not recent <= times[keep].iloc[-1] < end:
        return df, end
    last = times[keep].iloc[-1]
    print(f"NOTICE: provider data end at {last.date()}; "
          f"{(end - last).days} later day(s) are not published yet.")
    return df.loc[keep].reset_index(drop=True), last


def weather_file_current(path, start, end) -> bool:
    """Whether an existing ``.WTH`` is kept instead of downloading again.

    Only a readable file that starts on time but ends too early is refreshed, for
    example one written while the provider had not published the last days yet
    (reused for the rest of that day). Anything else, including a file in a layout
    we do not recognise, may be the user's own and is never overwritten.
    """
    from .weather_validation import is_wth_valid
    if not os.path.exists(path):
        return False
    start, end = pd.Timestamp(start).date(), pd.Timestamp(end).date()
    if (is_wth_valid(path, start_date=start, end_date=end, allow_temperature_inversion=True)
            or not is_wth_valid(path, start_date=start, allow_temperature_inversion=True)):
        return True
    today = date.today()
    return ((today - end).days < LATENCY_WINDOW_DAYS
            and date.fromtimestamp(os.path.getmtime(path)) == today)


def atomic_write_weather(path, content):
    directory = os.path.dirname(path) or "."
    handle, stage = tempfile.mkstemp(prefix=".weather-", dir=directory)
    try:
        with os.fdopen(handle, "w") as fh:
            fh.write(content)
        os.replace(stage, path)
    finally:
        if os.path.exists(stage): os.unlink(stage)
