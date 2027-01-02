"""Optional bounded relocation of provider sampling, with or without a land mask.

Candidates are mask pixel centres or a local metric lattice, ordered by distance. A candidate
is accepted only if the SAME location produces a complete valid input. The
representative model point and ID remain unchanged. No source values are filled.
"""
from functools import wraps
from pathlib import Path
import inspect
import json
import math
import os
import tempfile
import re


def fallback_policy_key(config):
    """Separate optional relocated inputs using directory names, no sidecars."""
    if not config.get("input_fallback_enabled", False):
        return ""
    import hashlib
    mode = str(config.get("input_fallback_mode", "nearest_valid_land"))
    if mode not in ("nearest_valid", "nearest_valid_land"):
        raise ValueError("input_fallback_mode must be nearest_valid or nearest_valid_land")
    values = config.get("input_fallback_land_values", [])
    policy = dict(version="land-v1",land_mask=str(config.get("input_fallback_land_mask", "")).replace("\\", "/"),
        max_distance_m=f'{float(config.get("input_fallback_max_distance_m",500)):g}',
        max_candidates=str(int(config.get("input_fallback_max_candidates",10000))),
        within_cell="true" if config.get("input_fallback_within_cell",True) else "false",
        cell_crs=str(config.get("input_fallback_cell_crs","EPSG:5070")),
        land_values=[f'{float(v):g}' for v in sorted(values)])
    if mode == "nearest_valid":
        policy.update(version="valid-v1", land_mask="", land_values=[],
                      search_step_m=f'{float(config.get("input_fallback_search_step_m",50)):g}')
    fraction = float(config.get("input_fallback_resolution_fraction", 0))
    if not math.isfinite(fraction) or not 0 <= fraction <= 0.5:
        raise ValueError("Fallback resolution fraction must be between 0 and 0.5")
    if fraction:
        policy.update(radius_version="relative-v1", resolution_fraction=f"{fraction:g}",
                      resolution_m=f'{float((config.get("grid_spacing_meters", 0) if config.get("input_fallback_resolution_m") is None else config["input_fallback_resolution_m"])):g}')
    return 'f'+hashlib.sha256(json.dumps(policy,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()[:8]


def _log_offsets(output):
    return {p: p.stat().st_size for p in Path(output).glob("*.log")}


def _service_failure(output, offsets):
    for path in Path(output).glob("*.log"):
        start = offsets.get(path, 0)
        if path.stat().st_size < start:
            start = 0
        with path.open("rb") as fh:
            fh.seek(start)
            text = fh.read().decode("utf-8", errors="replace")
        if re.search(r"connection|connectivity|unreachable|timeout|timed out|resolve host|\b(?:429|50[234]|401|403)\b.{0,20}(?:HTTP|Error|status)|HTTP[^\n]{0,30}\b(?:429|50[234]|401|403)\b|authentication|credentials|API.?key|unauthori[sz]ed|forbidden|licen[cs]e|TIFFFillStrip|IReadBlock|ReadEncodedStrip", text, re.I):
            return text[-2000:]
    return ""


def provider_outcomes(output_dir):
    """Read latest diagnostic outcomes; these are status logs, not provenance."""
    records = {}
    path = Path(output_dir) / "download_outcomes.log"
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                value = json.loads(line)
                records[str(value["point_id"])] = value
            except (ValueError, KeyError, TypeError):
                continue
    return records


def record_provider_outcome(output_dir, point_id, status, reason=""):
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    with (Path(output_dir) / "download_outcomes.log").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(point_id=str(point_id), status=status, reason=str(reason))) + "\n")


def classify_provider_error(error):
    from .provider_retry import provider_transient
    import re
    text = str(error)
    if provider_transient(error):
        return "retryable"
    if re.search(r"outside .*?(spatial coverage|grid|extent)|outside (coverage|bounds)|no usable soil data for any point \(all coordinates returned null\)|no usable POLARIS data for any point|no soil|no layers|missing soil predictor|no.?data|fully masked|all.*?masked", text, re.I):
        return "no_data"
    return "retryable"


def nearest_land_candidates(longitude, latitude, land_mask, land_values,
                            max_distance_m=500, cell_size_m=None,
                            cell_crs="EPSG:5070", cell_center=None,
                            max_candidates=10000):
    import numpy as np
    import rasterio
    from rasterio.windows import from_bounds, Window
    from rasterio.warp import transform_bounds
    from pyproj import Geod, Transformer
    if not land_mask or not land_values:
        raise ValueError("Spatial fallback requires an explicit land mask and land class values")
    if not math.isfinite(max_distance_m) or max_distance_m <= 0 or not 1 <= max_candidates <= 10000:
        raise ValueError("Fallback radius must be positive and finite; candidate limit must be 1..10000")
    geod = Geod(ellps="WGS84")
    # Geodesic envelope, expanded slightly for curvature at high latitudes.
    azimuth = np.arange(0, 360, 5)
    x, y, _ = geod.fwd(np.full(len(azimuth), longitude), np.full(len(azimuth), latitude),
                       azimuth, np.full(len(azimuth), max_distance_m * 1.01))
    with rasterio.open(land_mask) as src:
        if not src.crs:
            raise ValueError("Fallback land mask has no CRS")
        bounds = transform_bounds("EPSG:4326", src.crs, min(x), min(y), max(x), max(y), densify_pts=21)
        if cell_size_m is not None:
            if not math.isfinite(cell_size_m) or cell_size_m <= 0:
                raise ValueError("Fallback cell size must be positive and finite")
            tx_cell = Transformer.from_crs("EPSG:4326", cell_crs, always_xy=True)
            cx, cy = tx_cell.transform(*(cell_center or (longitude, latitude)))
            cbounds = transform_bounds(cell_crs, src.crs,
                                       cx - cell_size_m / 2, cy - cell_size_m / 2,
                                       cx + cell_size_m / 2, cy + cell_size_m / 2,
                                       densify_pts=21)
            bounds = (max(bounds[0], cbounds[0]), max(bounds[1], cbounds[1]),
                      min(bounds[2], cbounds[2]), min(bounds[3], cbounds[3]))
            if bounds[0] > bounds[2] or bounds[1] > bounds[3]:
                return []
        window = from_bounds(*bounds, transform=src.transform).round_offsets()
        # Include boundary centres, then filter by true distance.
        window = Window(window.col_off - 1, window.row_off - 1,
                        math.ceil(window.width) + 3, math.ceil(window.height) + 3)
        try:
            window = window.intersection(Window(0, 0, src.width, src.height))
        except rasterio.errors.WindowError:
            return []
        npix = window.width * window.height
        if npix > 1_000_000:
            if cell_size_m is None:
                raise ValueError("Fallback mask window too large; use a coarser mask or smaller radius")
            stride = max(1, math.ceil(math.sqrt(npix / 1_000_000.0)))
            out_h = max(1, math.ceil(window.height / stride))
            out_w = max(1, math.ceil(window.width / stride))
            from rasterio.enums import Resampling
            data = src.read(1, window=window, out_shape=(out_h, out_w),
                            resampling=Resampling.nearest, masked=True)
            win_tf = src.window_transform(window) * rasterio.Affine.scale(
                window.width / out_w, window.height / out_h)
        else:
            data = src.read(1, window=window, masked=True)
            win_tf = src.window_transform(window)
        row, col = np.where(np.isin(data.data, land_values) & ~np.ma.getmaskarray(data))
        xs, ys = rasterio.transform.xy(win_tf, row, col, offset="center")
        lon, lat = Transformer.from_crs(src.crs, "EPSG:4326", always_xy=True).transform(xs, ys)
    lon, lat = np.asarray(lon), np.asarray(lat)
    if not len(lon):
        return []
    _, _, distances = geod.inv(np.full(len(lon), longitude), np.full(len(lon), latitude), lon, lat)
    valid = (distances <= max_distance_m + 1e-6) & (distances > 1e-6)
    if cell_size_m is not None:
        if not math.isfinite(cell_size_m) or cell_size_m <= 0:
            raise ValueError("Fallback cell size must be positive and finite")
        tx = Transformer.from_crs("EPSG:4326", cell_crs, always_xy=True)
        cx, cy = tx.transform(*(cell_center or (longitude, latitude)))
        xx, yy = tx.transform(lon, lat)
        valid &= (np.abs(xx - cx) <= cell_size_m / 2) & (np.abs(yy - cy) <= cell_size_m / 2)
    ids = np.flatnonzero(valid)
    ids = sorted(ids, key=lambda i: (distances[i], lat[i], lon[i]))[:max_candidates]
    return [(float(lon[i]), float(lat[i]), float(distances[i])) for i in ids]


def nearest_input_candidates(longitude, latitude, max_distance_m=500,
                             search_step_m=50, cell_size_m=None,
                             cell_crs="EPSG:5070", cell_center=None,
                             max_candidates=10000, adaptive=False):
    """Nearest tested locations on a local metric lattice; no land mask required."""
    from pyproj import Geod, Transformer
    if not math.isfinite(max_distance_m) or max_distance_m <= 0 or not 1 <= max_candidates <= 10000:
        raise ValueError("Fallback radius must be positive and finite; candidate limit must be 1..10000")
    if not math.isfinite(search_step_m) or search_step_m <= 0:
        raise ValueError("Fallback search step must be positive and finite")
    offsets = []
    lower, step = 0.0, search_step_m
    while lower < max_distance_m:
        upper = min(max_distance_m, step * 20) if adaptive else max_distance_m
        n = math.floor(upper / step)
        if (2*n+1)**2 > 1_000_000:
            raise ValueError("Fallback search window too large; increase search step or reduce radius")
        for north in range(-n, n+1):
            for east in range(-n, n+1):
                distance = math.hypot(east, north) * step
                if lower < distance <= upper + 1e-6:
                    offsets.append((east * step, north * step, distance))
        lower, step = upper, step * 2
    tx = Transformer.from_crs("EPSG:4326", cell_crs, always_xy=True) if cell_size_m is not None else None
    if tx:
        if not math.isfinite(cell_size_m) or cell_size_m <= 0:
            raise ValueError("Fallback cell size must be positive and finite")
        cx, cy = tx.transform(*(cell_center or (longitude, latitude)))
    geod = Geod(ellps="WGS84")
    candidates = []
    for east, north, distance in offsets:
        lon, lat, _ = geod.fwd(longitude, latitude, math.degrees(math.atan2(east,north)), distance)
        if tx:
            x,y = tx.transform(lon,lat)
            if abs(x-cx) > cell_size_m/2 or abs(y-cy) > cell_size_m/2:
                continue
        candidates.append((float(lon),float(lat),float(distance)))
    return sorted(candidates,key=lambda value:(value[2],value[1],value[0]))[:max_candidates]


def spatial_fallback_provider(processor, options=None):
    """Wrap ANY point soil/weather processor; disabled is a transparent call.

    Supply ``options`` with enabled, mode, search_step_m, land_mask, land_values, max_distance_m,
    max_candidates, cell_size_m, cell_crs and log_file. Local-table providers
    retain their own matching rules: fallback cannot create absent observations.
    """
    settings = dict(options or {})
    signature = inspect.signature(processor)

    @wraps(processor)
    def wrapped(*args, **kwargs):
        if not settings.get("enabled", False) and not settings.get("record_provenance", False):
            return processor(*args, **kwargs)
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        values = dict(bound.arguments)
        point_key = next((k for k in ("shapefile", "gridfile", "grid_points") if k in values), None)
        output_key = next((k for k in ("output_dir", "output_sol_dir", "output_dir_individual") if k in values), "output_sol_dir")
        if point_key is None or output_key not in values:
            raise ValueError(f"Unsupported point/output contract for {processor.__name__}")
        mode = settings.get("mode", "nearest_valid_land")
        if mode not in ("nearest_valid", "nearest_valid_land"):
            raise ValueError("Fallback mode must be nearest_valid or nearest_valid_land")
        if settings.get("enabled",False) and mode == "nearest_valid_land" and (not settings.get("land_mask") or not settings.get("land_values")):
            raise ValueError("Enable land fallback only with an explicit land mask and land class values")
        grid = values[point_key]
        output = Path(values[output_key])
        output.mkdir(parents=True, exist_ok=True)
        id_col = values.get("id_col", "point_id")
        soil = output_key != "output_dir"
        extension = ".SOL" if soil else ".WTH"
        from .soil_validation import soil_file_issue
        from .weather_validation import is_wth_valid
        allow_inv = bool(settings.get("allow_temperature_inversion", False))
        def valid(path):
            return soil_file_issue(path) is None if soil else is_wth_valid(
                path, start_year=values.get("start_year"), end_year=values.get("end_year"),
                required_columns=("SRAD", "TMAX", "TMIN", "RAIN"),
                allow_temperature_inversion=allow_inv)
        result = None
        from .sampling_records import read_sampling_record, write_sampling_record, constrain_candidates
        cached_before = {str(pid):valid(output/(str(pid)+extension)) for pid in grid[id_col]}
        offsets = _log_offsets(output)
        for pid in grid[id_col].astype(str):
            record_provider_outcome(output,pid,"attempting")
        try:
            result = processor(*args, **kwargs)
        except Exception as error:
            if classify_provider_error(error) != "no_data":
                raise
        if not soil and callable(settings.get("repair")):
            settings["repair"](output, list(grid[id_col].astype(str)))
        outcomes = provider_outcomes(output)
        service_failure = _service_failure(output, offsets)
        wgs = grid.to_crs("EPSG:4326") if hasattr(grid, "to_crs") else grid
        for position, (_, row) in enumerate(wgs.iterrows()):
            pid = str(row[id_col])
            target = output / (pid + extension)
            if hasattr(row, "geometry"):
                requested = (row.geometry.x, row.geometry.y)
            else:
                requested = (float(row[values.get("lon_col",values.get("long_col","LONG"))]),float(row[values.get("lat_col","LAT")]))
            def provenance(status, sampled=None, distance=None, fallback=None, reason=''):
                return write_sampling_record(output,pid,extension,provider=processor.__name__,requested=requested,
                    sampled=sampled,distance=distance,fallback=fallback,status=status,reason=reason,
                    cell_id=str(row.get('cell_id',pid)),sampling_method=row.get('samp_meth'))
            if valid(target):
                if read_sampling_record(output,pid,extension) is None:
                    provenance('cached_unknown' if cached_before[pid] else 'success',
                               None if cached_before[pid] else requested,
                               None if cached_before[pid] else 0.,None if cached_before[pid] else False)
                record_provider_outcome(output, pid, "success")
                continue
            provenance('missing',reason=outcomes.get(pid,{}).get('reason','No complete valid input'))
            outcome = outcomes.get(pid, {})
            if service_failure and outcome.get("status") not in {"no_data", "outside_coverage"}:
                record_provider_outcome(output, pid, "retryable", service_failure)
                provenance("retryable",reason=service_failure)
                continue
            if outcome.get("status") == "retryable":
                provenance("retryable",reason=outcome.get("reason", "Provider unavailable"))
                continue
            if hasattr(row, "geometry"):
                longitude, latitude = row.geometry.x, row.geometry.y
            else:
                longitude, latitude = float(row[values.get("lon_col", values.get("long_col", "LONG"))]), float(row[values.get("lat_col", "LAT")])
            if not settings.get('enabled',False):
                continue
            centre = (float(row.get("orig_lon", longitude)), float(row.get("orig_lat", latitude)))
            fraction = float(settings.get("resolution_fraction", 0))
            resolution = float(settings.get("resolution_m", 0))
            if not math.isfinite(fraction) or not 0 <= fraction <= .5 or not math.isfinite(resolution) or resolution < 0:
                raise ValueError("Invalid fallback resolution or fraction")
            radius = fraction * resolution if fraction and resolution > 0 else settings.get("max_distance_m",500)
            within_cell = bool(settings.get("within_cell", True))
            cell_size = settings.get("cell_size_m")
            if cell_size is None and within_cell:
                if resolution > 0:
                    cell_size = resolution
                elif "SAMP_M" in row and row["SAMP_M"] is not None:
                    try:
                        samp_m = float(row["SAMP_M"])
                        if math.isfinite(samp_m) and samp_m > 0:
                            cell_size = samp_m
                    except (TypeError, ValueError):
                        pass
            common = dict(max_distance_m=radius,
                          cell_size_m=cell_size,
                          cell_crs=settings.get("cell_crs","EPSG:5070"),cell_center=centre,
                          max_candidates=settings.get("max_candidates",10000))
            if mode == "nearest_valid_land":
                candidates = nearest_land_candidates(longitude,latitude,settings["land_mask"],settings["land_values"],**common)
            else:
                candidates = nearest_input_candidates(longitude,latitude,
                    search_step_m=settings.get("search_step_m",50),adaptive=bool(fraction),**common)
            candidates = constrain_candidates(candidates,row,pid,settings)
            for lon, lat, distance in candidates:
                trial = grid.iloc[[position]].copy()
                if hasattr(trial, "to_crs"):
                    from shapely.geometry import Point
                    original_crs = trial.crs
                    trial = trial.to_crs("EPSG:4326")
                    trial.geometry = [Point(lon, lat)]
                    trial = trial.to_crs(original_crs)
                for key in {values.get("lon_col", values.get("long_col", "LONG")), "LONG", "longitude", "lon"}:
                    if key in trial:
                        trial[key] = lon
                for key in {values.get("lat_col", "LAT"), "LAT", "latitude", "lat"}:
                    if key in trial:
                        trial[key] = lat
                with tempfile.TemporaryDirectory(prefix=".fallback-", dir=output) as stage:
                    call = dict(values)
                    call[point_key], call[output_key] = trial, stage
                    for key in ("soilfile_csv_path", "output_csv_path", "soilfile_csv", "output_dir_csv"):
                        if key in call:
                            call[key] = os.path.join(stage, "mapping.csv")
                    if "log_file" in call:
                        call["log_file"] = os.path.join(stage, "errors.log")
                    for key in ("n_cores", "cores"):
                        if key in call:
                            call[key] = 1
                    try:
                        processor(**call)
                    except Exception as error:
                        if classify_provider_error(error) != "no_data":
                            record_provider_outcome(output, pid, "retryable", error)
                            break
                    if not soil and callable(settings.get("repair")):
                        settings["repair"](stage, [pid])
                    sampled = Path(stage) / (pid + extension)
                    if not valid(sampled):
                        failure = _service_failure(stage, {})
                        if failure:
                            record_provider_outcome(output, pid, "retryable", failure)
                            break
                        trial_outcome = provider_outcomes(stage).get(pid, {})
                        if trial_outcome.get("status") == "retryable":
                            record_provider_outcome(output, pid, "retryable", trial_outcome.get("reason", ""))
                            break
                        continue
                    # Merge provider mappings by point ID, preserving other points.
                    if soil:
                        import pandas as pd
                        for key in ("soilfile_csv_path", "output_csv_path", "soilfile_csv", "output_dir_csv"):
                            if key in values and Path(call[key]).exists():
                                mapped = pd.read_csv(call[key], dtype={id_col: str, "ID": str})
                                mapping_id = id_col if id_col in mapped else "ID"
                                destination = Path(values[key])
                                if destination.exists():
                                    previous = pd.read_csv(destination, dtype={id_col: str, "ID": str})
                                    previous = previous[previous[mapping_id].astype(str) != pid]
                                    mapped = pd.concat([previous, mapped], ignore_index=True)
                                temp = destination.with_name(destination.name + f".{os.getpid()}.tmp")
                                mapped.to_csv(temp, index=False)
                                os.replace(temp, destination)
                    os.replace(sampled, target)
                    provenance('success',(lon,lat),distance,True,'missing_or_invalid_input')
                    message = (f"[sampling fallback] {processor.__name__} point {pid}: "
                               f"({latitude:.7f},{longitude:.7f}) -> ({lat:.7f},{lon:.7f}); "
                               f"{distance:.2f} m; complete valid input")
                    print(message)
                    log_path = settings.get("log_file")
                    if log_path:
                        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
                        with open(log_path, "a", encoding="utf-8") as log:
                            log.write(message + "\n")
                    record_provider_outcome(output, pid, "success")
                    break
            if not valid(target):
                outcome=provider_outcomes(output).get(pid,{})
                status_out = 'retryable' if outcome.get('status')=='retryable' else 'unresolved'
                if status_out == 'unresolved' and outcome.get('status') in ('no_data', 'outside_coverage'):
                    record_provider_outcome(output, pid, 'outside_coverage',
                                            outcome.get('reason') or 'No valid input within cell fallback search')
                provenance(status_out,
                           reason=outcome.get('reason') or 'No tested eligible candidate produced a complete valid input')
        return result
    return wrapped


def repair_fallback_weather(directory, ids, config):
    from .weather_repair import (repair_weather_missing_values,
        repair_weather_date_gaps, repair_weather_temperature_inversions)
    common = dict(weather_dir=directory, ids=ids,
        max_gap_days=config.get("weather_repair_max_gap_days", 3),
        window_days=config.get("weather_repair_window_days", 2))
    if config.get("repair_weather_missing_values", False):
        repair_weather_missing_values(**common, variables=config.get("weather_repair_variables", ["SRAD","TMAX","TMIN","RAIN","TDEW","RH2M","WIND"]))
    if config.get("repair_weather_date_gaps", False):
        repair_weather_date_gaps(**common)
    if config.get("repair_weather_temperature_inversions", False):
        repair_weather_temperature_inversions(**common,
            method=config.get("weather_repair_inversion_method", "neighbor"),
            max_inversion_c=config.get("weather_repair_max_inversion_c", 2.0))
