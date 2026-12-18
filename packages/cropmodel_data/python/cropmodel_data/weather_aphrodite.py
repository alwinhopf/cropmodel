# Hybrid weather source: NASA POWER variables + local APHRODITE rainfall NetCDF.
#
# APHRODITE (Asian Precipitation - Highly-Resolved Observational Data) is a dense
# rain-gauge daily product for monsoon Asia / South & SE Asia / Himalaya / Middle
# East (0.25 or 0.5 deg, 1951-). Its core product is precipitation (the separate
# temperature product is daily MEAN only), so this backend mirrors the CHIRPS/
# MSWEP hybrids: T/SRAD/RH/wind come from NASA POWER, rainfall from APHRODITE.

from .weather_format import format_wth_value, wind_run

import os
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np
import pandas as pd

from .weather_gridded_common import extract_netcdf_series, find_nc_files
from .weather_nasapower import _fetch_nasa_power, _calc_tav, _calc_amp


def _worker(args):
    pid = args["pid"]; lat = args["lat"]; lon = args["lon"]
    out = os.path.join(args["output_dir"], f"{pid}.WTH")
    from .weather_validation import is_wth_valid
    if is_wth_valid(out, start_date=pd.to_datetime(args["start"]).date(), end_date=pd.to_datetime(args["end"]).date(), required_columns=("SRAD", "TMAX", "TMIN", "RAIN")):
        return
    df = _fetch_nasa_power(lat, lon, args["start"], args["end"]).rename(columns={
        "ALLSKY_SFC_SW_DWN": "SRAD", "T2M_MAX": "TMAX", "T2M_MIN": "TMIN",
        "PRECTOTCORR": "RAIN", "T2MDEW": "TDEW", "RH2M": "RH2M", "WS2M": "WIND",
    })
    rain = pd.Series(args["aphro_rain"], dtype="float64")
    mapped = df["DATE"].map(rain)
    if not np.isfinite(mapped.values).all() or (mapped < 0).any():
        raise ValueError("Incomplete or invalid APHRODITE replacement rainfall")
    df["RAIN"] = mapped.values
    from .weather_gridded_common import write_wth, validate_daily_forcing
    validate_daily_forcing(df, pd.to_datetime(args["start"]), pd.to_datetime(args["end"]), allow_temperature_inversion=True)
    write_wth(df, pid, lat, lon, args["output_dir"], "NASA-POWER + APHRODITE rain (100% replacement)", "APHR", allow_temperature_inversion=True)


def process_weather_aphrodite(
    shapefile, start_year, end_year, output_dir,
    id_col, lat_col, lon_col, n_cores, log_file,
    aphrodite_nc_dir: str,
) -> None:
    """Write DSSAT .WTH using NASA POWER plus local APHRODITE (Asia) rainfall."""
    from .provider_cache import prepare_provider_output
    prepare_provider_output(output_dir, "process_weather_aphrodite")
    os.makedirs(output_dir, exist_ok=True)
    pts = shapefile.to_crs("EPSG:4326") if hasattr(shapefile, "geometry") else shapefile
    ids = [str(r[id_col]) for _, r in pts.iterrows()]
    if hasattr(pts, "geometry"):
        lats = pts.geometry.y.values.astype(float); lons = pts.geometry.x.values.astype(float)
    else:
        lats = pts[lat_col].astype(float).values; lons = pts[lon_col].astype(float).values
    path = find_nc_files(aphrodite_nc_dir, ["aphro", "precip", "rain", "pr"])
    if not path:
        raise FileNotFoundError(f"APHRODITE rainfall NetCDF not found in {aphrodite_nc_dir}")
    rain = extract_netcdf_series(path, ["precip", "rain", "pr"], ids, lats, lons,
                                 int(start_year), int(end_year), "rain")
    tasks = []
    for pid, lat, lon in zip(ids, lats, lons):
        tasks.append({"pid": pid, "lat": float(lat), "lon": float(lon),
                      "output_dir": output_dir, "start": f"{int(start_year)}0101",
                      "end": f"{int(end_year)}1231", "aphro_rain": rain.get(pid, {})})
    print(f"--- Starting NASA-POWER + APHRODITE Processing (Years: {start_year}-{end_year}) ---")
    with ProcessPoolExecutor(max_workers=n_cores) as pool:
        for fut in as_completed([pool.submit(_worker, t) for t in tasks]):
            try:
                fut.result()
            except Exception as exc:  # noqa: BLE001
                from .provider_retry import ProviderConnectivityError
                if isinstance(exc, ProviderConnectivityError):
                    raise
                with open(log_file, "a", encoding="utf-8") as lf:
                    lf.write(f"APHRODITE hybrid worker failed: {exc}\n")
    print(f"\nNASA-POWER + APHRODITE processing complete. Check '{output_dir}'.\n")
