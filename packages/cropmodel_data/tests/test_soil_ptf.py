import json

import numpy as np
import pandas as pd
import pytest

from cropmodel_data import fill_soil_hydraulics, predict_soil_hydraulics
from cropmodel_data import soil_ptf
from cropmodel_data.soil_hydraulics import vg_theta
from cropmodel_data.soil_ptf_validation import geographic_groups, retention_at_head, validation_metrics


def soil(**extra):
    return pd.DataFrame([dict(sand=40,silt=40,clay=20,soc_pct=1,bdod=1.4,depth_mid_cm=15,**extra)])


@pytest.fixture
def rosetta_backend(monkeypatch):
    seen = []
    class Model:
        def predict(self, values):
            seen.append(values.copy())
            # Correlated bootstrap members; log10 alpha,n and Ksat(cm/day).
            parameters = np.array([[[.05,.45,-2,np.log10(1.5)]],
                                   [[.06,.46,-2,np.log10(1.5)]]])
            return parameters, np.full((2,1,1),np.log10(24.))
    monkeypatch.setattr(soil_ptf, "_rosetta_model", lambda code: Model())
    monkeypatch.setattr(soil_ptf.importlib.metadata, "version", lambda _: "0.3.2")
    # Optional import itself must not be required by these offline contract tests.
    import sys, types
    monkeypatch.setitem(sys.modules,"rosetta",types.SimpleNamespace(Rosetta=Model))
    return seen


def test_rosetta_log_units_joint_ensemble_and_no_target_leakage(rosetta_backend):
    a = predict_soil_hydraulics(soil(SLLL=.8,SDUL=.9), "rosetta")
    expected = np.mean([vg_theta(33,.05,.45,.01,1.5,alpha_units="cm^-1"),
                        vg_theta(33,.06,.46,.01,1.5,alpha_units="cm^-1")])
    assert a.SDUL.iloc[0] == pytest.approx(expected)
    assert a.SSKS.iloc[0] == pytest.approx(1)
    assert rosetta_backend[0].tolist() == [[40,40,20,1.4]]
    b = predict_soil_hydraulics(soil(SLLL=.1,SDUL=.2), "rosetta")
    pd.testing.assert_frame_equal(a,b)


def test_missing_bd_selects_texture_without_imputation(rosetta_backend):
    predict_soil_hydraulics(soil().drop(columns="bdod"))
    assert rosetta_backend[0].shape == (1,3)


def test_explicit_retention_conditioning_and_basis_guard(rosetta_backend):
    frame=soil(theta33=.3,theta1500=.1,conditioning_basis="fine_earth")
    out=predict_soil_hydraulics(frame,condition_on_retention=True)
    assert rosetta_backend[0].tolist()==[[40,40,20,1.4,.3,.1]]
    assert json.loads(out.ptf_provenance.iloc[0])["model_code"]==5
    with pytest.raises(ValueError,match="conditioning_basis"):
        predict_soil_hydraulics(frame.assign(conditioning_basis="whole_soil"),condition_on_retention=True)


def test_silt_mass_closure_is_recorded(rosetta_backend):
    out=predict_soil_hydraulics(soil().drop(columns="silt"))
    assert rosetta_backend[0][0,1]==40
    assert json.loads(out.ptf_provenance.iloc[0])["silt_from_texture_closure"]


def test_fill_preserves_observed_and_scales_once(rosetta_backend):
    out = fill_soil_hydraulics(soil(SLLL=.1,cfvo=20))
    assert out.SLLL.iloc[0] == .1
    assert out.SSAT.iloc[0] == pytest.approx(.455*.8)
    record = json.loads(out.hydraulic_provenance.iloc[0])
    assert record["SLLL"]["method"] == "supplied"
    assert record["SSAT"]["method"] == "rosetta"
    assert record["SSAT"]["output_basis"] == "whole_soil"


def test_complete_observed_profile_does_not_load_optional_backend(monkeypatch):
    monkeypatch.setattr(soil_ptf,"predict_soil_hydraulics",lambda *a,**k: pytest.fail("unneeded model"))
    result=fill_soil_hydraulics(pd.DataFrame([dict(SLLL=.1,SDUL=.2,SSAT=.4)]))
    assert result.SDUL.iloc[0] == .2


def test_gap_filling_batches_layers_and_skips_complete_observations(monkeypatch):
    calls=[]
    def predict(df,method,dul,**kwargs):
        calls.append(len(df))
        return pd.DataFrame([dict(SLLL=.1,SDUL=.2,SSAT=.4,ptf_provenance='{}')]*len(df))
    monkeypatch.setattr(soil_ptf,"predict_soil_hydraulics",predict)
    rows=pd.DataFrame([dict(sand=40,clay=20),dict(SLLL=.12,SDUL=.21,SSAT=.42),dict(sand=30,clay=30)])
    result=fill_soil_hydraulics(rows,method="euptfv2")
    assert calls==[2]
    assert result.SLLL.tolist()==[.1,.12,.1]


def test_predictor_and_target_validation():
    assert np.isfinite(predict_soil_hydraulics(soil().drop(columns="bdod"),"saxton_rawls").SDUL.iloc[0])
    with pytest.raises(ValueError,match="summing"):
        predict_soil_hydraulics(pd.DataFrame([dict(sand=40,silt=40,clay=40)]))
    with pytest.raises(ValueError,match="33-kPa"):
        predict_soil_hydraulics(soil(),"saxton_rawls",10)
    with pytest.raises(ValueError,match="depth_mid_cm"):
        predict_soil_hydraulics(soil().drop(columns="depth_mid_cm"),"euptfv2")


def test_interpolation_never_extrapolates_or_bridges_large_gaps():
    measured=pd.DataFrame(dict(pF=[1,2,2,4],theta=[.4,.2,.3,.1]))
    assert retention_at_head(measured,100)[0] == .25
    assert retention_at_head(measured,10**1.5,max_pf_gap=1)[0] == pytest.approx(.325)
    assert np.isnan(retention_at_head(measured,1000)[0])
    assert np.isnan(retention_at_head(measured,1e5)[0])


def test_grouping_connects_shared_predictors_and_locations():
    meta=pd.DataFrame(dict(Sample_ID=list("abcde"),Lat=[50,50,52,np.nan,np.nan],
        Lon=[8,8,9,np.nan,np.nan],Source=["A"]*5,
        Note=["", "same texture: b;c", "same texture: b;c", "", ""]))
    groups=geographic_groups(meta)
    assert groups[0] == groups[1] == groups[2]
    assert groups[3] == groups[4] != groups[0]


def test_metrics_weight_groups_not_replicate_count():
    frame=pd.DataFrame(dict(group=["a"]*9+["b"],observed=[0]*10,predicted=[1]*9+[3]))
    metrics=validation_metrics(frame)
    assert metrics["bias"] == 2
    assert metrics["rmse"] == pytest.approx(np.sqrt(5))
    assert metrics["groups"] == 2


@pytest.mark.slow
def test_real_euptf_singleton_matches_batch():
    try:
        single=predict_soil_hydraulics(soil(),"euptfv2")
    except RuntimeError as exc:
        if "optional euptf2" not in str(exc):
            raise
        pytest.skip("optional R package euptf2 is not installed")
    batch=predict_soil_hydraulics(pd.concat([soil(),soil()],ignore_index=True),"euptfv2")
    np.testing.assert_allclose(single[["SLLL","SDUL","SSAT","SSKS"]],batch.iloc[:1][["SLLL","SDUL","SSAT","SSKS"]])
