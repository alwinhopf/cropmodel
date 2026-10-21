import importlib.util
from pathlib import Path

import pytest


def load_workflow(name):
    path=Path(__file__).resolve().parents[1]/"scripts"/(name+".py")
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fixed_width_sensitivity_only_changes_dul():
    module=load_workflow("validate_public_dssat_soils")
    header="@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF\n"
    row="".join(f"{value:6}" for value in ("20","A","0.100","0.200","0.400","1.000","1.000","1.400","1.000","20.0","40.0","0.0"))+"\n"
    text="*TEST000001 sample\n"+header+row
    changed,_=module.soil_variant(text,["TEST000001"],"supplied",capacity_factor=1.1)
    new=changed.splitlines(keepends=True)[2]
    assert new[:18]==row[:18]
    assert new[24:]==row[24:]
    assert float(new[18:24])==pytest.approx(.21)
    assert len(new)==len(row)


def test_mixed_observation_sections_keep_variable_specific_values(tmp_path):
    module=load_workflow("validate_public_dssat_soils")
    path=tmp_path/"TEST0001.MZT"
    path.write_text("@TRNO DATE CWAD\n1 02097 123\n@TRNO DATE SW2D\n1 02097 .234\n1 02098 -99\n")
    rows=module.observations(path)
    water=rows.dropna(subset=["SW2D"])
    assert len(water)==1
    assert water.SW2D.iloc[0]==.234


def test_changed_public_measurements_fail_before_prediction(tmp_path):
    module=load_workflow("validate_public_soil_ptfs")
    (tmp_path/"BasicProp.csv").write_text("changed data")
    with pytest.raises(ValueError,match="changed"):
        module.run(tmp_path,tmp_path/"output")
