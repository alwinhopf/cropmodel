# Hybrid weather source: NASA POWER variables + local APHRODITE rainfall NetCDF.
#
# APHRODITE (Asian Precipitation - Highly-Resolved Observational Data) is a dense
# rain-gauge daily product for monsoon Asia / South & SE Asia / Himalaya / Middle
# East (0.25 or 0.5 deg, 1951-). Its core product is precipitation (the separate
# temperature product is daily MEAN only), so this backend mirrors the CHIRPS/
# MSWEP hybrids: T/SRAD/RH/wind come from NASA POWER, rainfall from APHRODITE.

from .weather_nasapower import _fetch_nasa_power
from .weather_rainfall_merge import replace_power_rain


def process_weather_aphrodite(
    shapefile, start_year, end_year, output_dir,
    id_col, lat_col, lon_col, n_cores, log_file,
    aphrodite_nc_dir: str,
) -> None:
    """Write DSSAT .WTH using NASA POWER plus local APHRODITE (Asia) rainfall."""
    replace_power_rain(shapefile, start_year, end_year, output_dir, id_col, lat_col, lon_col,
                       n_cores, log_file, aphrodite_nc_dir, ["aphro", "precip", "rain", "pr"], ["precip", "rain", "pr"],
                       "APHRODITE", "APHR", _fetch_nasa_power)
