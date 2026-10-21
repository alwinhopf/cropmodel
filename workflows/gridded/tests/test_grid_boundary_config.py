"""Offline end-to-end grid generation and cache isolation in the owned drivers."""
import json
import os
from pathlib import Path
import subprocess
import sys
import geopandas as gpd
import pytest
from shapely.geometry import box
from cropmodel_data.discovery import find_rscript

ROOT=Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('language',['python','R'])
def test_boundary_modes_generate_separate_grids_and_input_paths(tmp_path,language):
    if language=='R':
        executable=find_rscript()
        if not executable:pytest.skip('Rscript unavailable')
        probe=subprocess.run([executable,'--vanilla','-e',
            "quit(status=if(requireNamespace('cropmodelruntime',quietly=TRUE) && 'grid_boundary_key' %in% getNamespaceExports('cropmodelruntime')) 0 else 42)"],
            capture_output=True,timeout=600)
        if probe.returncode==42:
            if os.environ.get('CROPMODEL_REQUIRE_R_PARITY')=='1':pytest.fail('Install updated native runtime for workflow test')
            pytest.skip('Updated native runtime not installed')
        assert probe.returncode==0,probe.stderr
    else:executable=sys.executable
    shapes=tmp_path/'shapes';shapes.mkdir()
    gpd.GeoDataFrame({'NAME':['test']},geometry=[box(10,10,160,160)],crs=5070).to_file(shapes/'boundary.shp')
    out=tmp_path/'outputs'
    base=dict(project_name='boundary_contract',output_root_dir=str(out),shapefile_dir=str(shapes),
        boundary_shapefile_name='boundary.shp',state_name_filter=['test'],grid_spacing_meters=100,
        master_grid_spacing_meters=100,master_grid_crs='EPSG:5070',use_master_grid=True,
        weather_source='NASA_POWER',soil_source='GNATSGO',use_cropland_mask=False,
        dssat_exe_path=sys.executable,soil_cores=1,weather_cores=1,dssat_cores=1,
        run_step_1_soils=False,run_step_2_weather=False,download_only=True,
        run_dssat_execution=False,check_weather_downloads=False,check_soil_downloads=False,
        input_fallback_enabled=False)
    files={}
    for mode,count in [('centre_inside',1),('cell_intersection',9),('cell_intersection',9),('centre_inside',1)]:
        cfg=tmp_path/'config.json';cfg.write_text(json.dumps(dict(base,grid_boundary_selection=mode)))
        env=dict(os.environ,DSSAT_CONFIG_FILE=str(cfg),DSSAT_EXE=sys.executable,PYTHONUTF8='1',MPLBACKEND='Agg')
        cmd=[executable]+(['--vanilla'] if language=='R' else [])+[str(ROOT/('dssat_main_pipeline.'+('R' if language=='R' else 'py')))]
        r=subprocess.run(cmd,cwd=ROOT,env=env,capture_output=True,text=True,timeout=900)
        assert r.returncode==0,r.stdout+r.stderr
        paths=[p for p in out.rglob('*.shp') if ('_bi' in p.name)==(mode=='cell_intersection')]
        assert len(paths)==1,paths
        assert len(gpd.read_file(paths[0]))==count
        files[mode]=paths[0]
    assert files['centre_inside']!=files['cell_intersection']
    # The mode key also changes provider-input folders, even for matching source names.
    directories=[p.name for p in out.rglob('*') if p.is_dir()]
    assert any(n.startswith('boundary_contract_') and '_bi' in n and 'NASA_POWER' in n for n in directories)
    assert any(n.startswith('boundary_contract_') and '_bi' not in n and 'NASA_POWER' in n for n in directories)
    # An explicit path must not bypass mode/boundary verification.
    legacy_master=next(p for p in out.rglob('*master*.gpkg') if '_bi' not in p.name)
    cfg.write_text(json.dumps(dict(base,project_name='unsafe_master',
        grid_boundary_selection='cell_intersection',master_grid_path=str(legacy_master))))
    failed=subprocess.run(cmd,cwd=ROOT,env=env,capture_output=True,text=True,timeout=900)
    assert failed.returncode!=0
    assert 'Master boundary identity changed or is missing' in failed.stdout+failed.stderr
