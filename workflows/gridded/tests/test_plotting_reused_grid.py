import ast
from pathlib import Path
import shutil
import subprocess

import pandas as pd
import pytest

try:
    import geopandas as gpd
    from shapely.geometry import Point
except ImportError:
    pytest.skip("geopandas and shapely are required for plotting tests", allow_module_level=True)

from tests.helpers.discovery import find_rscript

ROOT = Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('language', ['R', 'python'])
@pytest.mark.parametrize('backdrop', ['available', 'missing', 'unreadable', 'existing_points'])
@pytest.mark.parametrize('point_count', [1, 2])
def test_reused_grid_renders(language, backdrop, point_count, tmp_path):
    data = tmp_path / 'results.csv'
    points = pd.DataFrame({'point_id':['00000001', '00000002'],
                           'latitude':[30., 30.1], 'longitude':[-85., -85.1],
                           'treatment':[4, 4], 'final_grain_kg_ha':[1200., 1400.]}).iloc[:point_count]
    points.to_csv(data,index=False)
    boundary = tmp_path / 'boundary.geojson'
    if backdrop in ('available', 'existing_points'):
        gpd.GeoDataFrame({'NAME':['keep','exclude']},geometry=[Point(-85,30),Point(0,0)],crs=4326).to_file(boundary,driver='GeoJSON')
    elif backdrop == 'unreadable': boundary.write_text('invalid geometry file')
    plot = tmp_path / 'map.png'
    env=dict(RUN_DSSAT_EXECUTION=True,FINAL_RESULTS_PATH=str(data),FINAL_OUTPUT_DIR=str(tmp_path),
             FINAL_PLOT_PATH=str(plot),DSSAT_RUN_NAME='test',boundary_sf=None,
             USE_EXISTING_POINT_SHAPEFILE=backdrop=='existing_points',SHAPEFILE_DIR=str(tmp_path),
             BOUNDARY_SHAPEFILE_NAME=boundary.name,ENABLE_BOUNDARY_FILTER=True,
             BOUNDARY_FILTER_COLUMN='NAME',BOUNDARY_FILTER_VALUE=['keep'],
             WEATHER_SOURCE='TEST',WEATHER_START_YEAR=1984,WEATHER_END_YEAR=2025)
    if language == 'python':
        matplotlib = pytest.importorskip('matplotlib')
        matplotlib.use('Agg')
        tree = ast.parse((ROOT / 'dssat_main_pipeline.py').read_text(encoding="utf-8"))
        block = max((n for n in ast.walk(tree) if isinstance(n, ast.If) and 'STEP 4: VISUALIZING RESULTS' in ast.unparse(n)), key=lambda n: n.lineno)
        env.update(pd=pd, gpd=gpd, os=__import__('os'), gridfile=points)
        exec(compile(ast.Module(body=[block], type_ignores=[]), '<plotting>', 'exec'), env)
        if point_count > 1:
            assert (env['plot_boundary'] is not None) == (backdrop == 'available')
            if backdrop == 'available': assert len(env['plot_boundary']) == 1
    else:
        import json
        rscript = find_rscript()
        if not rscript:
            pytest.skip('Rscript unavailable')
        probe = subprocess.run(
            [rscript, '--vanilla', '-e',
             'quit(status=if(all(vapply(c("readr","dplyr","ggplot2","sf"), requireNamespace, logical(1), quietly=TRUE))) 0 else 1)'],
            check=False,
        )
        if probe.returncode != 0:
            pytest.skip("R plotting packages (readr, dplyr, ggplot2, sf) are not installed")
        def literal(x):
            if x is None: return 'NULL'
            if isinstance(x, bool): return 'TRUE' if x else 'FALSE'
            if isinstance(x, list): return 'c(' + ','.join(map(literal, x)) + ')'
            return json.dumps(x)
        setup = '\n'.join(k + ' <- ' + literal(v) for k, v in env.items()) + '\n'
        setup += 'gridfile <- read.csv(FINAL_RESULTS_PATH)\n'
        block = (ROOT / 'dssat_main_pipeline.R').read_text(encoding="utf-8").split('# STEP 4: VISUALIZE RESULTS', 1)[1]
        script = tmp_path / 'render.R'
        check = ('\nstopifnot(is.null(boundary_sf_4326) == ' + literal(backdrop != 'available') + ')\n'
                 if point_count > 1 else '')
        script.write_text(setup + block + check, encoding='utf-8')
        completed = subprocess.run([rscript, '--vanilla', str(script)], capture_output=True, text=True, timeout=60)
        assert completed.returncode == 0, completed.stderr
        plot = tmp_path / 'map_treatment4.png'
    if point_count == 1:
        assert not plot.exists()
    else:
        assert plot.exists() and plot.stat().st_size > 1000
