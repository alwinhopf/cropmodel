# Hybrid weather source: NASA POWER variables + local TAMSAT rainfall NetCDF.
#
# TAMSAT (Univ. Reading) is a 4 km daily African rainfall product (1983-present).
# It carries rainfall only, so this backend mirrors the CHIRPS/MSWEP hybrids:
# temperature/radiation/humidity/wind come from NASA POWER and rainfall is
# replaced with TAMSAT where available. Pairs with iSDAsoil for an Africa stack.

from .weather_nasapower import _fetch_nasa_power
from .weather_rainfall_merge import replace_power_rain


def process_weather_tamsat(
    shapefile, start_year, end_year, output_dir,
    id_col, lat_col, lon_col, n_cores, log_file,
    tamsat_nc_dir: str,
) -> None:
    """Write DSSAT .WTH using NASA POWER plus local TAMSAT (Africa) rainfall."""
    replace_power_rain(shapefile, start_year, end_year, output_dir, id_col, lat_col, lon_col,
                       n_cores, log_file, tamsat_nc_dir, ["tamsat", "rfe", "rain", "precip"], ["rfe", "rain", "precip"],
                       "TAMSAT", "TAMS", _fetch_nasa_power)
