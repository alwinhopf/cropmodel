# File: weather_eobs.py
# Python port of weather_eobs.R
#
# Weather source: E-OBS (ECA&D European gridded daily observations) -> DSSAT .WTH.
#
# WHY: E-OBS is the standard high-resolution (0.1°, ~11 km) daily gauge-based
# gridded dataset for Europe, 1950-present. Unlike most gridded products it
# includes daily GLOBAL RADIATION (qq), so DSSAT's SRAD comes straight from the
# data rather than being estimated — a good European peer to Daymet/PRISM and a
# gridded complement to the DWD station product.
#
# E-OBS variables (one NetCDF per variable, single data variable inside):
#   tx = max temp (°C)   tn = min temp (°C)   tg = mean temp (°C)
#   rr = precipitation (mm)   qq = global radiation (W/m²)
#   fg = mean wind speed (m/s)   hu = relative humidity (%)
#
# ACCESS — two modes:
#   (A) LOCAL (default, no key): point *eobs_nc_dir* at a folder of pre-downloaded
#       E-OBS NetCDF files (e.g. tx_ens_mean_0.1deg_reg_v*.nc). Download from
#       https://www.ecad.eu/download/ensembles/download.php (free registration).
#   (B) CDS (optional): set eobs_use_cds=True to fetch an area/time SUBSET via the
#       Copernicus CDS dataset "insitu-gridded-observations-europe" (needs a
#       ~/.cdsapirc key + cdsapi, exactly like the AgERA5 module).
#
# The NetCDF extraction (_extract_points) and the .WTH formatting (_write_wth) are
# isolated from any network/credential dependency, so they are unit-testable with
# a synthetic E-OBS-structured dataset (see tests/).

from .weather_format import tav_amp_from_frame
from .weather_format import format_wth_value, wind_run

import glob
import math
import os
import shutil
import tempfile
import zipfile
from datetime import date

import numpy as np
import pandas as pd

from .credentials import make_cds_client

# DSSAT var -> (E-OBS variable name, filename token used to locate the file).
_EOBS_VARS = {
    "TMAX": "tx",
    "TMIN": "tn",
    "TMEAN": "tg",
    "RAIN": "rr",
    "SRAD": "qq",     # W/m² -> MJ/m²/day (×0.0864)
    "WIND": "fg",
    "RH2M": "hu",
}
_CDS_DATASET = "insitu-gridded-observations-europe"


# ---------------------------------------------------------------------------
# Climatology helpers (shared convention with the other weather modules)
# ---------------------------------------------------------------------------

def _calc_tav(df) -> float:
    """Annual mean temperature (shared definition, see weather_format.tav_amp)."""
    return tav_amp_from_frame(df)[0]


def _calc_amp(df) -> float:
    """Annual temperature amplitude (shared definition, see weather_format.tav_amp)."""
    return tav_amp_from_frame(df)[1]


def _tdew_from_rh(tmean_c, rh_pct):
    """Dew-point (°C) from mean temperature + relative humidity (Magnus)."""
    t = np.asarray(tmean_c, dtype=float)
    rh = np.clip(np.asarray(rh_pct, dtype=float), 1.0, 100.0)
    a, b = 17.625, 243.04
    with np.errstate(invalid="ignore", divide="ignore"):
        gamma = np.log(rh / 100.0) + (a * t) / (b + t)
        td = (b * gamma) / (a - gamma)
    return td


# ---------------------------------------------------------------------------
# File resolution + optional CDS fetch
# ---------------------------------------------------------------------------

def _find_var_file(eobs_nc_dir: str, token: str):
    """Locate the E-OBS NetCDF for a variable token (e.g. 'tx') in a folder."""
    from .weather_gridded_common import find_nc_files
    return find_nc_files(eobs_nc_dir, [token]) or None


def _download_eobs_cds(token: str, year_start: int, year_end: int, area,
                       cache_dir: str, version="30.0e"):
    """Fetch a complete E-OBS variable; CDS offers no spatial/temporal subset."""
    import cdsapi
    area = [round(float(v), 6) for v in area]
    if len(area) != 4 or area[0] < area[2] or area[1] > area[3]:
        raise ValueError("E-OBS area must be N,W,S,E")
    os.makedirs(cache_dir, exist_ok=True)
    version = version.replace("_", ".")
    dest = os.path.join(cache_dir, f"eobs_v3_full_{token}_{version}_0.1deg.nc")
    def valid(path):
        try:
            import xarray as xr
            with xr.open_dataset(path) as ds:
                return bool(ds.data_vars) and ds.sizes.get("time", 0) > 0
        except Exception:
            return False
    if valid(dest):
        return dest
    name_map = {"tx": "maximum_temperature", "tn": "minimum_temperature",
                "tg": "mean_temperature", "rr": "precipitation_amount",
                "qq": "surface_shortwave_downwelling_radiation",
                "fg": "wind_speed", "hu": "relative_humidity"}
    req = {
        "product_type": "ensemble_mean",
        "variable": name_map.get(token, token),
        "grid_resolution": "0_1deg",
        "licence_type": "restricted_research_licence",
        "version": version.replace(".", "_"),
    }
    try:
        from .provider_cache import cache_file_lock
        with cache_file_lock(dest + '.lock'):
            if valid(dest):
                return dest
            fd, stage = tempfile.mkstemp(prefix='.eobs-', dir=cache_dir)
            os.close(fd)
            unpacked = stage + '.nc'
            try:
                make_cds_client(cdsapi).retrieve(_CDS_DATASET, req, stage)
                candidate = stage
                if zipfile.is_zipfile(stage):
                    with zipfile.ZipFile(stage) as archive:
                        members = [i for i in archive.infolist() if i.filename.lower().endswith('.nc')]
                        if len(members) != 1:
                            raise ValueError('E-OBS variable archive must contain exactly one NetCDF')
                        # Ignore member paths; stream to our own unique destination.
                        with archive.open(members[0]) as source, open(unpacked, 'wb') as target:
                            shutil.copyfileobj(source, target, length=1024*1024)
                    candidate = unpacked
                if not valid(candidate):
                    raise ValueError("E-OBS response is not a valid time-series NetCDF")
                os.replace(candidate, dest)
                return dest
            finally:
                for path in (stage, unpacked):
                    if os.path.exists(path): os.unlink(path)
    except Exception as exc:  # noqa: BLE001
        # Stop: a skipped variable would be written as -99 in every file.
        from .provider_retry import ProviderConnectivityError, provider_transient
        failure = ProviderConnectivityError if provider_transient(exc) else RuntimeError
        raise failure(f"E-OBS CDS download failed ({token}): {exc}") from exc


# ---------------------------------------------------------------------------
# NetCDF point extraction (TESTABLE with a synthetic dataset; no network)
# ---------------------------------------------------------------------------

def _extract_points(path: str, dssat_var: str, ids, lats, lons,
                    year_start: int, year_end: int) -> dict:
    """Extract a per-point daily series ({pid: {YYYYDOY: value}}) for one var."""
    from .weather_gridded_common import extract_netcdf_series
    kind = {"TMAX": "temp", "TMIN": "temp", "TMEAN": "temp", "SRAD": "srad", "RAIN": "rain", "WIND": "wind", "RH2M": "rh"}[dssat_var]
    return extract_netcdf_series(path, [_EOBS_VARS[dssat_var]], ids, lats, lons, year_start, year_end, kind, wind_height_m=10 if kind == "wind" else None)


# ---------------------------------------------------------------------------
# .WTH writer (TESTABLE with synthetic data; no network)
# ---------------------------------------------------------------------------

def _write_wth(df: pd.DataFrame, pid: str, lat: float, lon: float,
               output_dir: str, allow_temperature_inversion: bool = False) -> str:
    """Write one DSSAT .WTH from a daily DataFrame (E-OBS header/INSI)."""
    from .weather_gridded_common import write_wth
    return write_wth(df, pid, lat, lon, output_dir, "E-OBS", "EOBS", wndht=10,
                     allow_temperature_inversion=allow_temperature_inversion)


def _assemble_and_write(per_var, ids, lats, lons, output_dir, log_file, start=None, end=None) -> int:
    """Join per-variable series into per-point frames and write .WTH files."""
    written = 0
    for pid, lat, lon in zip(ids, lats, lons):
        try:
            cols = {}
            for dssat_var in _EOBS_VARS:
                series = per_var.get(dssat_var, {}).get(pid, {})
                cols[dssat_var] = pd.Series(series, dtype="float64")
            tmax = cols["TMAX"]
            if tmax.empty:
                from .spatial_fallback import record_provider_outcome
                record_provider_outcome(output_dir, pid, "no_data", "No E-OBS values at this point")
                raise ValueError("No E-OBS data extracted for this point (outside grid / land mask).")
            frame = pd.DataFrame(cols)
            frame.index.name = "DATE"
            frame = frame.reset_index()
            dts = pd.to_datetime(frame["DATE"], format="%Y%j")
            frame["YEAR"] = dts.dt.year
            frame["MM"] = dts.dt.month
            # Derive TDEW from mean temp + RH where both exist, else -99.
            if "TMEAN" in frame and "RH2M" in frame and frame["TMEAN"].notna().any() and frame["RH2M"].notna().any():
                frame["TDEW"] = _tdew_from_rh(frame["TMEAN"].values, frame["RH2M"].values)
            else:
                frame["TDEW"] = -99.0
            for need in ("SRAD", "RAIN", "RH2M", "WIND", "TDEW"):
                if need not in frame:
                    frame[need] = -99.0
            frame = frame[frame["TMAX"].notna() & frame["TMIN"].notna()].reset_index(drop=True)
            frame = frame.fillna(-99)
            from .weather_gridded_common import validate_daily_forcing
            validate_daily_forcing(frame, start, end, allow_temperature_inversion=True)
            _write_wth(frame, pid, lat, lon, output_dir, allow_temperature_inversion=True)
            written += 1
        except Exception as exc:  # noqa: BLE001
            msg = f"\n--- ERROR ---\nE-OBS point {pid} ({lat:.3f},{lon:.3f}): {exc}\n"
            print(msg)
            with open(log_file, "a", encoding="utf-8") as lf:
                lf.write(msg)
    return written


# ---------------------------------------------------------------------------
# Public entry point (mirrors the other weather sources)
# ---------------------------------------------------------------------------

def process_weather_eobs(
    shapefile,           # GeoDataFrame
    start_year: int,
    end_year: int,
    output_dir: str,
    id_col: str,
    lat_col: str,
    lon_col: str,
    n_cores: int,        # kept for API compatibility (extraction is serial I/O)
    log_file: str,
    eobs_nc_dir: str = "",
    eobs_cache_dir: str = "",
    eobs_use_cds: bool = False,
    eobs_version: str = "30.0e",
) -> None:
    """Build DSSAT .WTH from E-OBS for every grid point.

    Provide pre-downloaded E-OBS NetCDFs via *eobs_nc_dir* (default), or set
    *eobs_use_cds=True* to fetch an area subset through the Copernicus CDS
    (requires ~/.cdsapirc + cdsapi). TMAX/TMIN/RAIN are required; SRAD comes from
    E-OBS global radiation (qq); WIND/RH/TDEW are filled where available, else -99.
    """
    from .provider_cache import prepare_provider_output
    prepare_provider_output(output_dir, "process_weather_eobs")
    os.makedirs(output_dir, exist_ok=True)
    end_year = min(end_year, date.today().year)

    pts = shapefile.copy()
    if hasattr(pts, "geometry"):
        pts = pts.to_crs("EPSG:4326")
        pts[lat_col] = pts.geometry.y
        pts[lon_col] = pts.geometry.x
    ids = [str(r[id_col]) for _, r in pts.iterrows()]
    lats = np.array([float(r[lat_col]) for _, r in pts.iterrows()])
    lons = np.array([float(r[lon_col]) for _, r in pts.iterrows()])

    print(f"--- Starting E-OBS Processing (Years: {start_year}–{end_year}) ---")

    # Resolve a NetCDF file path per variable (local folder or CDS subset).
    var_paths = {}
    if eobs_use_cds:
        if not eobs_cache_dir:
            eobs_cache_dir = os.path.join(output_dir, "eobs_cache")
        os.makedirs(eobs_cache_dir, exist_ok=True)
        pad = 0.2
        area = [float(lats.max() + pad), float(lons.min() - pad),
                float(lats.min() - pad), float(lons.max() + pad)]
        print("  E-OBS via Copernicus CDS (requires ~/.cdsapirc + cdsapi).")
        for dssat_var, token in _EOBS_VARS.items():
            var_paths[dssat_var] = _download_eobs_cds(token, start_year, end_year, area, eobs_cache_dir, version=eobs_version)
    else:
        if not eobs_nc_dir or not os.path.isdir(eobs_nc_dir):
            raise FileNotFoundError(
                "E-OBS local mode needs eobs_nc_dir pointing at a folder of E-OBS "
                "NetCDF files (tx/tn/rr/qq...). Download from www.ecad.eu, or set "
                "eobs_use_cds=True for the Copernicus CDS subset path.")
        for dssat_var, token in _EOBS_VARS.items():
            var_paths[dssat_var] = _find_var_file(eobs_nc_dir, token)

    if not var_paths.get("TMAX") or not var_paths.get("TMIN"):
        raise FileNotFoundError("E-OBS requires at least tx (TMAX) and tn (TMIN) NetCDF files.")

    from .weather_gridded_common import last_local_day
    per_var = {}
    for dssat_var, path in var_paths.items():
        if not path:
            if dssat_var in ("SRAD", "WIND", "RH2M", "TMEAN", "RAIN"):
                print(f"  E-OBS: no file for {dssat_var} ({_EOBS_VARS[dssat_var]}); it will be written as -99.")
            continue
        per_var[dssat_var] = _extract_points(path, dssat_var, ids, lats, lons, start_year, end_year)

    written = _assemble_and_write(per_var, ids, lats, lons, output_dir, log_file, f"{start_year}-01-01",
                                  last_local_day(per_var, end_year, [v for v in ("TMAX", "TMIN", "RAIN", "SRAD") if v in per_var]))
    print(f"\nE-OBS processing complete: {written}/{len(ids)} points written to '{output_dir}'.\n")
