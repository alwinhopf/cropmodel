"""Independent scientific values and publication regressions for the October audit."""
import sys
from pathlib import Path
from datetime import date
from types import SimpleNamespace
import numpy as np
import pandas as pd
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"python"))

@pytest.mark.parametrize("provider", ["ssurgo", "soilgrids_online", "polaris"])
def test_saxton_reference_percent_organic_matter(provider):
    from importlib import import_module
    module = import_module("cropmodel_data.soil_" + provider)
    fn = getattr(module, "_saxton_rawls", None) or module._calculate_soil_physics
    result = fn(40, 20, 5)
    if isinstance(result, dict): result = [result[k] for k in ("SLLL", "SDUL", "SSAT")]
    # Independent numerical reference from the published equations, OM = 5 percent.
    np.testing.assert_allclose(result, [.1524136, .3077191281408, .5260332081408], atol=1e-10)


def test_ssurgo_property_specific_weights_and_all_missing():
    from cropmodel_data.soil_ssurgo import _calc_layer_props
    frame = pd.DataFrame({"hzdept_r":["0","0"], "hzdepb_r":["30","30"], "comppct_r":["50","50"],
        "claytotal_r":[20,None], "sandtotal_r":[None,40], "om_r":[2,None], "dbthirdbar_r":[1.4,None]})
    values = _calc_layer_props(frame,0,30)
    np.testing.assert_allclose(values[["clay_pct", "sand_pct", "om_pct", "bulk_density"]], [20,40,2,1.4])
    frame["claytotal_r"] = None
    assert np.isnan(_calc_layer_props(frame,0,30)["clay_pct"])


def test_compound_tokens_recursive_and_no_net_shortwave_alias(tmp_path):
    from cropmodel_data.weather_gridded_common import find_nc_files, _pick_var
    from cropmodel_data.weather_merra2 import _VARS
    folder=tmp_path/"annual";folder.mkdir()
    for name in ["2020.max_temp.nc","2021.max_temp.nc","tasmax_2020.nc"]: (folder/name).touch()
    assert len(find_nc_files(str(tmp_path),["max_temp"]))==2
    xr=pytest.importorskip("xarray")
    ds=xr.Dataset({"SWGNT":("time",[10.]), "SWGDNCLR":("time",[12.])})
    assert _pick_var(ds,_VARS["SRAD"]["tokens"]) is None


def test_era5_missing_flux_and_partial_day_are_missing():
    from cropmodel_data.weather_era5land import _aggregate_era5_land_to_daily
    times=pd.date_range("2020-01-01",periods=24,freq="h")
    df=pd.DataFrame({"DATETIME_UTC":times,"T2M_K":290.,"DEW_K":280.,"TP_M":np.nan,"SSRD_J":np.nan,"U10":2.,"V10":0.})
    daily,before,after=_aggregate_era5_land_to_daily(df,"2020-01-01","2020-01-01")
    assert before["RAIN"]==before["SRAD"]==1
    assert np.isnan(daily.RAIN.iloc[0]) and np.isnan(daily.SRAD.iloc[0])
    df["TP_M"]=.001;df["SSRD_J"]=1e6
    daily,_,_=_aggregate_era5_land_to_daily(df.iloc[:23].copy(),"2020-01-01","2020-01-01")
    assert np.isnan(daily.RAIN.iloc[0])
    with pytest.raises(ValueError,match="Duplicate"):
        _aggregate_era5_land_to_daily(pd.concat([df,df]),"2020-01-01","2020-01-01")


def test_publication_preserves_existing_file_on_missing_rain(tmp_path):
    from cropmodel_data.weather_gridded_common import write_wth
    df=pd.DataFrame({"DATE":["2020001","2020002"],"YEAR":2020,"MM":1,"TMAX":25.,"TMIN":15.,"RAIN":[1,np.nan],"SRAD":20.,"TDEW":10.,"RH2M":50.,"WIND":2.})
    dest=tmp_path/"P.WTH";dest.write_bytes(b"old valid data")
    with pytest.raises(ValueError,match="Missing"):
        write_wth(df,"P",40,-90,str(tmp_path),"test","TEST")
    assert dest.read_bytes()==b"old valid data"


def test_conversion_preparation_preserves_existing_inputs_without_markers(tmp_path):
    from cropmodel_data.provider_cache import prepare_provider_output
    (tmp_path/"P.SOL").write_bytes(b"legacy")
    (tmp_path/"raw.nc").write_bytes(b"raw")
    prepare_provider_output(str(tmp_path),"process_soils_ssurgo")
    assert not list(tmp_path.glob(".*-conversion.json"))
    assert (tmp_path/"P.SOL").read_bytes()==b"legacy" and (tmp_path/"raw.nc").read_bytes()==b"raw"


def test_wosis_midpoints_and_distance_limit(tmp_path, monkeypatch):
    import cropmodel_data.soil_wosis as w
    source=tmp_path/"profiles.csv"
    pd.DataFrame({"profile_id":["S","S"],"latitude":40.,"longitude":-90.,"depth_bottom":[60,30],"sand":40.,"clay":20.,"silt":40.,"bdod":1.4,"soc_pct":2.}).to_csv(source,index=False)
    captured=[]
    monkeypatch.setattr("cropmodel_data.soil_raster_common._format_dssat_sol_file",lambda df,*a,**k:captured.append(df))
    points=pd.DataFrame({"ID":["P"],"LAT":[40.],"LONG":[-90.]})
    w.process_soils_wosis(points,str(source),str(tmp_path/"mapping.csv"),str(tmp_path/"sol"))
    assert captured[0].depth_center.tolist()==[15,45]
    points["LONG"]=20
    with pytest.raises(ValueError,match="max_distance"):
        w.process_soils_wosis(points,str(source),str(tmp_path/"map2.csv"),str(tmp_path/"sol2"))


def test_openlandmap_provider_units(tmp_path,monkeypatch):
    import cropmodel_data.soil_openlandmap as olm
    monkeypatch.setattr(olm,"_resolve_assets",lambda collection:[(15,collection)])
    values=iter([20,40,40,140,4]*len(olm._LAYERS))
    monkeypatch.setattr(olm,"_sample_cog",lambda url,lats,lons:np.full(len(lats),next(values)))
    captured=[];monkeypatch.setattr("cropmodel_data.soil_raster_common._format_dssat_sol_file",lambda frame,*a,**k:captured.append(frame))
    olm.process_soils_openlandmap(pd.DataFrame({"ID":["P"],"LAT":[40.],"LONG":[-90.]}),str(tmp_path/"map.csv"),str(tmp_path/"sol"))
    np.testing.assert_allclose(captured[0].soc_pct,2)
    np.testing.assert_allclose(captured[0].bdod,1.4)


def test_slga_explicit_units_and_raster_metadata(tmp_path,monkeypatch):
    from cropmodel_data.soil_raster_common import normalize_bd, sample_raster
    np.testing.assert_allclose(normalize_bd([1300],"kg/m3"),[1.3])
    np.testing.assert_allclose(normalize_bd([10],"g/cm3"),[10])
    with pytest.raises(ValueError): normalize_bd([1.4],"ambiguous")
    rasterio=pytest.importorskip("rasterio")
    path=tmp_path/"scaled.tif"
    with rasterio.open(path,"w",driver="GTiff",width=1,height=1,count=1,dtype="float32",crs="EPSG:4326",transform=rasterio.transform.from_origin(-91,41,2,2)) as dst:
        dst.write(np.array([[10]],dtype="float32"),1);dst.scales=(.1,);dst.offsets=(.5,)
    np.testing.assert_allclose(sample_raster(str(path),[40],[-90]),[1.5])


def test_prism_native_solar_and_bounded_point_chunks(tmp_path,monkeypatch):
    import cropmodel_data.weather_prism as prism
    class Clock(date):
        @classmethod
        def today(cls):return cls(2020,1,5)
    monkeypatch.setattr(prism,"date",Clock)
    monkeypatch.setattr(prism,"_download_grid",lambda var,day,cache:var)
    counts=[]
    def sample(path,lats,lons):
        counts.append(len(lats));return np.full(len(lats),{"tmax":25,"tmin":15,"ppt":2,"tdmean":10,"soltotal":17}[path],dtype=float)
    monkeypatch.setattr(prism,"_sample_raster",sample)
    points=pd.DataFrame({"ID":["A","B","C"],"LAT":40.,"LONG":-90.})
    prism.process_weather_prism(points,2020,2020,str(tmp_path/"wth"),"ID","LAT","LONG",1,str(tmp_path/"log"),str(tmp_path/"cache"),srad_method="prism",backend="nacse",point_chunk_size=2)
    assert max(counts)==2
    for pid in points.ID:
        lines=(tmp_path/"wth"/(pid+".WTH")).read_text().splitlines()
        assert len(lines)==7 and float(lines[4].split()[1])==17
    count_before=len(counts)
    prism.process_weather_prism(points,2020,2020,str(tmp_path/"wth2"),"ID","LAT","LONG",1,str(tmp_path/"log"),str(tmp_path/"cache"),srad_method="prism",backend="nacse",point_chunk_size=2)
    assert len(counts)==count_before



def test_chirps_gee_december_31_and_complete_year(monkeypatch):
    import cropmodel_data.weather_chirps_v3 as ch
    times=pd.date_range("2020-01-01","2020-12-31")
    queried=[]
    class Collection:
        def select(self,*a):return self
        def filterDate(self,start,end):queried.append((start,end));return self
        def getRegion(self,*a,**k):return self
        def getInfo(self):return [["time","precipitation"]]+[[int(t.timestamp()*1000),1.] for t in times]
    monkeypatch.setitem(sys.modules,"ee",SimpleNamespace(ImageCollection=lambda _:Collection(),Geometry=SimpleNamespace(Point=lambda _:None)))
    series=ch._extract_point_gee("P",40,-90,2020,"rnl","final")
    assert queried==[("2020-01-01","2021-01-01")] and series.index[-1]=="2020366"
    ch._validate_gee_year(series,2020)
    with pytest.raises(ValueError):ch._validate_gee_year(series.iloc[:-1],2020)
    with pytest.raises(ValueError,match="final"):ch._extract_point_gee("P",40,-90,2020,"sat","prelim")


@pytest.mark.parametrize("zipped", [False, True])
def test_eobs_full_variable_version_cache_identity(tmp_path,monkeypatch,zipped):
    import cropmodel_data.weather_eobs as e
    xr=pytest.importorskip("xarray")
    calls=[]
    class Client:
        def retrieve(self,dataset,request,dest):
            calls.append(request)
            plain = str(dest) + ".fixture.nc" if zipped else dest
            xr.Dataset({"tx":(("time","latitude","longitude"),np.ones((1,1,1)),{"units":"degC"})},coords={"time":pd.date_range("2020-01-01",periods=1),"latitude":[40.],"longitude":[10.]}).to_netcdf(plain)
            if zipped:
                import zipfile
                with zipfile.ZipFile(dest,"w") as archive: archive.write(plain,"tx_ens_mean.nc")
                Path(plain).unlink()
    monkeypatch.setitem(sys.modules,"cdsapi",SimpleNamespace())
    monkeypatch.setattr(e,"make_cds_client",lambda _:Client())
    first=e._download_eobs_cds("tx",2020,2020,[42,8,38,12],str(tmp_path),version="30.0e")
    second=e._download_eobs_cds("tx",2020,2020,[44,6,36,14],str(tmp_path),version="30.0e")
    third=e._download_eobs_cds("tx",2020,2020,[42,8,38,12],str(tmp_path),version="31.0e")
    assert first == second and third != first and len(calls)==2
    assert calls[0] == dict(product_type="ensemble_mean", variable="maximum_temperature", grid_resolution="0_1deg", licence_type="restricted_research_licence", version="30_0e")
    assert e._download_eobs_cds("tx",2020,2020,[42,8,38,12],str(tmp_path))==first and len(calls)==2
    with pytest.raises(ValueError,match="outside grid"):
        e._extract_points(first,"TMAX",["P"],[50.],[20.],2020,2020)


def test_hihydrosoil_hydraulic_repair_order(tmp_path, monkeypatch):
    import cropmodel_data.soil_hihydrosoil as h
    monkeypatch.setattr(h, "find_raster", lambda root, tokens, depth: tokens[0])
    monkeypatch.setattr(h, "sample_raster", lambda path, *a: np.array([{
        "pf42": .30, "pf25": .20, "thetas": .30, "ksat": 24.,
        "organic": 1.724, "texture": 1, "sand": 40, "clay": 20, "silt": 40}[path]]))
    captured=[]
    monkeypatch.setattr("cropmodel_data.soil_raster_common._format_dssat_sol_file", lambda df,*a,**k: captured.append(df.copy()))
    points=pd.DataFrame({"ID":["P"],"LAT":[40.],"LONG":[-90.]})
    h.process_soils_hihydrosoil(points,str(tmp_path),str(tmp_path/"map.csv"),str(tmp_path/"sol"))
    result=captured[0]
    np.testing.assert_allclose(result[["SLLL","SDUL","SSAT"]],np.tile([.30,.34,.38],(len(result),1)))
    np.testing.assert_allclose(result.bdod,(1-.38)*2.65)


def test_hwsd_missing_columns_reports_schema(tmp_path, monkeypatch):
    import cropmodel_data.soil_hwsd as h
    monkeypatch.setattr(h,"_sample_smu_ids",lambda *a:np.array([1]))
    monkeypatch.setattr(h,"_load_hwsd_layer_table",lambda *a:pd.DataFrame({"bad":[1]}))
    points=pd.DataFrame({"ID":["P"],"LAT":[40.],"LONG":[-90.]})
    raster=tmp_path/"map.tif";raster.touch()
    database=tmp_path/"layers.db";database.touch()
    with pytest.raises(RuntimeError,match="missing required columns"):
        h.process_soils_hwsd(points,str(raster),str(database),str(tmp_path/"map.csv"),str(tmp_path/"sol"))
