"""Boundary coverage is independent of cell clipping and point relocation."""
import json
import os
from pathlib import Path
import subprocess
import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import Polygon, box
from shapely.ops import unary_union
from cropmodel_runtime import create_grid_points, create_master_grid_points, derive_nested_grid_points, grid_boundary_key
from cropmodel_data.discovery import find_rscript


def boundary(geometry=None):
    return gpd.GeoDataFrame({'NAME':['test']},geometry=[box(10,10,160,160) if geometry is None else geometry],crs=5070)


def footprints(points,width,domain):
    metric=points.to_crs(5070)
    return [box(round(p.x,6)-width/2,round(p.y,6)-width/2,
                round(p.x,6)+width/2,round(p.y,6)+width/2).intersection(domain) for p in metric.geometry]


@pytest.mark.parametrize('geometry',[
    box(10,10,160,160),box(49,1,51,249),
    Polygon([(0,0),(250,0),(250,250),(0,250)],holes=[[(50,50),(200,50),(200,200),(50,200)]]),
    unary_union([box(-210,-210,-160,-160),box(150,150,210,210)])])
def test_intersection_covers_slivers_holes_islands_without_overlap(tmp_path,geometry):
    b=boundary(geometry)
    p=create_master_grid_points(b,100,tmp_path/'grid.gpkg',grid_crs='EPSG:5070',grid_boundary_selection='cell_intersection')
    cells=footprints(p,100,geometry)
    union=unary_union(cells)
    assert geometry.difference(union).area < 1e-7
    assert sum(c.area for c in cells)-union.area < 1e-7
    assert all(c.area>0 for c in cells)
    assert p.ID.is_unique
    assert p.BND_MODE.eq('cell_intersection').all()


def test_zero_area_touch_excluded_and_default_preserved(tmp_path):
    b=boundary(box(50,50,150,150))
    old=create_master_grid_points(b,100,tmp_path/'old.gpkg',grid_crs='EPSG:5070')
    explicit=create_master_grid_points(b,100,tmp_path/'explicit.gpkg',grid_crs='EPSG:5070',grid_boundary_selection='centre_inside')
    new=create_master_grid_points(b,100,tmp_path/'new.gpkg',grid_crs='EPSG:5070',grid_boundary_selection='cell_intersection')
    assert len(new)==len(old)==1
    assert old.equals(explicit)
    assert 'BND_MODE' not in old
    independent=create_grid_points(boundary(),100,tmp_path/'ind.gpkg',grid_crs='EPSG:5070',grid_boundary_selection='cell_intersection')
    assert len(independent)==9


def test_nested_targets_retain_identity_and_full_support(tmp_path):
    b=boundary(box(10,10,1010,1010))
    m=create_master_grid_points(b,100,tmp_path/'m.gpkg',grid_crs='EPSG:5070',
        grid_boundary_selection='cell_intersection',coverage_spacing_m=400)
    for width,phase in [(100,0),(200,0),(400,0),(400,1)]:
        p=derive_nested_grid_points(m,width,tmp_path/f'd{width}_{phase}.gpkg',phase_row=phase,phase_col=phase,
            grid_boundary_selection='cell_intersection',boundary_shape=b)
        assert set(p.ID)<=set(m.ID)
        assert set(p.MROW%int(width/100))=={phase%int(width/100)}
        assert b.geometry.iloc[0].difference(unary_union(footprints(p,width,b.geometry.iloc[0]))).area < 1e-7
    with pytest.raises(ValueError,match='coverage'):
        derive_nested_grid_points(m,800,tmp_path/'bad.gpkg',grid_boundary_selection='cell_intersection',boundary_shape=b)
    with pytest.raises(ValueError,match='boundary_shape'):
        derive_nested_grid_points(m,200,tmp_path/'bad.gpkg',grid_boundary_selection='cell_intersection')
    with pytest.raises(ValueError,match='Intersection masters'):
        derive_nested_grid_points(m,200,tmp_path/'bad.gpkg')
    old=create_master_grid_points(b,100,tmp_path/'old.gpkg',grid_crs='EPSG:5070')
    with pytest.raises(ValueError,match='Regenerate'):
        derive_nested_grid_points(old,200,tmp_path/'bad.gpkg',grid_boundary_selection='cell_intersection',boundary_shape=b)


@pytest.mark.parametrize('kwargs,match',[
    ({'grid_boundary_selection':'typo'},'grid_boundary_selection'),
    ({'grid_boundary_selection':'cell_intersection','coverage_spacing_m':50},'coverage'),
    ({'grid_boundary_selection':'cell_intersection','coverage_spacing_m':float('nan')},'coverage'),
    ({'grid_boundary_selection':'cell_intersection','grid_crs':'EPSG:4326'},'projected'),
    ({'grid_boundary_selection':'cell_intersection','grid_crs':'EPSG:2263'},'metres')])
def test_invalid_boundary_settings_fail_before_writing(tmp_path,kwargs,match):
    with pytest.raises(ValueError,match=match):
        create_master_grid_points(boundary(),100,tmp_path/'bad.gpkg',**kwargs)
    assert not (tmp_path/'bad.gpkg').exists()


def test_cell_inclusion_and_cropland_clipping_are_separate(tmp_path):
    import rasterio
    from rasterio.transform import from_origin
    from cropmodel_runtime import build_sampling_grid
    b=boundary()
    p=create_master_grid_points(b,100,tmp_path/'grid.gpkg',grid_crs='EPSG:5070',grid_boundary_selection='cell_intersection')
    raster=tmp_path/'crop.tif'
    with rasterio.open(raster,'w',driver='GTiff',height=30,width=30,count=1,dtype='uint8',crs=5070,
                       transform=from_origin(-50,250,10,10),nodata=255) as f:
        f.write(np.full((30,30),82,dtype='uint8'),1)
    clipped,_=build_sampling_grid(p,raster,100,[82],boundary=b,clip_to_boundary=True)
    full,_=build_sampling_grid(p,raster,100,[82],boundary=b,clip_to_boundary=False)
    assert len(clipped)==len(full)==9
    assert clipped.weight_ha.sum()==pytest.approx(2.25,abs=1e-6)
    assert full.weight_ha.sum()==pytest.approx(9,abs=1e-6)
    with pytest.raises(ValueError,match='CRS must match'):
        build_sampling_grid(p,raster,100,[82],boundary=b,cell_crs='EPSG:6933')


def test_boundary_cache_identity_and_native_parity(tmp_path):
    b=boundary();b.to_file(tmp_path/'boundary.shp')
    cfg=dict(grid_boundary_selection='cell_intersection',grid_spacing_meters=100,
             master_grid_coverage_spacing_m=400,shapefile_dir=str(tmp_path),boundary_shapefile_name='boundary.shp',
             master_grid_crs='EPSG:5070',use_master_grid=True,master_grid_spacing_meters=100,
             master_grid_origin_x=1000000.125)
    (tmp_path/'mask.tif').write_bytes(b'mask content identity fixture')
    cfg['cropland_raster_file']=str(tmp_path/'mask.tif')
    from cropmodel_runtime.sampling import sampling_grid_identity
    default_id=sampling_grid_identity(dict(cfg,grid_boundary_selection='centre_inside'),tmp_path)
    assert sampling_grid_identity({k:v for k,v in cfg.items() if k!='grid_boundary_selection'},tmp_path)==default_id
    sampling_id=sampling_grid_identity(cfg,tmp_path)
    assert sampling_id!=default_id
    key=grid_boundary_key(cfg,tmp_path)
    assert grid_boundary_key(dict(cfg,master_grid_origin_x=1000000.375),tmp_path)!=key
    assert grid_boundary_key(dict(cfg,state_name_filter=['a,b','c']),tmp_path)!=grid_boundary_key(dict(cfg,state_name_filter=['a','b,c']),tmp_path)
    assert key.startswith('bi')
    assert grid_boundary_key(dict(cfg,grid_boundary_selection='centre_inside'),tmp_path)==''
    for name,value in [('master_grid_coverage_spacing_m',500),('master_grid_crs','EPSG:6933'),
                       ('master_grid_phase_col',1),('master_grid_origin_x',1),('state_name_filter',['another'])]:
        assert grid_boundary_key(dict(cfg,**{name:value}),tmp_path)!=key
    r=find_rscript()
    if not r:
        if os.environ.get('CROPMODEL_REQUIRE_R_PARITY')=='1':pytest.fail('Rscript required')
        pytest.skip('Native R unavailable')
    probe = tmp_path / 'boundary-requirements.R'
    probe.write_text('''packages <- c("sf", "dplyr", "jsonlite", "digest")
missing <- packages[!vapply(packages, requireNamespace, logical(1), quietly=TRUE)]
if (length(missing)) {
  cat("R boundary dependencies unavailable:", paste(missing, collapse=", "))
  quit(status=42L)
}
''', encoding='utf-8')
    probe_res = subprocess.run([r, '--vanilla', str(probe)], capture_output=True, text=True, timeout=30)
    if probe_res.returncode == 42:
        if os.environ.get('CROPMODEL_REQUIRE_R_PARITY') == '1':
            pytest.fail(probe_res.stdout.strip())
        pytest.skip(probe_res.stdout.strip())
    assert probe_res.returncode == 0, probe_res.stdout + probe_res.stderr
    package=Path(__file__).resolve().parents[1]
    config=tmp_path/'config.json';config.write_text(json.dumps(cfg))
    script=tmp_path/'native.R'
    script.write_text('''a<-commandArgs(TRUE)
library(sf);library(dplyr);library(jsonlite);library(digest)
source(file.path(a[1],"R/cropmodelruntime/R/engine.R"))
source(file.path(a[1],"R/cropmodelruntime/R/grid_boundary.R"))
source(file.path(a[1],"R/cropmodelruntime/R/sampling.R"))
b<-st_read(file.path(a[2],"boundary.shp"),quiet=TRUE)
cfg<-fromJSON(file.path(a[2],"config.json"))
m<-create_master_grid_points(b,100,file.path(a[2],"r_master.gpkg"),grid_crs="EPSG:5070",origin_x=cfg$master_grid_origin_x,grid_boundary_selection="cell_intersection",coverage_spacing_m=400)
d<-derive_nested_grid_points(m,200,file.path(a[2],"r_derived.gpkg"),grid_boundary_selection="cell_intersection",boundary_shape=b)
write_json(list(key=grid_boundary_key(cfg,a[2]),sampling_key=sampling_grid_identity(cfg,a[2]),rows=d$MROW,cols=d$MCOL,ids=d$ID),file.path(a[2],"native.json"),auto_unbox=TRUE)
''')
    result=subprocess.run([r,'--vanilla',str(script),str(package),str(tmp_path)],capture_output=True,text=True,timeout=600)
    assert result.returncode==0,result.stdout+result.stderr
    native=json.loads((tmp_path/'native.json').read_text())
    assert native['key']==key
    assert native['sampling_key']==sampling_id
    m=create_master_grid_points(b,100,tmp_path/'py_master.gpkg',grid_crs='EPSG:5070',origin_x=cfg['master_grid_origin_x'],grid_boundary_selection='cell_intersection',coverage_spacing_m=400)
    d=derive_nested_grid_points(m,200,tmp_path/'py_derived.gpkg',grid_boundary_selection='cell_intersection',boundary_shape=b)
    assert np.atleast_1d(native['rows']).tolist()==d.MROW.tolist()
    assert np.atleast_1d(native['cols']).tolist()==d.MCOL.tolist()
    assert np.atleast_1d(native['ids']).tolist()==d.ID.tolist()
    changed=tmp_path/'boundary.dbf';changed.write_bytes(changed.read_bytes()+b'changed')
    assert grid_boundary_key(cfg,tmp_path)!=key
