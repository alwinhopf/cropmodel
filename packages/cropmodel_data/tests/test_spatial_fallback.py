"""Offline scientific contract: radius, land classes, one location, complete input."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python'))
import numpy as np
import pandas as pd
import geopandas as gpd
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point
from pyproj import Transformer, Geod
import pytest
from cropmodel_data.spatial_fallback import (
    nearest_land_candidates, spatial_fallback_provider, provider_outcomes,
    record_provider_outcome,
)
from cropmodel_data.soil_polaris import _format_dssat_sol_file
from cropmodel_data.soil_validation import soil_file_issue


@pytest.fixture
def mask(tmp_path):
    x,y=Transformer.from_crs(4326,5070,always_xy=True).transform(-85,32)
    path=tmp_path/'land.tif'
    # Original pixel is water. Adjacent cells are valid cropland, then forest.
    values=np.array([[0,0,0,0,0],[0,82,0,82,0],[0,82,0,82,0],
                     [0,0,41,0,0],[0,0,0,0,0]],dtype='uint8')
    with rasterio.open(path,'w',driver='GTiff',width=5,height=5,count=1,dtype='uint8',
                       crs=5070,transform=from_origin(x-625,y+625,250,250),nodata=255) as dst:
        dst.write(values,1)
    return path


def profile(pid='00000001',lon=-85,lat=32):
    return pd.DataFrame([dict(ID=pid,longitude=lon,latitude=lat,depth_bottom=bottom,
        depth_center=centre,clay=20.,silt=30.,bd=1.3,SLLL=.1,SDUL=.25,SSAT=.45,
        SSKS=1.,oc_pct=1.,ph=6.) for bottom,centre in
        [(5,2.5),(15,10),(30,22.5),(60,45),(100,80),(200,150)]])


def test_land_candidates_bound_distance_and_class(mask):
    candidates=nearest_land_candidates(-85,32,mask,[82],500)
    assert len(candidates)==4
    distances=[p[2] for p in candidates]
    assert distances==sorted(distances) and max(distances)<=500
    assert nearest_land_candidates(-85,32,mask,[82],100)==[]
    assert nearest_land_candidates(-85,32,mask,[82],500,cell_size_m=200)==[]
    assert len(nearest_land_candidates(-85,32,mask,[82],500,max_candidates=1))==1


@pytest.mark.parametrize("null_error", [False, True])
def test_fallback_complete_profile_same_location_original_id_and_mapping(mask,tmp_path,null_error):
    grid=gpd.GeoDataFrame({'pid':['00000001'],'LONG':[-85.],'LAT':[32.]},geometry=[Point(-85,32)],crs=4326)
    calls=[]
    def processor(grid_points, output_dir_csv, output_dir_individual, n_cores, id_col,lat_col,long_col):
        row=grid_points.iloc[0]; calls.append((row.geometry.x,row.geometry.y))
        if len(calls)<=2: # Original missing; nearest land candidate also missing.
            if null_error:
                raise RuntimeError("No usable soil data for any point (all coordinates returned null). Check coordinates or try SOILGRIDS_10K / SSURGO.")
            return
        _format_dssat_sol_file(profile(row[id_col],row.geometry.x,row.geometry.y),output_dir_individual)
        pd.DataFrame({'ID':[row[id_col]],'SOIL_ID':[row[id_col]]}).to_csv(output_dir_csv,index=False)
    output=tmp_path/'soils'; output.mkdir()
    mapping=tmp_path/'mapping.csv'
    pd.DataFrame({'ID':['00000002'],'SOIL_ID':['00000002']}).to_csv(mapping,index=False)
    wrapped=spatial_fallback_provider(processor,dict(enabled=True,land_mask=str(mask),land_values=[82],
        max_distance_m=500,log_file=str(tmp_path/'sampling.log')))
    wrapped(grid,str(mapping),str(output),1,'pid','LAT','LONG')
    assert soil_file_issue(output/'00000001.SOL') is None
    assert len(calls)==3 and grid.geometry.iloc[0]==Point(-85,32)
    assert set(pd.read_csv(mapping,dtype=str).ID)=={'00000001','00000002'}
    assert 'sampling fallback' in (tmp_path/'sampling.log').read_text()
    assert not list(output.glob('.fallback-*'))


def test_valid_cache_and_disabled_option_do_not_relocate(mask,tmp_path):
    grid=gpd.GeoDataFrame({'ID':['00000001']},geometry=[Point(-85,32)],crs=4326)
    _format_dssat_sol_file(profile(),str(tmp_path))
    before=(tmp_path/'00000001.SOL').read_bytes(); calls=[]
    def provider(gridfile,output_sol_dir,id_col): calls.append(len(gridfile));return 123
    wrapped=spatial_fallback_provider(provider,dict(enabled=True,land_mask=str(mask),land_values=[82]))
    assert wrapped(grid,str(tmp_path),'ID')==123 and calls==[1]
    assert (tmp_path/'00000001.SOL').read_bytes()==before
    assert spatial_fallback_provider(provider,{'enabled':False})(grid,str(tmp_path),'ID')==123


def test_connection_failure_does_not_trigger_spatial_substitution(mask,tmp_path):
    grid=gpd.GeoDataFrame({'ID':['00000001']},geometry=[Point(-85,32)],crs=4326)
    calls=[]
    def provider(gridfile,output_sol_dir,id_col):
        calls.append(1)
        record_provider_outcome(output_sol_dir,'00000001','retryable','network timeout')
    wrapped=spatial_fallback_provider(provider,dict(enabled=True,land_mask=str(mask),land_values=[82]))
    wrapped(grid,str(tmp_path),'ID')
    assert len(calls)==1 and provider_outcomes(tmp_path)['00000001']['status']=='retryable'


def test_polaris_missing_or_duplicate_depth_never_published(tmp_path):
    for bad in [profile().iloc[:-1],pd.concat([profile().iloc[:-1],profile().iloc[[0]]])]:
        with pytest.raises(ValueError,match='Incomplete POLARIS'):
            _format_dssat_sol_file(bad,str(tmp_path))
    assert not list(tmp_path.glob('*.SOL'))


def test_polaris_legacy_truncated_cache_rejected(tmp_path):
    _format_dssat_sol_file(profile(),str(tmp_path))
    path=tmp_path/'00000001.SOL'
    lines=[line for line in path.read_text().splitlines() if not line.strip().startswith('200 ')]
    path.write_text('\n'.join(lines)+'\n')
    assert 'Incomplete POLARIS' in soil_file_issue(path)


def test_swallowed_transport_log_does_not_trigger_fallback(mask,tmp_path):
    grid=gpd.GeoDataFrame({'ID':['00000001']},geometry=[Point(-85,32)],crs=4326)
    calls=[]
    def provider(gridfile,output_sol_dir,id_col):
        calls.append(1)
        Path(output_sol_dir,'errors.log').write_text('Raster connection timed out')
    spatial_fallback_provider(provider,dict(enabled=True,land_mask=str(mask),land_values=[82]))(grid,str(tmp_path),'ID')
    assert len(calls)==1


def test_fallback_requires_explicit_land_mask(tmp_path):
    def provider(gridfile,output_sol_dir,id_col): raise AssertionError('must validate first')
    with pytest.raises(ValueError,match='explicit land mask'):
        spatial_fallback_provider(provider,{'enabled':True})(pd.DataFrame(),str(tmp_path),'ID')


def test_weather_uses_one_candidate_for_whole_period(mask,tmp_path):
    grid=gpd.GeoDataFrame({'ID':['00000001'],'LONG':[-85.],'LAT':[32.]},geometry=[Point(-85,32)],crs=4326)
    calls=[]
    def weather(shapefile,start_year,end_year,output_dir,id_col,lat_col,lon_col,n_cores,log_file):
        row=shapefile.iloc[0];calls.append((row.LONG,row.LAT))
        if len(calls)==1:
            record_provider_outcome(output_dir,row[id_col],'no_data','fully masked pixel')
            return
        from cropmodel_data.weather_format import format_wth_value
        days=[]
        for day in range(1,366):
            days.append(f'2021{day:03d}'+''.join(format_wth_value(v,1) for v in [20.,25.,15.,0.,10.,70.,-99.]))
        Path(output_dir).mkdir(exist_ok=True)
        Path(output_dir,f'{row[id_col]}.WTH').write_text(
            '$WEATHER DATA: fixture\n@ INSI LAT LONG ELEV TAV AMP REFHT WNDHT\n'
            f' TEST {row.LAT:.6f} {row.LONG:.6f} -99 20 5 -99 -99\n'
            '@ DATE SRAD TMAX TMIN RAIN TDEW RH2M WIND\n'+'\n'.join(days)+'\n')
    wrapped=spatial_fallback_provider(weather,dict(enabled=True,land_mask=str(mask),land_values=[82]))
    wrapped(grid,2021,2021,str(tmp_path/'weather'),'ID','LAT','LONG',1,str(tmp_path/'errors.log'))
    from cropmodel_data.weather_validation import is_wth_valid
    assert is_wth_valid(tmp_path/'weather/00000001.WTH',start_year=2021,end_year=2021,
                        required_columns=['SRAD','TMAX','TMIN','RAIN'])
    assert len(calls)==2 and calls[0]!=calls[1]


def test_gridmet_subsets_before_materializing_and_preserves_slots(monkeypatch):
    import xarray as xr
    from cropmodel_data.weather_gridmet import _gridmet_extract_requested
    data=np.arange(3*4*5).reshape(3,4,5)
    ds=xr.Dataset({'tmmn':(('lon','time','lat'),data.transpose(2,0,1))},coords={'time':range(3),'lat':range(4),'lon':range(5)})
    original=xr.DataArray.values
    loads=[]
    def checked(array):
        loads.append(array.shape)
        assert array.ndim < 3, 'whole annual spatial array was materialized'
        return original.fget(array)
    monkeypatch.setattr(xr.DataArray,'values',property(checked))
    got=_gridmet_extract_requested(ds,'tmmn',np.array([0,2]),np.array([1,-1,3,1]),np.array([2,-1,4,2]))
    assert np.array_equal(got[[0,2,3]],data[[0,2]][:,np.array([1,3,1]),np.array([2,4,2])].T)
    assert np.isnan(got[1]).all() and loads==[(3,2)]


def test_polaris_cached_tile_is_validated_and_concurrent_download_is_single(monkeypatch,tmp_path):
    import cropmodel_data.soil_polaris as p
    from concurrent.futures import ThreadPoolExecutor
    fixture=tmp_path/'fixture.tif'
    with rasterio.open(fixture,'w',driver='GTiff',width=2,height=2,count=1,dtype='float32',
        crs=4326,transform=from_origin(-85,33,.5,.5)) as dst:
        dst.write(np.ones((2,2),dtype='float32'),1)
    blob=fixture.read_bytes();calls=[]
    class Response:
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def raise_for_status(self): pass
        def iter_content(self,chunk_size): yield blob
    def get(*args,**kwargs): calls.append(1);return Response()
    monkeypatch.setattr(p.requests,'get',get)
    cache=tmp_path/'cache'
    local=cache/'sand/p50/0-5cm/tile.tif';local.parent.mkdir(parents=True)
    local.write_bytes(b'corrupt cached tile')
    with ThreadPoolExecutor(max_workers=2) as pool:
        paths=list(pool.map(lambda _:p._tile_source('sand','p50','0-5cm','tile',str(cache)),range(2)))
    assert paths[0]==paths[1] and len(calls)==1
    with rasterio.open(local) as src: assert src.read(1).sum()==4
    assert not list(local.parent.glob('.polaris-*.tif'))


def test_polaris_publishes_first_tile_before_later_failure(monkeypatch,tmp_path):
    import cropmodel_data.soil_polaris as p
    grid=gpd.GeoDataFrame({'ID':['00000001','00000002']},geometry=[Point(-85.5,32.5),Point(-87.5,34.5)],crs=4326)
    def fetch(points,id_col,stat,cache):
        pid=points.iloc[0][id_col]
        if pid=='00000002':
            assert (tmp_path/'soils/00000001.SOL').exists()
            raise ConnectionError('network timeout')
        values=dict(sand=50,clay=20,silt=30,bd=1.3,om=2,ph=6,ksat=1,theta_r=.05,theta_s=.45,alpha=.02,n=1.5)
        return pd.DataFrame([dict(ID=pid,depth_bottom=bottom,depth_center=centre,prop=var,value=value)
            for bottom,centre in [(5,2.5),(15,10),(30,22.5),(60,45),(100,80),(200,150)]
            for var,value in values.items()])
    monkeypatch.setattr(p,'_fetch_polaris',fetch)
    with pytest.warns(UserWarning,match='preserving completed tiles'):
        p.process_soils_polaris(grid,str(tmp_path/'mapping.csv'),str(tmp_path/'soils'),'ID')
    assert soil_file_issue(tmp_path/'soils/00000001.SOL') is None
    assert provider_outcomes(tmp_path/'soils')['00000002']['status']=='retryable'


def test_sampling_policy_changes_cache_key_without_sidecars():
    from cropmodel_data.spatial_fallback import fallback_policy_key
    cfg=dict(input_fallback_enabled=True,input_fallback_land_mask='C:/land.tif',input_fallback_land_values=[82])
    assert fallback_policy_key({})==''
    assert fallback_policy_key(cfg)==fallback_policy_key(dict(cfg,input_fallback_land_values=[82.]))
    assert fallback_policy_key(cfg)!=fallback_policy_key(dict(cfg,input_fallback_max_distance_m=250))


def test_nearest_valid_no_mask_complete_profile_and_bounds(tmp_path):
    from cropmodel_data.spatial_fallback import nearest_input_candidates, fallback_policy_key
    candidates=nearest_input_candidates(-85,32,max_distance_m=100,search_step_m=50)
    assert len(candidates)==12
    assert [x[2] for x in candidates]==sorted(x[2] for x in candidates)
    assert max(x[2] for x in candidates)<=100
    assert len(nearest_input_candidates(-85,32,100,50,max_candidates=2))==2
    assert nearest_input_candidates(-85,32,100,50,cell_size_m=10)==[]
    with pytest.raises(ValueError):nearest_input_candidates(-85,32,search_step_m=0)
    grid=gpd.GeoDataFrame({'ID':['00000001']},geometry=[Point(-85,32)],crs=4326)
    calls=[]
    def provider(gridfile,output_sol_dir,id_col):
        point=gridfile.geometry.iloc[0];calls.append(point)
        if len(calls)<3:return
        _format_dssat_sol_file(profile(lon=point.x,lat=point.y),output_sol_dir)
    wrapped=spatial_fallback_provider(provider,dict(enabled=True,mode='nearest_valid',max_distance_m=100,search_step_m=50))
    wrapped(grid,str(tmp_path),'ID')
    assert soil_file_issue(tmp_path/'00000001.SOL') is None
    assert len(calls)==3 and grid.geometry.iloc[0]==Point(-85,32)
    assert provider_outcomes(tmp_path)['00000001']['status']=='success'
    config=dict(input_fallback_enabled=True,input_fallback_mode='nearest_valid')
    assert fallback_policy_key(config)!=fallback_policy_key(dict(config,input_fallback_mode='nearest_valid_land'))
    assert fallback_policy_key(config)!=fallback_policy_key(dict(config,input_fallback_search_step_m=100))
    assert fallback_policy_key(config)==fallback_policy_key(dict(config,input_fallback_land_mask='unused.tif',input_fallback_land_values=[82]))
    with pytest.raises(ValueError):fallback_policy_key(dict(config,input_fallback_mode='typo'))


def test_registration_loop_preserves_provider_identity():
    from cropmodel_data.spatial_fallback import spatial_fallback_provider
    providers = [lambda: "first", lambda: "second"]
    wrapped = [spatial_fallback_provider(provider, {"enabled": False}) for provider in providers]
    assert [provider() for provider in wrapped] == ["first", "second"]


def test_batch_transport_error_does_not_suppress_known_nodata_fallback(tmp_path):
    grid=gpd.GeoDataFrame({'ID':['00000001','00000002']},geometry=[Point(-85,32),Point(-86,33)],crs=4326)
    calls=[]
    def provider(gridfile,output_sol_dir,id_col):
        calls.append(gridfile[id_col].tolist())
        if len(gridfile)==2:
            record_provider_outcome(output_sol_dir,'00000001','outside_coverage','outside coverage')
            record_provider_outcome(output_sol_dir,'00000002','retryable','connection timeout')
            (Path(output_sol_dir)/'errors.log').write_text('connection timeout for 00000002')
        else:
            row=gridfile.iloc[0]
            _format_dssat_sol_file(profile(row[id_col],row.geometry.x,row.geometry.y),output_sol_dir)
    wrapped=spatial_fallback_provider(provider,dict(enabled=True,mode='nearest_valid',max_candidates=1))
    wrapped(grid,str(tmp_path),'ID')
    assert calls==[['00000001','00000002'],['00000001']]
    assert soil_file_issue(tmp_path/'00000001.SOL') is None
    assert provider_outcomes(tmp_path)['00000002']['status']=='retryable'


@pytest.mark.parametrize("resolution,radius", [(200000,20000),(5000,500),(0,1000)])
def test_resolution_relative_radius(tmp_path, monkeypatch, resolution, radius):
    import cropmodel_data.spatial_fallback as module
    seen = []
    def candidates(lon,lat,**kwargs):
        seen.append(kwargs)
        return []
    monkeypatch.setattr(module,"nearest_input_candidates",candidates)
    grid=gpd.GeoDataFrame({"ID":["A"]},geometry=[Point(-85,32)],crs=4326)
    def provider(gridfile,output_dir,id_col,start_year,end_year): pass
    module.spatial_fallback_provider(provider,dict(enabled=True,mode="nearest_valid",resolution_fraction=.1,resolution_m=resolution,max_distance_m=1000))(grid,str(tmp_path),"ID",2020,2020)
    assert seen[0]["max_distance_m"] == radius
    assert seen[0]["adaptive"] is True


def test_adaptive_search_reaches_large_radius_and_respects_cell():
    from cropmodel_data.spatial_fallback import nearest_input_candidates
    points=nearest_input_candidates(-85,32,max_distance_m=30000,cell_size_m=300000,adaptive=True)
    distances=[x[2] for x in points]
    assert distances == sorted(distances)
    assert min(distances)==50 and max(distances)>29000
    assert len(points)<10000
    points=nearest_input_candidates(-85,32,max_distance_m=20000,cell_size_m=5000,adaptive=True)
    tx=Transformer.from_crs(4326,5070,always_xy=True);cx,cy=tx.transform(-85,32)
    assert all(abs(tx.transform(lon,lat)[0]-cx)<=2500 and abs(tx.transform(lon,lat)[1]-cy)<=2500 for lon,lat,_ in points)


def test_gnatsgo_network_failure_csv_outside_inputs_does_not_relocate(tmp_path,monkeypatch):
    import cropmodel_data.soil_gnatsgo as provider
    calls=[]
    def failed(task):
        calls.append(task['ID'])
        return dict(_fail=True,ID=task['ID'],latitude=task['lat'],longitude=task['lon'],reason='network: WCS returned non-raster HTML')
    monkeypatch.setattr(provider,'_process_point',failed)
    grid=gpd.GeoDataFrame({'ID':['00000001'],'LAT':[32.0],'LONG':[-85.0]},geometry=[Point(-85,32)],crs=4326)
    output=tmp_path/'inputs'
    wrapped=spatial_fallback_provider(provider.process_soils_gnatsgo,dict(enabled=True,mode='nearest_valid',max_distance_m=100,search_step_m=50))
    wrapped(grid_points=grid,output_dir_individual=str(output),output_dir_csv=str(tmp_path/'mapping.csv'),n_cores=1,id_col='ID',lat_col='LAT',long_col='LONG')
    assert calls==['00000001']
    assert provider_outcomes(output)['00000001']['status']=='retryable'


def test_spatial_fallback_enforces_within_cell_bounds_and_promotes_no_data(tmp_path):
    import numpy as np
    import pandas as pd
    import geopandas as gpd
    import rasterio
    from rasterio.transform import from_origin
    from shapely.geometry import Point
    from pyproj import Transformer
    from cropmodel_data.spatial_fallback import (
        nearest_land_candidates,
        provider_outcomes,
        record_provider_outcome,
        spatial_fallback_provider,
    )
    from cropmodel_data.weather_gridded_common import write_wth

    lon0, lat0 = -89.0, 34.0
    to_5070 = Transformer.from_crs("EPSG:4326", "EPSG:5070", always_xy=True)
    cx, cy = to_5070.transform(lon0, lat0)

    # Raster centered on (cx, cy) at 1000 m: land (=1) only at x >= cx + 7000 (outside 10km cell, inside 25km cell).
    res = 1000.0
    x_min, y_max = cx - 15000.0, cy + 15000.0
    arr = np.zeros((30, 30), dtype=np.uint8)
    for row in range(30):
        py = y_max - (row + 0.5) * res
        for col in range(30):
            px = x_min + (col + 0.5) * res
            if px >= cx + 7000.0 and abs(py - cy) <= 1500.0:
                arr[row, col] = 1

    mask_tif = tmp_path / "land_mask.tif"
    with rasterio.open(
        mask_tif, "w", driver="GTiff", height=30, width=30, count=1,
        dtype="uint8", crs="EPSG:5070", transform=from_origin(x_min, y_max, res, res)
    ) as dst:
        dst.write(arr, 1)

    assert nearest_land_candidates(lon0, lat0, str(mask_tif), [1], max_distance_m=15000, cell_size_m=10000) == []
    cands_25k = nearest_land_candidates(lon0, lat0, str(mask_tif), [1], max_distance_m=15000, cell_size_m=25000)
    assert len(cands_25k) > 0
    for clon, clat, _dist in cands_25k:
        tx, ty = to_5070.transform(clon, clat)
        assert abs(tx - cx) <= 12500.0 + 1e-6 and abs(ty - cy) <= 12500.0 + 1e-6

    dates_2023 = pd.date_range("2023-01-01", "2023-12-31", freq="D")
    valid_df = pd.DataFrame({
        "DATE": dates_2023.strftime("%Y%j"),
        "YEAR": dates_2023.year,
        "MM": dates_2023.month,
        "SRAD": 15.0,
        "TMAX": 24.0,
        "TMIN": 12.0,
        "RAIN": 0.0,
        "TDEW": 10.0,
        "RH2M": 60.0,
        "WIND": 2.0,
    })

    def _run_case(out_dir, with_samp_m, options):
        tested_xy = []

        def fake_weather(shapefile, start_year, end_year, output_dir,
                         id_col="ID", lat_col="LAT", lon_col="LONG", n_cores=1, log_file=None):
            for _, r in shapefile.iterrows():
                pid = str(r[id_col])
                la, lo = float(r[lat_col]), float(r[lon_col])
                px, py = to_5070.transform(lo, la)
                tested_xy.append((px, py))
                if px >= cx + 6000.0:
                    write_wth(valid_df, pid, la, lo, output_dir, "TEST", "TEST")
                    record_provider_outcome(output_dir, pid, "success")
                else:
                    record_provider_outcome(output_dir, pid, "no_data", "masked cell")

        data = {"ID": ["00000001"], "LAT": [lat0], "LONG": [lon0]}
        if with_samp_m is not None:
            data["SAMP_M"] = [with_samp_m]
        gdf = gpd.GeoDataFrame(data, geometry=[Point(lon0, lat0)], crs="EPSG:4326")
        wrapped = spatial_fallback_provider(fake_weather, options)
        wrapped(gdf, 2023, 2023, str(out_dir), id_col="ID", lat_col="LAT", lon_col="LONG", n_cores=1, log_file=str(out_dir / "fb.log"))
        return tested_xy

    # (a) Inferred 10km cell from SAMP_M -> stays within +-5000m, leaves point unresolved as outside_coverage
    out_samp = tmp_path / "out_samp_10km"
    tested_a = _run_case(out_samp, 10000.0, dict(enabled=True, mode="nearest_valid", max_distance_m=15000, search_step_m=2000))
    assert tested_a
    assert all(max(abs(px - cx), abs(py - cy)) <= 5000.0 + 1e-6 for px, py in tested_a)
    assert not (out_samp / "00000001.WTH").exists()
    assert provider_outcomes(out_samp)["00000001"]["status"] == "outside_coverage"

    # (b) Explicit resolution_m=10000 without SAMP_M -> same within-cell rejection
    out_res = tmp_path / "out_res_10km"
    tested_b = _run_case(out_res, None, dict(enabled=True, mode="nearest_valid", max_distance_m=15000, search_step_m=2000, resolution_m=10000))
    assert tested_b
    assert all(max(abs(px - cx), abs(py - cy)) <= 5000.0 + 1e-6 for px, py in tested_b)
    assert not (out_res / "00000001.WTH").exists()
    assert provider_outcomes(out_res)["00000001"]["status"] == "outside_coverage"

    # (c) Larger 25km cell (resolution_m=25000 -> +-12500m) includes px >= cx + 6000 and succeeds
    out_25k = tmp_path / "out_25km"
    _run_case(out_25k, None, dict(enabled=True, mode="nearest_valid", max_distance_m=15000, search_step_m=2000, resolution_m=25000))
    assert (out_25k / "00000001.WTH").exists()
    assert provider_outcomes(out_25k)["00000001"]["status"] == "success"
