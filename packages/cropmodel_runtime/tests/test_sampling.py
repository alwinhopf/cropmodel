import json
import os
from pathlib import Path
import subprocess
import sys
import numpy as np
import pytest
import geopandas as gpd
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point, box
from cropmodel_runtime.sampling import build_sampling_grid, select_cropland_samples, sampling_grid_identity
from cropmodel_data import find_rscript


def _sampling_rscript(tmp_path):
    def unavailable(reason):
        if os.environ.get('CROPMODEL_REQUIRE_R_PARITY') == '1':
            pytest.fail(reason)
        pytest.skip(reason)

    rscript = find_rscript()
    if not rscript:
        unavailable('R sampling parity requires Rscript')
    probe = tmp_path / 'sampling-requirements.R'
    probe.write_text('''packages <- c("sf", "terra", "jsonlite")
missing <- packages[!vapply(packages, requireNamespace, logical(1), quietly=TRUE)]
if (length(missing)) {
  cat("R sampling dependencies unavailable:", paste(missing, collapse=", "))
  quit(status=42L)
}
''', encoding='utf-8')
    result = subprocess.run([rscript, '--vanilla', str(probe)],
                            capture_output=True, text=True, timeout=60)
    if result.returncode == 42:
        unavailable(result.stdout.strip())
    assert result.returncode == 0, 'R sampling dependency probe failed: ' + result.stdout + result.stderr
    return rscript


@pytest.mark.parametrize('required', [False, True])
@pytest.mark.parametrize('availability', ['no_r', 'missing_packages', 'ready', 'probe_error'])
def test_sampling_r_dependency_policy(tmp_path, monkeypatch, required, availability):
    monkeypatch.setenv('CROPMODEL_REQUIRE_R_PARITY', '1' if required else '0')
    executable = str(tmp_path / 'Rscript.exe')
    monkeypatch.setattr(sys.modules[__name__], 'find_rscript',
                        lambda: None if availability == 'no_r' else executable)
    code = {'missing_packages': 42, 'probe_error': 1}.get(availability, 0)
    result = subprocess.CompletedProcess([], code,
        stdout='R sampling dependencies unavailable: sf' if code == 42 else '',
        stderr='unexpected startup failure' if code == 1 else '')
    monkeypatch.setattr(subprocess, 'run', lambda *args, **kwargs: result)
    if availability == 'ready':
        assert _sampling_rscript(tmp_path) == executable
    elif availability == 'probe_error':
        with pytest.raises(AssertionError, match='dependency probe failed'):
            _sampling_rscript(tmp_path)
    else:
        expected = pytest.fail.Exception if required else pytest.skip.Exception
        with pytest.raises(expected, match='R sampling'):
            _sampling_rscript(tmp_path)


@pytest.fixture
def landscape(tmp_path):
    # Two separated agricultural zones and one unknown pixel; anchor is noncrop.
    data=np.zeros((10,10),dtype='uint8');data[:,0:3]=82;data[6:,7:]=82;data[0,0]=255
    raster=tmp_path/'mask.tif'
    with rasterio.open(raster,'w',driver='GTiff',height=10,width=10,count=1,dtype='uint8',
                       crs='EPSG:5070',transform=from_origin(0,1000,100,100),nodata=255) as f:f.write(data,1)
    points=gpd.GeoDataFrame({'ID':['00000001']},geometry=[Point(500,500)],crs=5070)
    boundary=gpd.GeoDataFrame(geometry=[box(0,0,1000,1000)],crs=5070)
    return raster,points,boundary


def test_strategies_conserve_area_and_cell_geometry(landscape,tmp_path):
    raster,points,boundary=landscape
    from cropmodel_runtime.sampling import STRATEGIES
    for strategy in STRATEGIES:
        out,cells=build_sampling_grid(points,raster,1000,[82],strategy=strategy,boundary=boundary,
                                     output_path=tmp_path/(strategy+'.shp'))
        assert out.crop_ha.sum()==pytest.approx(41)
        assert cells.cell_crop.sum()==pytest.approx(41)
        assert cells.known_frac.iloc[0]==pytest.approx(.99)
        assert cells.geometry.iloc[0].equals(boundary.geometry.iloc[0])
        assert out.ID.str.len().eq(8).all() and out.ID.is_unique
        assert out.cell_id.eq('00000001').all()
        assert out.sample_n.eq(len(out)).all()
        if strategy=='grid_anchor': assert out.geometry.iloc[0].equals(points.geometry.iloc[0])
        else:
            with rasterio.open(raster) as f:
                assert all(v[0]==82 for v in f.sample([(p.x,p.y) for p in out.geometry]))
        support=gpd.read_file(tmp_path/(strategy+'.cells.gpkg'),layer='sample_support')
        assert support.geometry.union_all().area==pytest.approx(1000000)
        assert sum(support.area)==pytest.approx(1000000)
        for _,row in out.iterrows():
            assert support.loc[support.point_id==row.ID].geometry.iloc[0].covers(row.geometry)


def test_clipped_cells_and_threshold_report(landscape,tmp_path):
    raster,points,boundary=landscape
    boundary.geometry=[box(0,0,800,1000)]
    out,cells=build_sampling_grid(points,raster,1000,[82],strategy='cropland_stratified',boundary=boundary)
    assert cells.cell_ha.sum()==pytest.approx(80)
    assert out.crop_ha.sum()==pytest.approx(33)
    assert all(boundary.geometry.iloc[0].covers(p) for p in out.geometry)
    with pytest.raises(ValueError,match='retained no cells'):
        build_sampling_grid(points,raster,1000,[82],boundary=boundary,min_fraction=.9)


def test_selection_is_input_order_independent():
    xy=np.array([[x,y] for x in range(9) for y in range(7)])
    for strategy in ('nearest_cropland','cropland_centroid_snap','cropland_stratified'):
        a=select_cropland_samples(xy,[0,0],strategy,5)
        b=select_cropland_samples(xy[::-1],[0,0],strategy,5)
        assert [(tuple(xy[i]),w) for i,w in a]==[(tuple(xy[::-1][i]),w) for i,w in b]
        assert sum(w for i,w in a)==pytest.approx(1)


def test_native_r_grid_parity(landscape,tmp_path):
    r=_sampling_rscript(tmp_path)
    raster,points,boundary=landscape
    points.to_file(tmp_path/'points.gpkg');boundary.to_file(tmp_path/'boundary.gpkg')
    source=Path(__file__).resolve().parents[1]/'R/cropmodelruntime/R/sampling.R'
    script=tmp_path/'parity.R'
    script.write_text('''args<-commandArgs(TRUE)
source(file.path(dirname(args[1]),"cell_geometry.R"));source(args[1]);library(sf)
p<-st_read(file.path(args[2],"points.gpkg"),quiet=TRUE); b<-st_read(file.path(args[2],"boundary.gpkg"),quiet=TRUE)
for(method in c("grid_anchor","nearest_cropland","cropland_centroid_snap","cropland_stratified")) {
 out<-build_sampling_grid(p,file.path(args[2],"mask.tif"),1000,c(82),strategy=method,boundary=b,
   output_path=file.path(args[2],paste0("r-",method,".shp")))$points
 write.csv(cbind(st_drop_geometry(out),st_coordinates(out)),file.path(args[2],paste0(method,".csv")),row.names=FALSE)
}
''')
    result=subprocess.run([r,'--vanilla',str(script),str(source),str(tmp_path)],capture_output=True,text=True)
    assert result.returncode==0,result.stdout+result.stderr
    import pandas as pd
    for strategy in ('grid_anchor','nearest_cropland','cropland_centroid_snap','cropland_stratified'):
        out,_=build_sampling_grid(points,raster,1000,[82],strategy=strategy,boundary=boundary)
        other=pd.read_csv(tmp_path/(strategy+'.csv'),dtype={'ID':str,'cell_id':str})
        assert list(out.ID)==list(other.ID)
        np.testing.assert_allclose(out[['crop_ha','cell_crop','orig_lon','orig_lat','LONG','LAT']],other[['crop_ha','cell_crop','orig_lon','orig_lat','LONG','LAT']],atol=1e-8)
        np.testing.assert_allclose([[p.x,p.y] for p in out.geometry],other[['X','Y']],atol=1e-7)


def test_content_identity_changes_when_mask_or_geometry_changes(landscape,tmp_path):
    raster,points,boundary=landscape
    boundary.to_file(tmp_path/'boundary.shp')
    cfg=dict(sampling_strategy='grid_anchor',cropland_raster_file=str(raster),shapefile_dir=str(tmp_path),boundary_shapefile_name='boundary.shp')
    key=sampling_grid_identity(cfg,tmp_path)
    assert key!=sampling_grid_identity(dict(cfg,sampling_mask_year=2023),tmp_path)
    assert key!=sampling_grid_identity(dict(cfg,master_grid_phase_row=1),tmp_path)
    with rasterio.open(raster,'r+') as f:
        d=f.read(1);d[1,1]=0;f.write(d,1)
    assert key!=sampling_grid_identity(cfg,tmp_path)


def test_nonnested_cells_require_intersection_weights():
    from cropmodel_runtime.cell_geometry import audit_cells,cell_intersections
    left=gpd.GeoDataFrame({'cell_id':['a','b']},geometry=[box(0,0,100,100),box(100,0,200,100)],crs=5070)
    right=gpd.GeoDataFrame({'cell_id':['c','d']},geometry=[box(0,0,150,100),box(150,0,200,100)],crs=5070)
    overlaps=cell_intersections(left,right)
    assert sorted(overlaps.intersection_ha)==[0.5,0.5,1.0]
    assert audit_cells(left,right)['uncovered_domain_ha']==0
    shifted=left.copy();shifted.geometry=shifted.geometry.translate(xoff=50)
    assert audit_cells(shifted,right)['uncovered_domain_ha']==0.5
