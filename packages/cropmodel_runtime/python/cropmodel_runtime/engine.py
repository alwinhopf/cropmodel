from __future__ import annotations

import os
import re
import math
import subprocess
import sys
import platform
import warnings
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Optional
import numpy as np
import pandas as pd
import geopandas as gpd
from shapely.geometry import Point

LAT_COLUMN = "LAT"
LONG_COLUMN = "LONG"
POINT_ID_COLUMN = "ID"
MASTER_ROW_COLUMN = "MROW"
MASTER_COL_COLUMN = "MCOL"
MASTER_SPACING_COLUMN = "MSPACE_M"
ORIGINAL_ID_COLUMN = "ORIG_ID"


def _point_id_strings(values: pd.Series) -> pd.Series:
    """User point IDs as text; integral numbers lose a float suffix (105.0 -> 105)."""
    def convert(value):
        if value is None or (isinstance(value, float) and not math.isfinite(value)):
            return None
        if isinstance(value, (int, np.integer)) and not isinstance(value, bool):
            return str(int(value))
        if isinstance(value, (float, np.floating)):
            return str(int(value)) if float(value).is_integer() else repr(float(value))
        text = str(value).strip()
        return None if text.lower() in ("", "nan", "none", "<na>") else text
    return pd.Series([convert(v) for v in values], index=values.index, dtype=object)


def append_utf8(path: str | os.PathLike, text) -> Path:
    """Append one or more UTF-8 lines, matching the R helper."""
    lines = [text] if isinstance(text, str) else list(text)
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        for line in lines:
            handle.write(str(line).rstrip("\r\n") + "\n")
    return Path(path)


def safe_write_lines(text, path: str | os.PathLike,
                     max_attempts: int = 5, delay_sec: float = 1) -> Path:
    """Write UTF-8 lines with bounded retries, matching the R helper."""
    import time
    if os.path.islink(path):
        os.unlink(path)
    lines = [text] if isinstance(text, str) else list(text)
    for attempt in range(1, int(max_attempts) + 1):
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                for line in lines:
                    handle.write(str(line).rstrip("\r\n") + "\n")
            return Path(path)
        except OSError as exc:
            if attempt >= int(max_attempts):
                raise OSError(
                    f"Failed to write to {path} after {max_attempts} attempts: {exc}"
                ) from exc
            time.sleep(float(delay_sec))
    raise AssertionError("unreachable")


def write_sequence_phase_file(source_file: str | os.PathLike,
                              target_file: str | os.PathLike,
                              treatment: int, phase: int) -> Path:
    """Write an SQX containing only one selected treatment/phase row."""
    lines = Path(source_file).read_text(encoding="utf-8").splitlines()
    output: list[str] = []
    in_treatments = False
    matched = False
    row_pattern = re.compile(r"^\s*(\d+)\s+(\d+)\s+\d+\s+\d+\s+(.*)$")
    for line in lines:
        if line.startswith("*TREATMENTS"):
            in_treatments = True
            output.append(line)
            continue
        if in_treatments and line.startswith("*"):
            in_treatments = False
            if not output or output[-1]:
                output.append("")
            output.append(line)
            continue
        if in_treatments and (match := row_pattern.match(line)):
            if int(match.group(1)) == int(treatment) and int(match.group(2)) == int(phase):
                output.append(" 1 1 1 0 " + match.group(3))
                matched = True
            continue
        output.append(line)
    if not matched:
        raise ValueError(
            f"No sequence treatment row found for treatment={treatment}, phase={phase}"
        )
    return safe_write_lines(output, target_file)


def _resolve_point_filex(ID: str, template_file_name: str,
                         template_file_path: str,
                         point_dir: str | os.PathLike) -> str:
    """Return a canonical point-specific FileX path inside *point_dir*.

    Folder builders may prepare either ``<ID>.<ext>`` (R) or a patched copy
    using the template basename (Python). Prefer the former; otherwise copy the
    prepared in-folder file, falling back to the raw template only when needed.
    """
    extension = os.path.splitext(template_file_name)[1]
    if not extension:
        raise ValueError("template_file_name must include a DSSAT FileX extension")

    point_path = os.path.join(os.fspath(point_dir), f"{ID}{extension}")
    if os.path.isfile(point_path):
        return point_path

    prepared_template = os.path.join(
        os.fspath(point_dir), os.path.basename(template_file_name)
    )
    if os.path.isfile(prepared_template):
        source_path = prepared_template
    elif os.path.isfile(template_file_path):
        source_path = template_file_path
    else:
        raise FileNotFoundError(f"Template file not found: {template_file_path}")

    import shutil
    shutil.copy2(source_path, point_path)
    return point_path

def _is_leap(year: int) -> bool:
    return (year % 4 == 0 and year % 100 != 0) or (year % 400 == 0)

def create_grid_points(boundary_shape: gpd.GeoDataFrame,
                       spacing_m: int,
                       output_path: str, grid_boundary_selection: str = 'centre_inside',
                       grid_crs: str = 'EPSG:6933') -> gpd.GeoDataFrame:
    if grid_boundary_selection == 'cell_intersection':
        return create_master_grid_points(boundary_shape, spacing_m, output_path,
            grid_crs=grid_crs, grid_boundary_selection=grid_boundary_selection)
    if grid_boundary_selection != 'centre_inside':
        raise ValueError('grid_boundary_selection must be centre_inside or cell_intersection')
    if spacing_m <= 0:
        raise ValueError("spacing_m must be a positive distance in metres")
    if boundary_shape.empty or boundary_shape.crs is None:
        raise ValueError("boundary_shape must be non-empty and have a defined CRS")
    geographic = boundary_shape.to_crs("EPSG:4326")
    min_lon, min_lat, max_lon, max_lat = geographic.total_bounds
    # A local UTM CRS gives metre-accurate spacing for regional domains.  UTM
    # is unsuitable for multi-zone/continental domains, where the global
    # equal-area EASE-Grid projection is the reproducible fallback.
    if (max_lon - min_lon) <= 12 and (max_lat - min_lat) <= 20:
        metric_crs = geographic.estimate_utm_crs()
    else:
        metric_crs = "EPSG:6933"
    if metric_crs is None:
        metric_crs = "EPSG:6933"

    projected = boundary_shape.to_crs(metric_crs)
    minx, miny, maxx, maxy = projected.total_bounds

    xs = np.arange(math.floor(minx), math.ceil(maxx) + spacing_m, spacing_m)
    ys = np.arange(math.floor(miny), math.ceil(maxy) + spacing_m, spacing_m)
    grid_pts = gpd.GeoDataFrame(
        geometry=[Point(x, y) for y in ys for x in xs],
        crs=metric_crs,
    )

    inside = gpd.sjoin(grid_pts, projected[["geometry"]], how="inner",
                       predicate="intersects").drop_duplicates("geometry")

    if inside.empty:
        raise RuntimeError("STEP 0 FAILED: No grid points created inside boundary.")

    inside = inside.to_crs("EPSG:4326").reset_index(drop=True)
    inside[LAT_COLUMN]      = inside.geometry.y.round(6)
    inside[LONG_COLUMN]     = inside.geometry.x.round(6)
    inside[POINT_ID_COLUMN] = [f"{i+1:08d}" for i in range(len(inside))]

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    inside.to_file(output_path)
    return inside


def create_master_grid_points(boundary_shape: gpd.GeoDataFrame,
                              spacing_m: int,
                              output_path: str,
                              grid_crs: str = "EPSG:6933",
                              origin_x: float = 0.0,
                              origin_y: float = 0.0,
                              chunk_rows: int = 256,
                              grid_boundary_selection: str = 'centre_inside',
                              coverage_spacing_m: float | None = None) -> gpd.GeoDataFrame:
    """Create a persistent, origin-anchored master point lattice.

    Unlike :func:`create_grid_points`, the lattice origin and CRS do not depend
    on the current boundary extent.  ``MROW`` and ``MCOL`` therefore provide a
    reproducible basis for selecting exact nested subsets in later runs.
    """
    spacing_m = float(spacing_m)
    if grid_boundary_selection not in ('centre_inside', 'cell_intersection'):
        raise ValueError('grid_boundary_selection must be centre_inside or cell_intersection')
    coverage = spacing_m if coverage_spacing_m is None else float(coverage_spacing_m)
    if not math.isfinite(coverage) or coverage < spacing_m:
        raise ValueError('coverage_spacing_m must be finite and at least the master spacing')
    if not math.isfinite(spacing_m) or spacing_m <= 0:
        raise ValueError("spacing_m must be a positive distance in metres")
    if boundary_shape.empty or boundary_shape.crs is None:
        raise ValueError("boundary_shape must be non-empty and have a defined CRS")
    if not math.isfinite(float(origin_x)) or not math.isfinite(float(origin_y)):
        raise ValueError("master-grid origin coordinates must be finite")
    if int(chunk_rows) < 1:
        raise ValueError("chunk_rows must be a positive integer")

    try:
        projected = boundary_shape.to_crs(grid_crs)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Could not project boundary to master_grid_crs={grid_crs!r}: {exc}") from exc
    minx, miny, maxx, maxy = projected.total_bounds
    if grid_boundary_selection == 'cell_intersection':
        from pyproj import CRS
        crs = CRS.from_user_input(grid_crs)
        if not crs.is_projected or any(abs(a.unit_conversion_factor-1) > 1e-9 for a in crs.axis_info):
            raise ValueError('cell_intersection requires a projected CRS in metres')
        minx -= coverage/2; miny -= coverage/2
        maxx += coverage/2; maxy += coverage/2
    col_min = math.ceil((minx - origin_x) / spacing_m)
    col_max = math.floor((maxx - origin_x) / spacing_m)
    row_min = math.ceil((miny - origin_y) / spacing_m)
    row_max = math.floor((maxy - origin_y) / spacing_m)
    if col_min > col_max or row_min > row_max:
        raise RuntimeError("STEP 0 FAILED: Boundary contains no master-grid lattice nodes.")

    cols = np.arange(col_min, col_max + 1, dtype=np.int64)
    rows = np.arange(row_min, row_max + 1, dtype=np.int64)
    boundary_union = (
        projected.geometry.union_all()
        if hasattr(projected.geometry, "union_all")
        else projected.geometry.unary_union
    )
    chunks = []
    for start in range(0, len(rows), int(chunk_rows)):
        row_block = rows[start:start + int(chunk_rows)]
        col_values = np.tile(cols, len(row_block))
        row_values = np.repeat(row_block, len(cols))
        xs = float(origin_x) + col_values * spacing_m
        ys = float(origin_y) + row_values * spacing_m
        candidates = gpd.GeoDataFrame(
            {
                MASTER_ROW_COLUMN: row_values,
                MASTER_COL_COLUMN: col_values,
                MASTER_SPACING_COLUMN: np.full(len(row_values), int(round(spacing_m))),
            },
            geometry=gpd.points_from_xy(xs, ys),
            crs=grid_crs,
        )
        if grid_boundary_selection == 'cell_intersection':
            from shapely import box as vector_box
            from shapely import intersection, area
            keep = candidates.geometry.intersects(boundary_union).to_numpy(copy=True)
            outside = ~keep
            footprints = vector_box(xs[outside]-coverage/2, ys[outside]-coverage/2,
                                    xs[outside]+coverage/2, ys[outside]+coverage/2)
            keep[outside] = area(intersection(footprints,boundary_union)) > 0
        else:
            keep = candidates.geometry.intersects(boundary_union)
        if keep.any():
            chunks.append(candidates.loc[keep].copy())
    inside = (
        gpd.GeoDataFrame(pd.concat(chunks, ignore_index=True), crs=grid_crs)
        if chunks else gpd.GeoDataFrame(columns=candidates.columns, crs=grid_crs)
    )
    if inside.empty:
        raise RuntimeError("STEP 0 FAILED: No master-grid points created inside boundary.")

    inside = inside.sort_values([MASTER_ROW_COLUMN, MASTER_COL_COLUMN]).reset_index(drop=True)
    inside[POINT_ID_COLUMN] = [f"{i + 1:08d}" for i in range(len(inside))]
    if grid_boundary_selection == 'cell_intersection':
        from pyproj import CRS
        inside['BND_MODE'] = grid_boundary_selection
        inside['COVER_M'] = coverage
        inside['GRID_CRS'] = CRS.from_user_input(grid_crs).to_string()
    inside = inside.to_crs("EPSG:4326")
    inside[LAT_COLUMN] = inside.geometry.y.round(6)
    inside[LONG_COLUMN] = inside.geometry.x.round(6)

    output_dir = os.path.dirname(str(output_path))
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
    inside.to_file(output_path)
    return inside


def derive_nested_grid_points(master_grid: gpd.GeoDataFrame,
                              target_spacing_m: int,
                              output_path: str,
                              master_spacing_m: int | None = None,
                              phase_row: int = 0,
                              phase_col: int = 0,
                              grid_boundary_selection: str = 'centre_inside',
                              boundary_shape: gpd.GeoDataFrame | None = None) -> gpd.GeoDataFrame:
    """Select an exact nested point subset from a master lattice.

    Target spacing must be an integer multiple of the master spacing.  Stable
    master IDs and coordinates are retained across every derived resolution.
    """
    if grid_boundary_selection not in ('centre_inside', 'cell_intersection'):
        raise ValueError('grid_boundary_selection must be centre_inside or cell_intersection')
    required = {MASTER_ROW_COLUMN, MASTER_COL_COLUMN, POINT_ID_COLUMN}
    missing = sorted(required - set(master_grid.columns))
    if missing:
        raise ValueError("Master grid is missing required columns: " + ", ".join(missing))
    if master_grid.empty or master_grid.crs is None:
        raise ValueError("master_grid must be non-empty and have a defined CRS")

    if master_spacing_m is None:
        if MASTER_SPACING_COLUMN not in master_grid.columns:
            raise ValueError("master_spacing_m is required when MSPACE_M is absent")
        spacings = pd.to_numeric(master_grid[MASTER_SPACING_COLUMN], errors="coerce").dropna().unique()
        if len(spacings) != 1:
            raise ValueError("Master grid must contain exactly one MSPACE_M value")
        master_spacing_m = float(spacings[0])
    master_spacing_m = float(master_spacing_m)
    target_spacing_m = float(target_spacing_m)
    if master_spacing_m <= 0 or target_spacing_m <= 0:
        raise ValueError("master and target spacing must be positive")
    ratio = target_spacing_m / master_spacing_m
    factor = int(round(ratio))
    if factor < 1 or not math.isclose(ratio, factor, rel_tol=0, abs_tol=1e-9):
        raise ValueError(
            f"target spacing ({target_spacing_m:g} m) must be an integer multiple "
            f"of master spacing ({master_spacing_m:g} m)"
        )

    rows = pd.to_numeric(master_grid[MASTER_ROW_COLUMN], errors="raise").astype(np.int64)
    cols = pd.to_numeric(master_grid[MASTER_COL_COLUMN], errors="raise").astype(np.int64)
    keep = ((rows - int(phase_row)) % factor == 0) & ((cols - int(phase_col)) % factor == 0)
    derived = master_grid.loc[keep].copy()
    if grid_boundary_selection == 'cell_intersection':
        if boundary_shape is None or boundary_shape.empty or boundary_shape.crs is None:
            raise ValueError('cell_intersection derivation requires boundary_shape')
        if not {'BND_MODE','COVER_M','GRID_CRS'}.issubset(master_grid.columns):
            raise ValueError('Regenerate master grid with cell_intersection and sufficient coverage_spacing_m')
        if (not master_grid.BND_MODE.eq('cell_intersection').all()
                or not (pd.to_numeric(master_grid.COVER_M) >= target_spacing_m).all()
                or master_grid.GRID_CRS.nunique()!=1):
            raise ValueError('Master grid boundary mode/coverage is incompatible; regenerate it')
        metric = derived.to_crs(master_grid.GRID_CRS.iloc[0])
        domain = boundary_shape.to_crs(metric.crs).geometry.union_all()
        from shapely import box as vector_box, intersection, area
        x,y=metric.geometry.x.to_numpy(),metric.geometry.y.to_numpy()
        half=target_spacing_m/2
        # Round-trip projection noise must not create edge-touch-only cells.
        x=np.round(x,6);y=np.round(y,6)
        positive=metric.geometry.intersects(domain).to_numpy(copy=True)
        outside=~positive
        positive[outside]=area(intersection(vector_box(x[outside]-half,y[outside]-half,
                                                       x[outside]+half,y[outside]+half),domain)) > 0
        derived=derived.loc[positive].copy()
    elif 'BND_MODE' in master_grid and master_grid.BND_MODE.eq('cell_intersection').any():
        raise ValueError('Intersection masters require cell_intersection derivation; regenerate a centre_inside master')
    if derived.empty:
        raise RuntimeError(
            f"No nested points selected at {target_spacing_m:g} m; check the master-grid phase/origin."
        )
    derived["SAMP_M"] = int(round(target_spacing_m))
    derived["NEST_F"] = factor
    derived = derived.sort_values([MASTER_ROW_COLUMN, MASTER_COL_COLUMN]).reset_index(drop=True)

    output_dir = os.path.dirname(str(output_path))
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
    derived.to_file(output_path)
    return derived

def load_existing_points(input_path: str, output_path: str) -> gpd.GeoDataFrame:
    from pathlib import Path
    import shutil
    sidecars = [Path(input_path).with_suffix(ext) for ext in (".cells.gpkg", ".sampling.json")]
    sampled = any(path.exists() for path in sidecars)
    if sampled and not all(path.exists() for path in sidecars):
        raise ValueError("Sampling points require both cell support and sampling provenance")
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Existing point shapefile not found: {input_path}")

    pts = gpd.read_file(input_path)
    if sampled:
        ids = pts[POINT_ID_COLUMN].astype(str) if POINT_ID_COLUMN in pts else pd.Series(dtype=str)
        if (len(ids) != len(pts) or ids.duplicated().any()
                or not ids.str.fullmatch(r"[0-9]{8}").all()
                or not pts.geometry.geom_type.eq("Point").all()):
            raise ValueError("Sampling IDs/geometries must be preserved, not regenerated")

    if pts.crs is None:
        raise ValueError("Input spatial data must have a defined CRS")
    if any(pts.geometry.geom_type == "MultiPoint"):
        pts = pts.explode(index_parts=False, ignore_index=True)
    if not all(pts.geometry.geom_type == "Point"):
        print(f"Geometry is [{pts.geometry.geom_type.unique()}]; converting to centroids.")
        pts = pts.copy()
        metric_crs = pts.to_crs("EPSG:4326").estimate_utm_crs() or "EPSG:6933"
        pts = pts.to_crs(metric_crs)
        # point_on_surface is guaranteed to remain inside polygons, unlike a
        # centroid of a concave or multipart field.
        pts["geometry"] = pts.geometry.representative_point()

    pts = pts.to_crs("EPSG:4326").reset_index(drop=True)
    pts[LAT_COLUMN]  = pts.geometry.y.round(6)
    pts[LONG_COLUMN] = pts.geometry.x.round(6)

    if POINT_ID_COLUMN not in pts.columns:
        pts[POINT_ID_COLUMN] = [f"{i+1:08d}" for i in range(len(pts))]
    else:
        original = pts[POINT_ID_COLUMN].copy()
        ids = _point_id_strings(original)
        bad = ids.isna() | (ids == "") | ids.duplicated(keep=False)
        if bad.any():
            print("ID column has NA/blank/duplicates; regenerating sequential IDs.")
            new_ids = pd.Series([f"{i+1:08d}" for i in range(len(pts))], index=pts.index)
        elif ids.str.fullmatch(r"\d{1,8}").all() and not ids.str.zfill(8).duplicated().any():
            new_ids = ids.map(lambda x: f"{int(x):08d}")
        else:
            # Includes IDs such as "1" and "01" that zero padding would merge.
            unique_order = {value: i for i, value in enumerate(ids.unique())}
            new_ids = ids.map(lambda x: f"{unique_order[x]+1:08d}")
        # Keep user-supplied identifiers so results can be joined back to the
        # source fields after IDs are padded, remapped or regenerated.
        if ORIGINAL_ID_COLUMN not in pts.columns and new_ids.tolist() != ids.tolist():
            pts[ORIGINAL_ID_COLUMN] = ids.where(ids.notna(), None)
        pts[POINT_ID_COLUMN] = new_ids

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    pts.to_file(output_path)
    if sampled:
        for source in sidecars:
            target = Path(output_path).with_suffix(".cells.gpkg" if source.name.endswith(".cells.gpkg") else ".sampling.json")
            if source.resolve() != target.resolve():
                shutil.copy2(source, target)
    return pts

def _read_wth_file(path: str):
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()

    # Daily rows follow the column header that names the date. Searching for the
    # first digit alone would pick up a station row whose INSI code is numeric.
    header_at = next(
        (i for i, ln in enumerate(lines) if re.match(r"^\s*@\s*(DATE|YRDOY|YEAR)\b", ln)), -1)
    data_start = next(
        (i for i, ln in enumerate(lines) if i > header_at and re.match(r"^\s*\d", ln)),
        None
    )

    if data_start is None:
        return lines, None

    header_lines = [ln.rstrip() for ln in lines[:data_start]]
    data_lines   = [ln.rstrip() for ln in lines[data_start:]]

    clean  = [re.sub(r"\bNA\b|\bNaN\b", " -99.0 ", ln) for ln in data_lines]
    rows   = [ln.split() for ln in clean if ln.strip()]

    if not rows:
        return header_lines, None

    ncols  = max(len(r) for r in rows)
    padded = [r + ["-99.0"] * (ncols - len(r)) for r in rows]
    arr    = np.array(padded, dtype=float)
    df     = pd.DataFrame(arr)
    return header_lines, df

def _get_year_doy(date_code: float, year_format: str):
    dc  = int(date_code)
    if year_format == "YYDDD":
        yy   = dc // 1000
        doy  = dc % 1000
        year = (2000 + yy) if yy < 80 else (1900 + yy)
    else:
        year = dc // 1000
        doy  = dc % 1000
    return year, doy

def _make_date_code(year: int, doy: int, year_format: str) -> int:
    if year_format == "YYDDD":
        return (year % 100) * 1000 + doy
    return year * 1000 + doy

def _format_wth_row(date_code: int, vals: np.ndarray, year_format: str) -> str:
    fmt_date  = f"{date_code:07d}" if year_format == "YYYYDDD" else f"{date_code:05d}"
    num_parts = "".join(f"{v:6.1f}" for v in vals)
    return f"{fmt_date:>7s}{num_parts}".replace(" -99.0", "   -99")

def extend_weather_repeat_single_ignore_partial(
    path: str,
    ref_start_year: int,
    ref_end_year: int,
    target_end_year: int,
    verbose: bool = True,
) -> bool:
    header_lines, df = _read_wth_file(path)
    if df is None or df.empty:
        return False

    sample      = int(df.iloc[0, 0])
    year_format = "YYDDD" if len(str(sample)) <= 5 else "YYYYDDD"

    df["_year"] = df.iloc[:, 0].apply(lambda x: _get_year_doy(x, year_format)[0])
    df["_doy"]  = df.iloc[:, 0].apply(lambda x: _get_year_doy(x, year_format)[1])

    if ref_end_year < ref_start_year:
        raise ValueError("ref_end_year must be >= ref_start_year")
    complete_years = []
    for year, group in df.groupby("_year"):
        expected = set(range(1, 367 if _is_leap(int(year)) else 366))
        actual = set(pd.to_numeric(group["_doy"], errors="coerce").dropna().astype(int))
        if actual == expected and len(group) == len(expected):
            complete_years.append(int(year))

    eligible = [y for y in complete_years if ref_start_year <= y <= ref_end_year]
    if not eligible:
        raise ValueError(
            f"No complete, duplicate-free reference year in {ref_start_year}-{ref_end_year}: {path}"
        )
    chosen_ref = max(eligible)
    last_full = max(complete_years)
    # Drop a trailing partial year before appending repeated complete years.
    df_trunc = df[df["_year"] <= last_full].copy()

    if last_full >= target_end_year:
        return True   # already covers target

    body_cols = [c for c in df_trunc.columns if c not in ("_year", "_doy")]

    ref_block = df[df["_year"] == chosen_ref][body_cols].copy().reset_index(drop=True)
    if ref_block.empty:
        raise ValueError(f"Reference year {chosen_ref} is absent from {path}")

    ref_doys        = ref_block.iloc[:, 0].apply(lambda x: _get_year_doy(x, year_format)[1])
    ref_yr_in_block = _get_year_doy(ref_block.iloc[0, 0], year_format)[0]
    ref_dates       = pd.to_datetime(
        (ref_yr_in_block * 1000 + ref_doys.astype(int).to_numpy()).astype(str), format="%Y%j")
    ref_mmdd        = ref_dates.strftime("%m-%d")

    base_df = df_trunc[body_cols].copy().reset_index(drop=True)

    added = []
    for tgt_year in range(last_full + 1, target_end_year + 1):
        n_days    = 366 if _is_leap(tgt_year) else 365
        tgt_dates = pd.date_range(f"{tgt_year}-01-01", periods=n_days, freq="D")
        tgt_mmdd  = tgt_dates.strftime("%m-%d")

        idx_rows = []
        for mm in tgt_mmdd:
            cands = np.where(ref_mmdd == mm)[0]
            if len(cands):
                idx_rows.append(int(cands[0]))
            elif mm == "02-29":
                c228 = np.where(ref_mmdd == "02-28")[0]
                idx_rows.append(int(c228[0]) if len(c228) else 0)
            else:
                fallback = 0
                for k in range(1, 6):
                    prev = (tgt_dates[tgt_mmdd.tolist().index(mm)] -
                            pd.Timedelta(days=k)).strftime("%m-%d")
                    pc   = np.where(ref_mmdd == prev)[0]
                    if len(pc):
                        fallback = int(pc[0])
                        break
                idx_rows.append(fallback)

        blk            = ref_block.iloc[idx_rows].copy().reset_index(drop=True)
        new_codes      = [_make_date_code(tgt_year, doy + 1, year_format) for doy in range(n_days)]
        blk.iloc[:, 0] = new_codes
        blk            = blk.fillna(-99.0)
        added.append(blk)

    final_df = pd.concat([base_df] + added, ignore_index=True) if added else base_df

    date_codes = final_df.iloc[:, 0].astype(int)
    val_cols   = final_df.iloc[:, 1:]
    date_strs  = date_codes.apply(
        lambda dc: (f"{dc:07d}" if year_format == "YYYYDDD" else f"{dc:05d}")
    )
    val_strs = val_cols.apply(
        lambda col: col.fillna(-99.0).map(lambda v: f"{v:6.1f}"), axis=0
    )
    rows_out = date_strs.str.rjust(7) + val_strs.apply(lambda r: "".join(r.values), axis=1)
    rows_out = rows_out.str.replace(" -99.0", "   -99", regex=False)

    import tempfile
    target = Path(path)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", newline="\n", dir=target.parent,
        prefix=target.name + ".", suffix=".partial", delete=False,
    ) as fh:
        partial = Path(fh.name)
        fh.write("\n".join(header_lines) + "\n")
        fh.write("\n".join(rows_out.tolist()) + "\n")
    os.replace(partial, target)

    if verbose:
        print(f"Wrote extended file: {path} up to {target_end_year}")
    return True

def write_dssbatch(experiment_file: str, trtno_list: list,
                   batch_path: str, run_mode: str = "experiment") -> None:
    mode_tag = "EXPERIMENT" if run_mode == "experiment" else "SEQUENCE"
    header   = (
        f"$BATCH({mode_tag})\n"
        "!\n"
        "@ FILEX                                                                                        "
        "TRTNO RP SQ OP CO\n"
    )
    fname = os.path.basename(experiment_file)
    if len(fname) > 92 or not fname.isascii() or any(c in fname for c in "\r\n"):
        raise ValueError("DSSAT FileX basename must be ASCII and at most 92 characters")
    lines = []
    for trt in trtno_list:
        # FileX must start at column 1 (no leading space): CSM.for computes
        # END_POS=INDEX(line, BLANK) then reads FILEX=line(END_POS-12:END_POS-1).
        # A leading space puts the first blank at column 1 -> negative substring
        # index -> "Substring out of bounds" crash in CSM.for.
        filex_padded = f"{fname:<93s}"
        lines.append(f"{filex_padded}{trt:6d}  1  0  1  0")

    if os.path.islink(batch_path):
        os.unlink(batch_path)
    with open(batch_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(header)
        fh.write("\n".join(lines) + "\n")

def write_dssbatch_sequence(experiment_file: str, trt: int,
                            seq_start: int, seq_end: int,
                            batch_path: str) -> None:
    fname  = os.path.basename(experiment_file)
    if len(fname) > 92 or not fname.isascii() or any(c in fname for c in "\r\n"):
        raise ValueError("DSSAT FileX basename must be ASCII and at most 92 characters")
    if seq_end < seq_start:
        raise ValueError("seq_end must be >= seq_start")
    header = (
        "$BATCH(SEQUENCE)\n"
        "!\n"
        "@ FILEX                                                                                        "
        "TRTNO RP SQ OP CO\n"
    )
    lines = []
    for sq in range(seq_start, seq_end + 1):
        # Column layout is load-bearing in SEQUENCE mode. CSM.for reads the
        # treatment fields from CHARTEST(93:113) with FORMAT(3(1X,I6)):
        #   cols 94-99 = TRTNO, 101-106 = RP, 108-113 = ROTNO/SQ.
        # The SQ (rotation) field MUST land in 108-113; if it does not, sequence
        # mode mis-reads the rotation number and aborts with libgfortran IOSTAT
        # 5010 (read overflow) while parsing the FileX. FileX still starts in
        # column 1 (a leading blank breaks CSM's INDEX/substring math, see
        # write_dssbatch). Build it field-by-field so the columns are exact:
        #   <92 FileX> SP <TRTNO i6> SP <RP i6> SP <SQ i6> SP <OP i6> SP <CO i6>
        lines.append(f"{fname:<92s} {trt:6d} {1:6d} {sq:6d} {1:6d} {0:6d}")

    if os.path.islink(batch_path):
        os.unlink(batch_path)
    with open(batch_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(header)
        fh.write("\n".join(lines) + "\n")

def normalize_treatment_list(treatment_start: int,
                             treatment_end: int,
                             treatment_list: Optional[list] = None,
                             treatments: Optional[list] = None) -> list[int]:
    has_list = treatment_list is not None and len(treatment_list) > 0
    has_legacy = treatments is not None and len(treatments) > 0
    if has_list and has_legacy:
        raise ValueError(
            "Use only one explicit treatment selector: 'treatment_list'. "
            "The legacy 'treatments' argument is ambiguous and is ignored by new configs."
        )
    explicit = treatment_list
    if has_legacy:
        explicit = treatments
        has_list = True

    if has_list:
        raw_values = explicit
    else:
        start = int(treatment_start)
        end = int(treatment_end)
        if end < start:
            raise ValueError(
                f"treatment_end ({end}) must be >= treatment_start ({start})."
            )
        raw_values = range(start, end + 1)

    seen = set()
    trt_vec: list[int] = []
    for value in raw_values:
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"Treatment ID {value!r} is not an integer") from None
        if not math.isfinite(numeric) or not numeric.is_integer():
            raise ValueError(f"Treatment ID {value!r} is not an integer")
        trt = int(numeric)
        if trt < 1:
            raise ValueError("Treatment IDs must be positive integers.")
        if trt not in seen:
            seen.add(trt)
            trt_vec.append(trt)

    if not trt_vec:
        raise ValueError(
            "No valid treatments selected. Set treatment_start/treatment_end "
            "or treatment_list."
        )
    return trt_vec

def run_dssat(run_dir: str, exe: str, run_mode_flag: str = "A",
              filex: str = "", model: Optional[str] = None,
              timeout: Optional[float] = None, dssat_root: Optional[str] = None) -> None:
    """Run DSSAT in `run_dir`; its messages go to a log there, a failure raises.

    `dssat_root` is the installation folder. The Rust version (`dssat-csm`) uses it
    for Genotype, StandardData, Soil and Weather; the Fortran version takes these
    folders from its DSSATPRO file.
    """
    if run_mode_flag in ("B", "Q", "N", "S"):
        arg = "DSSBatch.V48"
    else:
        arg = filex if filex else "DSSBatch.V48"
    exe_path = None
    try:
        from cropmodel_data.discovery import find_dssat
        exe_path = find_dssat(exe)
    except (ImportError, OSError):
        pass

    if not exe_path:
        if exe:
            cand = shutil.which(exe) if not os.path.isabs(exe) else exe
            if cand and os.path.exists(cand):
                exe_path = os.path.abspath(cand)
            elif sys.platform == "win32" and not str(exe).lower().endswith(".exe"):
                cand_exe = shutil.which(f"{exe}.exe")
                if cand_exe and os.path.exists(cand_exe):
                    exe_path = os.path.abspath(cand_exe)
        if not exe_path:
            env_val = os.environ.get("DSSAT_EXE", "").strip()
            if env_val and os.path.exists(env_val):
                exe_path = os.path.abspath(env_val)

    if not exe_path or not os.path.exists(exe_path):
        raise FileNotFoundError(f"DSSAT executable not found: {exe}")

    cmd = [exe_path, run_mode_flag, arg]
    if model:
        cmd = [exe_path, str(model), run_mode_flag, arg]
    environment = None
    if dssat_root:
        from cropmodel_data.discovery import dssat_environment
        environment = {**os.environ, **dssat_environment(dssat_root)}
    result = subprocess.run(
        cmd,
        cwd=run_dir,
        env=environment,
        timeout=timeout,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    log_path = os.path.join(run_dir, f"dssat_{run_mode_flag}_stdout_stderr.log")
    output = "\n".join(part for part in (result.stdout, result.stderr) if part)
    if output:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(output.rstrip() + "\n")
    if result.returncode != 0:
        tail = " | ".join(output.splitlines()[-12:]) if output else "<no stdout/stderr captured>"
        try:
            from cropmodel_data.discovery import dssat_path_issue
            hint = dssat_path_issue(exe_path, run_dir)
        except (ImportError, OSError):
            hint = None
        raise RuntimeError(
            f"DSSAT exited with status {result.returncode} in mode {run_mode_flag} "
            f"using {arg}. Log: {log_path}. Tail: {tail}" + (f". Possible cause: {hint}" if hint else "")
        )


# Backward-compatible aliases for consumers that imported the private helpers
# before the v0.3.0 public API promotion.
_write_dssbatch = write_dssbatch
_write_dssbatch_sequence = write_dssbatch_sequence
_normalize_treatment_list = normalize_treatment_list
_run_dssat = run_dssat

def _read_csv_safe(path: str) -> Optional[pd.DataFrame]:
    if not os.path.exists(path):
        return None
    try:
        text_cols = {"CR", "MODEL", "EXNAME", "TNAM", "FNAM", "WSTA", "SOIL_ID"}
        df = pd.read_csv(
            path,
            index_col=False,
            encoding="utf-8",
            dtype={c: str for c in text_cols},
        )
        num_cols = [c for c in df.columns if c not in text_cols]
        for column in num_cols:
            col_s = df[column].astype(str).str.strip()
            is_overflow = col_s.str.match(r"^\*+$").fillna(False)
            numeric = pd.to_numeric(df[column].mask(is_overflow), errors="coerce")
            if numeric.notna().any() or is_overflow.any() or df[column].isna().all():
                df[column] = numeric.mask(np.isclose(numeric, -99.0))
        for c in text_cols & set(df.columns):
            df[c] = df[c].astype(str).str.strip()
        return df if not df.empty else None
    except pd.errors.EmptyDataError:
        return None
    except Exception as exc:
        warnings.warn(f"Could not read DSSAT output {path}; its values are left missing: "
                      f"{type(exc).__name__}: {exc}", RuntimeWarning, stacklevel=2)
        return None

def _merge_supplemental(point_dir: str, master_runs: pd.DataFrame) -> pd.DataFrame:
    mr = master_runs.copy()

    # --- soilorg ---
    soilorg = _read_csv_safe(os.path.join(point_dir, "soilorg.csv"))
    if soilorg is not None and "RUN" in soilorg.columns and "SOMCT" in soilorg.columns:
        so_grouped = soilorg.groupby("RUN")["SOMCT"]
        # Keep endpoints keyed by RUN; nth().values loses that association for
        # reordered/interleaved runs. Positional access also preserves NaNs.
        so = so_grouped.agg(
            SOMCT_start=lambda s: s.iloc[0],
            SOMCT_end=lambda s: s.iloc[-1],
        ).reset_index().rename(columns={"RUN": "RUNNO"})
        mr = mr.merge(so, on="RUNNO", how="left")
    else:
        mr["SOMCT_start"] = None
        mr["SOMCT_end"]   = None

    # --- soilni ---
    soilni = _read_csv_safe(os.path.join(point_dir, "soilni.csv"))
    if soilni is not None and "RUN" in soilni.columns:
        agg_dict = {}
        if "NAPC" in soilni.columns:
            agg_dict["NAPC"] = ("NAPC", "last")
        if "NLCC" in soilni.columns:
            agg_dict["NLCC"] = ("NLCC", "last")
        if "NI#M" in soilni.columns:
            agg_dict["NIM"]  = ("NI#M", "last")
        if agg_dict:
            sn = (soilni.groupby("RUN")
                        .agg(**agg_dict)
                        .reset_index()
                        .rename(columns={"RUN": "RUNNO"}))
            mr = mr.merge(sn, on="RUNNO", how="left")
    if "NAPC" not in mr.columns: mr["NAPC"] = None
    if "NLCC" not in mr.columns: mr["NLCC"] = None
    if "NIM"  not in mr.columns: mr["NIM"]  = None

    # --- soilwat ---
    soilwat = _read_csv_safe(os.path.join(point_dir, "soilwat.csv"))
    if soilwat is not None and "RUN" in soilwat.columns:
        agg_dict = {}
        if "IR#C" in soilwat.columns:
            agg_dict["IRC"]  = ("IR#C", "last")
        if "IRRC" in soilwat.columns:
            agg_dict["IRRC"] = ("IRRC", "last")
        if agg_dict:
            sw = (soilwat.groupby("RUN")
                         .agg(**agg_dict)
                         .reset_index()
                         .rename(columns={"RUN": "RUNNO"}))
            mr = mr.merge(sw, on="RUNNO", how="left")
    if "IRC"  not in mr.columns: mr["IRC"]  = None
    if "IRRC" not in mr.columns: mr["IRRC"] = None

    return mr

def _build_result_rows(ID: str, summary: pd.DataFrame,
                       mr: pd.DataFrame,
                       is_sequence: bool = False) -> pd.DataFrame:
    """Assemble the result DataFrame from a summary table and the augmented
    master_runs table (mr). Shared by experiment and sequence mode.

    DSSAT's ``TRNO`` column is the authoritative treatment identifier in both
    experiment and sequence output. ``RUNNO`` is only a fallback for malformed
    output without ``TRNO``; inferring from a constant TRNO is unsafe because a
    correctly selected single treatment is necessarily constant.
    """
    mr_idx = mr.set_index("RUNNO") if "RUNNO" in mr.columns else mr

    def _reindex_col(col_name: str) -> np.ndarray:
        if col_name in mr_idx.columns:
            return mr_idx[col_name].reindex(summary["RUNNO"]).values
        return np.full(len(summary), None)

    def _reindex_numeric(col_name: str) -> np.ndarray:
        if col_name not in mr_idx.columns:
            return np.full(len(summary), np.nan)
        return (pd.to_numeric(mr_idx[col_name].reindex(summary["RUNNO"]),
                              errors="coerce")
                  .to_numpy(dtype=float, na_value=np.nan))

    somct_start = _reindex_numeric("SOMCT_start")
    somct_end   = _reindex_numeric("SOMCT_end")
    somct_delta = somct_end - somct_start

    _trno = summary.get("TRNO")
    treatment_col = _trno if _trno is not None else summary["RUNNO"]

    return pd.DataFrame({
        "point_id":                               ID,
        "run_number":                             summary["RUNNO"],
        "treatment":                              treatment_col,
        "crop_code":                              summary.get("CR"),
        "latitude":                               summary.get("LAT"),
        "longitude":                              summary.get("LONG"),
        "weather_station_id":                     summary.get("WSTA"),
        "soil_profile_id":                        summary.get("SOIL_ID"),
        "dssat_file_id":                          summary.get("EXNAME"),
        "dssat_description":                      summary.get("TNAM"),
        "planting_date":                          summary.get("PDAT"),
        "emergence_date":                         summary.get("EDAT"),
        "anthesis_date":                          summary.get("ADAT"),
        "maturity_date":                          summary.get("MDAT"),
        "harvest_date":                           summary.get("HDAT"),
        "year_planting":                          pd.to_numeric(summary.get("PYEAR"), errors="coerce"),
        "year_harvest":                           summary.get("HYEAR"),
        "top_weight_kg_ha":                       summary.get("CWAM"),
        "final_grain_kg_ha":                      summary.get("HWAM"),
        "pod_weight_kg_ha":                       summary.get("PWAM"),
        "seed_weight_kg":                         summary.get("HWUM"),
        "harvest_index":                          summary.get("HIAM"),
        "maximum_lai":                            summary.get("LAIX"),
        "removed_residue_kg_ha":                  summary.get("BWAH"),
        "soil_organic_carbon_start_kg_C_ha":      somct_start,
        "soil_organic_carbon_end_kg_C_ha":        somct_end,
        "soil_organic_carbon_delta_kg_C_ha":      somct_delta,
        "final_irrigation_applications_count":    _reindex_col("IRC"),
        "final_irrigation_amount_mm":             _reindex_col("IRRC"),
        "inorganic_n_applied_count":              _reindex_col("NIM"),
        "inorganic_n_applied_kg_ha":              _reindex_col("NAPC"),
        "nitrate_leaching_kg_ha":                 _reindex_col("NLCC"),
        "cumulative_net_co2_emissions_kg_CO2_ha": pd.to_numeric(summary.get("CO2EM"), errors="coerce") * (44.0 / 12.0),
        "dssat_co2em_kg_C_ha": summary.get("CO2EM"),
        "output_metric_schema": 2,
        "flux_period_basis": "DSSAT_season_not_calendar_year",
        "soc_delta_period_basis": "first_to_last_recorded_soilorg_row",
        "cumulative_n2o_emissions_kg_N_ha":       summary.get("N2OEM"),
    })

def _run_simulation(ID: str,
                    points_row: pd.Series,
                    dssat_run_dir: str,
                    crop_extension: str,
                    template_file_name: str,
                    template_file_path: str,
                    run_mode: str,
                    treatment_start: int,
                    treatment_end: int,
                    sequence_start: int,
                    sequence_end: int,
                    weather_start_year: int,
                    weather_end_year: int,
                    dssat_exe_path: str,
                    treatment_list: Optional[list] = None,
                    treatments: Optional[list] = None,
                    timeout: Optional[float] = None,
                    dssat_root: Optional[str] = None) -> pd.DataFrame:
    point_dir = os.path.join(dssat_run_dir, ID)
    os.makedirs(point_dir, exist_ok=True)

    def log_run_error(message: str) -> None:
        line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ID {ID}: {message}"
        try:
            with open(os.path.join(point_dir, "_run_error.log"), "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass  # the message is still printed below
        print(line)

    try:
        # Invalidate completion before even preparing a rerun: setup can fail.
        out_csv = os.path.join(point_dir, f"results_{ID}.csv")
        if os.path.exists(out_csv):
            os.remove(out_csv)
        exp_path = _resolve_point_filex(
            ID, template_file_name, template_file_path, point_dir
        )
    except Exception as exc:
        log_run_error(str(exc))
        raise

    results_template = {
        "point_id": [], "run_number": [], "treatment": [], "crop_code": [],
        "latitude": [], "longitude": [], "weather_station_id": [],
        "soil_profile_id": [], "dssat_file_id": [], "dssat_description": [],
        "planting_date": [], "emergence_date": [], "anthesis_date": [],
        "maturity_date": [], "harvest_date": [],
        "year_planting": [], "year_harvest": [],
        "top_weight_kg_ha": [], "final_grain_kg_ha": [], "pod_weight_kg_ha": [],
        "seed_weight_kg": [], "harvest_index": [], "maximum_lai": [],
        "removed_residue_kg_ha": [],
        "soil_organic_carbon_start_kg_C_ha": [], "soil_organic_carbon_end_kg_C_ha": [],
        "soil_organic_carbon_delta_kg_C_ha": [],
        "final_irrigation_applications_count": [], "final_irrigation_amount_mm": [],
        "inorganic_n_applied_count": [], "inorganic_n_applied_kg_ha": [],
        "nitrate_leaching_kg_ha": [],
        "cumulative_net_co2_emissions_kg_CO2_ha": [], "dssat_co2em_kg_C_ha": [],
        "output_metric_schema": [], "flux_period_basis": [], "soc_delta_period_basis": [],
        "cumulative_n2o_emissions_kg_N_ha": [],
    }
    results = pd.DataFrame(results_template)
    run_kwargs = {key: value for key, value in
                  (("timeout", timeout), ("dssat_root", dssat_root)) if value is not None}

    try:
        trt_vec = normalize_treatment_list(
            treatment_start, treatment_end, treatment_list, treatments
        )

        def _clean_prior_outputs(folder: str):
            for fname in ("summary.csv", "soilorg.csv", "soilni.csv", "soilwat.csv", "plantgro.csv"):
                p = os.path.join(folder, fname)
                if os.path.exists(p):
                    os.remove(p)  # A locked stale input must fail the rerun.

        # ------------------------------------------------------------------ #
        # EXPERIMENT MODE                                                      #
        # ------------------------------------------------------------------ #
        if run_mode == "experiment":
            batch_path = os.path.join(point_dir, "DSSBatch.V48")
            write_dssbatch(exp_path, trt_vec, batch_path, run_mode="experiment")
            # Mode B is the batch runner and therefore honours the explicit
            # treatment rows written above. Mode A runs the FileX directly and
            # silently executes every treatment, defeating treatment_start /
            # treatment_end / treatment_list selection.
            _clean_prior_outputs(point_dir)
            run_dssat(point_dir, dssat_exe_path, "B", **run_kwargs)

            summary = _read_csv_safe(os.path.join(point_dir, "summary.csv"))
            if summary is None or summary.empty:
                raise RuntimeError(
                    "DSSAT produced no 'summary.csv'. The experiment file's "
                    "OUTPUTS line must end in FMOPT = 'C' (CSV output); 'A' "
                    "writes Summary.OUT instead. Also check ERROR.OUT, WARNING.OUT "
                    "and dssat_B_stdout_stderr.log in this folder."
                )

            summary["PYEAR"] = summary["PDAT"].astype(str).str[:4]

            master_runs = summary[["RUNNO"]].copy()
            master_runs = _merge_supplemental(point_dir, master_runs)
            run_results = _build_result_rows(ID, summary, master_runs)
            results     = pd.concat([results, run_results], ignore_index=True)

        # ------------------------------------------------------------------ #
        # SEQUENCE MODE                                                        #
        # ------------------------------------------------------------------ #
        elif run_mode == "sequence":
            all_seq_results = []

            for trt in trt_vec:
                batch_path = os.path.join(point_dir, "DSSBatch.V48")
                write_dssbatch_sequence(exp_path, trt,
                                        sequence_start, sequence_end,
                                        batch_path)
                _clean_prior_outputs(point_dir)
                run_dssat(point_dir, dssat_exe_path, "Q", **run_kwargs)

                summary = _read_csv_safe(os.path.join(point_dir, "summary.csv"))
                if summary is None or summary.empty:
                    raise RuntimeError(
                        f"trt {trt}: DSSAT produced no 'summary.csv' "
                        "(FMOPT must be 'C'; see ERROR.OUT, WARNING.OUT and "
                        "dssat_Q_stdout_stderr.log)."
                    )

                summary["PYEAR"] = summary["PDAT"].astype(str).str[:4]
                if "TRNO" not in summary.columns or summary["TRNO"].isna().all():
                    summary["TRNO"] = trt

                master_runs = summary[["RUNNO"]].copy()
                master_runs = _merge_supplemental(point_dir, master_runs)
                trt_results = _build_result_rows(ID, summary, master_runs,
                                                 is_sequence=True)
                all_seq_results.append(trt_results)

            if all_seq_results:
                results = pd.concat([results] + all_seq_results, ignore_index=True)

        else:
            raise ValueError("run_mode must be either 'experiment' or 'sequence'")

        # DSSAT coordinate overwrite fallback
        if not results.empty:
            try:
                results["latitude"]  = float(points_row.get("LAT",  np.nan))
                results["longitude"] = float(points_row.get("LONG", np.nan))
            except (AttributeError, TypeError, ValueError) as exc:
                log_run_error(f"could not set grid coordinates; keeping DSSAT values ({exc})")
            fd, staged = tempfile.mkstemp(prefix=".results-", suffix=".tmp", dir=point_dir)
            os.close(fd)
            try:
                results.to_csv(staged, index=False, na_rep="", encoding="utf-8")
                os.replace(staged, out_csv)
            finally:
                if os.path.exists(staged):
                    os.remove(staged)
        return results

    except Exception as exc:
        log_run_error(f"FATAL: {exc}")
        raise

def _run_one_point(args: dict) -> Optional[pd.DataFrame]:
    ID = args["ID"]
    row_dict = args["row_dict"]
    dssat_run_dir = args["dssat_run_dir"]
    row = pd.Series(row_dict)
    return _run_simulation(
        ID, row, dssat_run_dir,
        args["crop_extension"], args["template_file_name"], args["template_file_path"],
        args["run_mode"], args["treatment_start"], args["treatment_end"],
        args["sequence_start"], args["sequence_end"],
        args["weather_start_year"], args["weather_end_year"],
        args["dssat_exe_path"], args.get("treatment_list"), args.get("treatments"),
        args.get("timeout"), args.get("dssat_root")
    )


run_simulation = _run_simulation
