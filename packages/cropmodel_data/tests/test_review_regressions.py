import pandas as pd
from cropmodel_data.writers import write_wth
from cropmodel_data.weather_validation import is_wth_valid
from cropmodel_data.input_quality import audit_input_quality

def test_neutral_weather_roundtrip(tmp_path):
    frame = pd.DataFrame(dict(date=["2001-01-01"], radiation_mj_m2=[15.], tmax_c=[25.], tmin_c=[15.], rain_mm=[0.]))
    path = tmp_path / "neutral.WTH"
    write_wth(frame, path, 35, -105, tav=20, amp=10)
    assert is_wth_valid(path)
    assert audit_input_quality(path, "weather")["valid"]


def test_conductivity_preserves_small_positive():
    from cropmodel_data.soil_polaris import _format_conductivity
    assert float(_format_conductivity(.024)) == .024
    assert len(_format_conductivity(.024)) == 5


def test_layer_publication_preserves_profiles_and_replaces_all_layers(tmp_path, monkeypatch):
    import os
    import pytest
    from cropmodel_data.soil_validation import publish_soil_layers
    path = tmp_path / "layers.csv"
    original = pd.DataFrame({"ID": ["001","001","002"], "depth_bottom": [5,20,10]})
    publish_soil_layers(original,path)
    publish_soil_layers(pd.DataFrame({"ID":["001","001"],"depth_bottom":[10,30]}),path)
    result = pd.read_csv(path,dtype={"ID":str})
    assert list(result.ID) == ["002","001","001"]
    assert list(result.depth_bottom) == [10,10,30]
    before = path.read_bytes()
    def fail(*args): raise OSError("interrupted publication")
    monkeypatch.setattr(os,"replace",fail)
    with pytest.raises(OSError): publish_soil_layers(original,path)
    assert path.read_bytes() == before
    assert not list(tmp_path.glob(".soil-map-*"))


def test_invalid_ssurgo_cache_reaches_provider(tmp_path, monkeypatch):
    from cropmodel_data import soil_ssurgo
    path = tmp_path / "001.SOL"
    path.write_text("truncated")
    calls = []
    def query(*args, **kwargs):
        calls.append(args)
        return {"ok": False, "data": None, "error": "offline test"}
    monkeypatch.setattr(soil_ssurgo, "_sda_query_result", query)
    soil_ssurgo._process_point({"ID":"001", "lat":35, "lon":-90, "output_dir":str(tmp_path)})
    assert calls
    assert path.read_text() == "truncated"


def test_alderman_hsg_ignores_nan_and_defaults_cn_to_73():
    import math
    from cropmodel_data.soil_ssurgo_alderman import _ptf_nrcs_hsg, _ptf_curve_number
    assert math.isnan(_ptf_nrcs_hsg([float("nan"), float("nan")], [20.0, 60.0]))
    assert _ptf_curve_number(5.0, float("nan"), [float("nan"), float("nan")], [20.0, 60.0]) == 73.0
    assert _ptf_nrcs_hsg([float("nan"), 20.0], [20.0, 60.0]) == 1.0
    assert _ptf_curve_number(0.0, 2) == 73.0

