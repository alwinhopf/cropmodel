# Hybrid weather source: NASA POWER variables + local MSWEP rainfall NetCDF.

from .weather_nasapower import _fetch_nasa_power
from .weather_rainfall_merge import replace_power_rain


def process_weather_mswep(
    shapefile, start_year, end_year, output_dir,
    id_col, lat_col, lon_col, n_cores, log_file,
    mswep_nc_dir: str,
) -> None:
    """Write DSSAT .WTH using NASA POWER plus local MSWEP precipitation."""
    replace_power_rain(shapefile, start_year, end_year, output_dir, id_col, lat_col, lon_col,
                       n_cores, log_file, mswep_nc_dir, ["mswep", "precip", "pr"], ["precip", "pr"],
                       "MSWEP", "MSWP", _fetch_nasa_power)
