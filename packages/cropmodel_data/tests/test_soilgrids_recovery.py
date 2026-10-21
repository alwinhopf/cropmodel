"""SoilGrids whole-layer and partial-read recovery without remote requests."""
import numpy as np
import pandas as pd
import pytest
from cropmodel_data import soil_soilgrids_online as sg

@pytest.fixture
def points():
    gpd=pytest.importorskip("geopandas")
    return gpd.GeoDataFrame({"ID":["A","B"]},geometry=gpd.points_from_xy([-90,-89],[32,33]),crs=4326)

def test_partial_reads_merge_and_retry_network_error(points,monkeypatch):
    calls=[]
    def read(url,*args):
        if "clay_0-5cm" in url:
            calls.append(url)
            if len(calls)==1:raise IOError("SSL connection reset")
            return [100,np.nan] if len(calls)==2 else [np.nan,200]
        return [100,200]
    monkeypatch.setattr(sg,"_read_soilgrids_vrt_layer",read)
    result=sg._fetch_soilgrids_vrt(points,"ID",retry_delay=0)
    assert len(calls)==3 and len(result)==72
    np.testing.assert_equal(result.query("prop=='clay' and depth_label=='0-5cm'").value.to_numpy(),[100,200])

def test_required_layer_failure_preserves_previous_publication(points,tmp_path,monkeypatch):
    from cropmodel_data.provider_cache import prepare_provider_output
    out=tmp_path/"sol";prepare_provider_output(out,"process_soils_soilgrids_online")
    old=out/"A.SOL";old.write_text("previous profile")
    mapping=tmp_path/"map.csv";mapping.write_text("previous mapping")
    def read(url,*args):
        if "sand_60-100cm" in url:raise IOError("HTTP 503 tile unavailable")
        return [100,200]
    monkeypatch.setattr(sg,"_read_soilgrids_vrt_layer",read)
    monkeypatch.setattr(sg.time,"sleep",lambda _:None)
    with pytest.raises(RuntimeError,match="sand 60-100cm.*HTTP 503"):
        sg.process_soils_soilgrids_online(points,str(mapping),str(out),"ID",use_rest_api=False)
    assert old.read_text()=="previous profile" and mapping.read_text()=="previous mapping"

def test_optional_failure_keeps_layer_and_true_nodata_is_not_network_failure(points,monkeypatch):
    def read(url,*args):
        if "cfvo_0-5cm" in url:raise IOError("HTTP 503")
        if "clay_0-5cm" in url:return [np.nan,np.nan]
        return [100,200]
    monkeypatch.setattr(sg,"_read_soilgrids_vrt_layer",read)
    result=sg._fetch_soilgrids_vrt(points,"ID",retry_delay=0)
    assert len(result)==72
    assert result.query("depth_label=='0-5cm' and prop in ['cfvo','clay']").value.isna().all()

def test_gdal_warning_cannot_become_valid_zero(points,monkeypatch):
    import warnings
    import rasterio
    class Raster:
        crs="EPSG:4326"
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def sample(self,*args,**kwargs):
            warnings.warn("TIFFReadEncodedTile failed: HTTP 503")
            return [np.array([0]),np.array([0])]
    monkeypatch.setattr(rasterio,"open",lambda _:Raster())
    with pytest.raises(IOError,match="GDAL read warning.*HTTP 503"):
        sg._read_soilgrids_vrt_layer("/vsicurl/test",[-90,-89],[32,33])


@pytest.mark.parametrize("missing", [np.nan, np.inf, -99])
def test_writer_optional_missing_fields_are_valid_fixed_columns(tmp_path, missing):
    from cropmodel_data.soil_validation import soil_file_issue
    profile = pd.DataFrame(dict(ID=["A"], latitude=[32.], longitude=[-90.],
        depth_bottom=[5], depth_center=[2.5], sand=[40.], clay=[20.],
        bdod=[1.3], soc_pct=[1.], SLLL=[.12], SDUL=[.25], SSAT=[.45],
        silt=[missing], cfvo=[missing]))
    sg._format_dssat_sol_file(profile, str(tmp_path))
    assert soil_file_issue(tmp_path / "A.SOL") is None
    layer = (tmp_path / "A.SOL").read_text().splitlines()[9]
    assert layer.split()[10:12] == ["-99", "-99"]
    profile.loc[0, "bdod"] = np.inf
    with pytest.raises(ValueError, match="bdod at 5"):
        sg._format_dssat_sol_file(profile, str(tmp_path))


def test_invalid_soil_diagnostic_identifies_attribute_and_depth(tmp_path):
    from cropmodel_data.soil_validation import soil_file_issue
    path = tmp_path / "A.SOL"
    profile = pd.DataFrame(dict(ID=["A"], latitude=[32.], longitude=[-90.],
        depth_bottom=[5], depth_center=[2.5], sand=[40.], clay=[20.],
        bdod=[1.3], soc_pct=[1.], SLLL=[.12], SDUL=[.25], SSAT=[.45],
        silt=[40.], cfvo=[np.nan]))
    sg._format_dssat_sol_file(profile, str(tmp_path))
    lines = path.read_text().splitlines()
    lines[9] = lines[9][:67] + "   NA" + lines[9][72:]
    path.write_text("\n".join(lines))
    assert "SLCF at 5 cm" in soil_file_issue(path)
    from cropmodel_data.soil_validation import repair_soil_file_format
    repaired = tmp_path / "repaired.SOL"
    repair_soil_file_format(path, repaired)
    assert soil_file_issue(repaired) is None
    assert "   NA" in path.read_text()  # original remains available
    lines[9] = lines[9][:13] + "   NA" + lines[9][18:]
    path.write_text("\n".join(lines))
    with pytest.raises(ValueError):
        repair_soil_file_format(path, tmp_path / "required-missing.SOL")


def test_negative_source_nodata_and_missing_entire_depth_cannot_publish_profile(points, tmp_path, monkeypatch):
    records = []
    values = dict(sand=400., clay=200., silt=400., soc=100., bdod=130., cfvo=0.)
    for pid in ["A", "B"]:
        for depth, bottom, center in zip(sg._DEPTHS, sg._DEPTH_BOTTOMS, sg._DEPTH_CENTERS):
            for prop in sg._PROPS:
                value = values[prop]
                if pid == "B" and bottom == 100:
                    value = -32768.  # old unmasked no-data representation
                records.append(dict(ID=pid, depth_label=depth, depth_bottom=bottom,
                                    depth_center=center, prop=prop, value=value))
    monkeypatch.setattr(sg, "_fetch_soilgrids_vrt", lambda *args: pd.DataFrame(records))
    out = tmp_path / "sol"
    sg.process_soils_soilgrids_online(points, str(tmp_path / "map.csv"), str(out), "ID", use_rest_api=False)
    from cropmodel_data.soil_validation import soil_file_issue
    assert soil_file_issue(out / "A.SOL") is None
    assert not (out / "B.SOL").exists()
    assert pd.read_csv(tmp_path / "map.csv").ID.tolist() == ["A"]
    assert "sand at 100" in (out / "soil_processing_errors.log").read_text()
