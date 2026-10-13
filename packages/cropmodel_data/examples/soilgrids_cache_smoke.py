"""Offline native extraction from a previously downloaded 36-layer tiny cache."""
import argparse
from pathlib import Path
import geopandas as gpd
from cropmodel_data import process_soils_soilgrids_online
from cropmodel_data.soil_validation import soil_file_issue

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--cache-dir", required=True)
parser.add_argument("--output-dir", required=True)
args = parser.parse_args()
output = Path(args.output_dir)
output.mkdir(parents=True, exist_ok=True)
points = gpd.GeoDataFrame({"ID": ["TEST000001"]},
    geometry=gpd.points_from_xy([-90], [32]), crs="EPSG:4326")
process_soils_soilgrids_online(points, str(output / "mapping.csv"), str(output / "sol"),
                              "ID", cache_dir=args.cache_dir)
soil = output / "sol/TEST000001.SOL"
issue = soil_file_issue(soil)
if issue:
    raise RuntimeError(issue)
print(f"PASS: local SoilGrids profile validated: {soil.resolve()}")
