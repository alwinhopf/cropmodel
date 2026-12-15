"""Run both real drivers from an empty output directory, without provider access."""
import json
import os
from pathlib import Path
import subprocess
import sys
import numpy as np
import geopandas as gpd
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box
from cropmodel_data.discovery import find_rscript
from tests.helpers.discovery import require_r_packages

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('language', ['python', 'R'])
def test_sampling_generation_reuse_and_method_isolation(tmp_path, language):
    executable = sys.executable if language == 'python' else find_rscript()
    if not executable:
        pytest.skip('Rscript unavailable')
    if language == 'R':
        require_r_packages(executable, ['cropmodeldata', 'cropmodelruntime', 'sf', 'terra', 'dplyr'])
    shapes = tmp_path/'shapes'; shapes.mkdir()
    gpd.GeoDataFrame({'NAME': ['test']}, geometry=[box(0, 0, 1000, 1000)], crs=5070).to_file(shapes/'boundary.shp')
    data = np.zeros((10, 10), dtype='uint8')
    data[:, :3] = 82; data[6:, 7:] = 82; data[0, 0] = 255
    raster = tmp_path/'mask.tif'
    with rasterio.open(raster, 'w', driver='GTiff', width=10, height=10, count=1,
                       dtype='uint8', crs=5070, transform=from_origin(0, 1000, 100, 100), nodata=255) as f:
        f.write(data, 1)
    out = tmp_path/'outputs'
    base = dict(project_name='sampling_contract', output_root_dir=str(out),
        shapefile_dir=str(shapes), boundary_shapefile_name='boundary.shp', state_name_filter=['test'],
        grid_spacing_meters=1000, use_master_grid=False, master_grid_crs='EPSG:5070',
        master_grid_origin_x=500, master_grid_origin_y=500, use_cropland_mask=True,
        cropland_raster_file=str(raster), sampling_cell_crs='EPSG:5070', sampling_strata=5,
        weather_source='NASA_POWER', soil_source='GNATSGO', dssat_exe_path=sys.executable,
        soil_cores=1, weather_cores=1, dssat_cores=1, run_step_1_soils=False,
        run_step_2_weather=False, download_only=True, run_dssat_execution=False,
        input_fallback_enabled=False)
    config = tmp_path/'config.json'
    env = dict(os.environ, DSSAT_CONFIG_FILE=str(config), DSSAT_EXE=sys.executable,
               PYTHONUTF8='1', MPLBACKEND='Agg')
    cmd = [executable]+(['--vanilla'] if language=='R' else [])+[str(ROOT/('dssat_main_pipeline.'+('py' if language=='python' else 'R')))]
    def run(**changes):
        config.write_text(json.dumps(dict(base, **changes)))
        return subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=180)
    paths = []
    for strategy in ['grid_anchor', 'nearest_cropland', 'cropland_centroid_snap', 'cropland_stratified']:
        result = run(sampling_strategy=strategy)
        assert result.returncode==0, result.stdout+result.stderr
        matches = [p for p in out.rglob('*.sampling.json') if json.loads(p.read_text())['sampling_method']==strategy]
        assert len(matches)==1
        path = matches[0].with_name(matches[0].name.replace('.sampling.json', '.shp'))
        paths.append(path)
        points = gpd.read_file(path)
        assert len(points)==(5 if strategy=='cropland_stratified' else 1)
        assert points.samp_meth.eq(strategy).all()
        assert points.weight_ha.sum()==pytest.approx(41)
        np.testing.assert_allclose(points.cell_crop, 41)
        np.testing.assert_allclose(points.known_frac, .99)
        xy = points.to_crs(5070)
        if strategy=='grid_anchor':
            np.testing.assert_allclose([xy.geometry.x.iloc[0],xy.geometry.y.iloc[0]], [500,500],atol=1e-6)
        else:
            with rasterio.open(raster) as f:
                assert all(x[0]==82 for x in f.sample(zip(xy.geometry.x,xy.geometry.y)))
        support = gpd.read_file(path.with_suffix('.cells.gpkg'), layer='sample_support')
        assert support.area.sum()==pytest.approx(1e6)
        stamp = path.stat().st_mtime_ns
        result = run(sampling_strategy=strategy)
        assert result.returncode==0, result.stdout+result.stderr
        assert 'Reusing existing derived grid' in result.stdout+result.stderr
        assert path.stat().st_mtime_ns==stamp
    assert len(set(paths))==4
    # A missing support file must regenerate the grid, not silently lose weights.
    paths[-1].with_suffix('.cells.gpkg').unlink()
    result = run(sampling_strategy='cropland_stratified')
    assert result.returncode==0, result.stdout+result.stderr
    assert paths[-1].with_suffix('.cells.gpkg').exists()
    # Prebuilt grids stay usable, retaining their original sample IDs and support.
    result = run(sampling_strategy='cropland_stratified', use_existing_point_shapefile=True,
                 existing_point_shapefile_path=str(paths[-1]))
    assert result.returncode==0, result.stdout+result.stderr
    result = run(sampling_strategy='cropland_centroid_snap', use_existing_point_shapefile=True,
                 existing_point_shapefile_path=str(paths[-1]))
    assert result.returncode!=0
    assert 'Existing points must carry matching' in result.stdout+result.stderr
    # Point filtering and relocation cannot silently override an explicit strategy.
    result = run(sampling_strategy='cropland_centroid_snap', cropland_relocate_anchor=True)
    assert result.returncode!=0
    assert 'Choose sampling_strategy' in result.stdout+result.stderr
    # Full-boundary parents also work through the master-grid branch, including
    # cells whose lattice centres fall outside the study boundary.
    result = run(sampling_strategy='nearest_cropland', use_master_grid=True,
                 master_grid_spacing_meters=1000, grid_boundary_selection='cell_intersection',
                 master_grid_origin_x=-100, master_grid_origin_y=-100)
    assert result.returncode==0, result.stdout+result.stderr
    edge = [p for p in out.rglob('*.sampling.json') if '_bi' in p.name]
    assert len(edge)==1
    cells = gpd.read_file(edge[0].with_name(edge[0].name.replace('.sampling.json','.cells.gpkg')), layer='cells')
    assert len(cells)==4
    assert cells.cell_ha.sum()==pytest.approx(100)
    assert cells.cell_crop.sum()==pytest.approx(41)
