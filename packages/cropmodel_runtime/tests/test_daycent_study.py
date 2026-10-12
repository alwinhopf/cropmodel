import json
import sys
import pandas as pd
from cropmodel_runtime import run_daycent_study, execute_daycent_manifest


def make_study(tmp_path):
    template=tmp_path/'native';template.mkdir()
    lines=[f'0 {name}({i})' for i in range(1,13) for name in ('TMN2M','TMX2M','PRECIP')]
    (template/'site.100').write_text('\n'.join(lines+['0 SITLAT','0 SITLNG']))
    (template/'sitepar.in').write_text('0 / usexdrvrs\n')
    (template/'experiment.sch').write_text('fixture')
    weather=tmp_path/'weather.csv'
    pd.DataFrame({'date':pd.date_range('2000-01-01','2000-12-31'),'tmax_c':20,'tmin_c':10,'rain_mm':1}).to_csv(weather,index=False)
    soil=tmp_path/'soil.csv'
    pd.DataFrame({'top_mm':[0],'bottom_mm':[20],'bulk_density_g_cm3':[1.2],'dul':[.3],'ll15':[.1],
        'evaporation_fraction':[1],'root_fraction':[1],'sand_fraction':[.4],'clay_fraction':[.2],
        'organic_matter_fraction':[.02],'minimum_water_adjustment':[.01],'ksat_cm_s':[.001],'ph':[6.5]}).to_csv(soil,index=False)
    fixture=tmp_path/'simulator.py'
    fixture.write_text("from pathlib import Path\nPath('simulation.bin').write_bytes(b'new')\nPath('harvest.csv').write_text('time,dayofyr,cgrain\\n2000.5,180,10\\n')\nprint('Execution success.')\n")
    return dict(output_dir=str(tmp_path/'study'),template_dir=str(template),executable=sys.executable,
        command_args=[str(fixture)],site_file='site.100',entrypoint='experiment.sch',
        points=[dict(site_id='a',latitude=40,longitude=-82),dict(site_id='b',latitude=41,longitude=-83)],
        weather={'format':'csv','path':str(weather)},soil={'format':'csv','path':str(soil)},
        mappings=[dict(kind='event',variable='grain',table='harvest.csv',column='cgrain',unit='g C/m2',date_column='date',cycle_column='year')],
        options={'continuous':True},workers=1,prepare_only=True)


def test_grid_preparation_manifest_execution_and_geo_outputs(tmp_path):
    cfg=make_study(tmp_path)
    prepared=run_daycent_study(cfg)
    assert prepared['prepared']==2 and not prepared['failures']
    result=execute_daycent_manifest(prepared['manifest'])
    assert result['successful']==2 and result['records']==2 and result['maps']==1
    directory=tmp_path/'study'/'results'
    data=json.loads((directory/'sites.geojson').read_text())
    assert data['features'][0]['geometry']['coordinates']==[-82,40]
    assert len(pd.read_csv(directory/'records.csv'))==2
    assert execute_daycent_manifest(prepared['manifest'])['successful']==2


def test_missing_cell_inputs_are_reported_not_substituted(tmp_path):
    cfg=make_study(tmp_path);cfg['weather']['path']=str(tmp_path/'absent.csv')
    prepared=run_daycent_study(cfg)
    assert prepared['prepared']==0 and len(prepared['failures'])==2
    result=execute_daycent_manifest(prepared['manifest'])
    assert result['failed']==2 and result['successful']==0


def test_boundary_grid_and_dated_cropland_mask(tmp_path):
    import numpy as np
    import pytest
    import rasterio
    from rasterio.transform import from_origin
    from cropmodel_runtime.daycent_study import _points
    boundary = tmp_path / 'boundary.geojson'
    boundary.write_text(json.dumps({'type': 'FeatureCollection', 'features': [
        {'type': 'Feature', 'properties': {}, 'geometry': {'type': 'Polygon',
         'coordinates': [[[0, 0], [.02, 0], [.02, .02], [0, .02], [0, 0]]]}}]}))
    cfg = {'boundary_file': str(boundary), 'spacing_m': 1000, 'grid_crs': 'EPSG:3857'}
    assert len(_points(cfg, tmp_path)) == 4
    mask = tmp_path / 'mask.tif'
    with rasterio.open(mask, 'w', driver='GTiff', width=2, height=2, count=1,
                       dtype='uint8', crs='EPSG:4326', transform=from_origin(0,.02,.01,.01)) as dst:
        dst.write(np.array([[1, 0], [0, 0]], dtype='uint8'), 1)
    cfg.update(mask_file=str(mask), mask_classes=[1])
    with pytest.raises(ValueError, match='source year'):
        _points(cfg, tmp_path)
    cfg['mask_year'] = 2020
    assert len(_points(cfg, tmp_path)) == 1
