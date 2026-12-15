"""Exercise the actual driver result joins with partial sampled support."""
import ast
import json
from pathlib import Path
import subprocess
import pandas as pd
import pytest
from cropmodel_data.discovery import find_rscript
from tests.helpers.discovery import require_r_packages

ROOT=Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('language',['python','R'])
def test_results_preserve_sample_area_and_do_not_expand_missing_support(tmp_path,language):
    grid=pd.DataFrame(dict(ID=['00000001','00000002','00000003'],
        cell_id=['00000001']*3,samp_meth=['cropland_stratified']*3,
        stratum=[1,2,3],sample_n=[3]*3,weight_ha=[20.,30.,50.],
        crop_ha=[20.,30.,50.],cell_crop=[100.]*3,known_frac=[.9]*3))
    result=pd.DataFrame(dict(point_id=['00000001','00000003'],final_grain_kg_ha=[1000.,2000.]))
    if language=='python':
        tree=ast.parse((ROOT/'dssat_main_pipeline.py').read_text())
        block=next(n for n in ast.walk(tree) if isinstance(n,ast.If) and isinstance(n.test,ast.Name) and n.test.id=='all_results')
        # Run the actual concatenation and metadata join, stopping before I/O.
        namespace=dict(pd=pd,all_results=[result],gridfile=grid,POINT_ID_COLUMN='ID')
        exec(compile(ast.Module(body=block.body[:3],type_ignores=[]),'driver-result-join','exec'),namespace)
        actual=namespace['final_data']
    else:
        exe=find_rscript()
        if not exe:pytest.skip('Rscript unavailable')
        require_r_packages(exe,['sf','dplyr'])
        grid.to_csv(tmp_path/'grid.csv',index=False);result.to_csv(tmp_path/'result.csv',index=False)
        source=(ROOT/'dssat_main_pipeline.R').read_text()
        block=source.split('    point_attrs <- st_drop_geometry(gridfile)',1)[1].split('    .result_stage <-',1)[0]
        script=tmp_path/'join.R'
        script.write_text('library(sf)\nlibrary(dplyr)\nsetwd('+json.dumps(str(tmp_path).replace('\\','/'))+')\n'
            'gridfile<-read.csv("grid.csv",colClasses=c(ID="character",cell_id="character"))\n'
            'final_data<-read.csv("result.csv",colClasses=c(point_id="character"))\n'
            'POINT_ID_COLUMN<-"ID"\npoint_attrs <- st_drop_geometry(gridfile)'+block+
            '\nwrite.csv(final_data,"joined.csv",row.names=FALSE)\n')
        proc=subprocess.run([exe,'--vanilla',str(script)],capture_output=True,text=True,timeout=60)
        assert proc.returncode==0,proc.stdout+proc.stderr
        actual=pd.read_csv(tmp_path/'joined.csv',dtype={'point_id':str,'cell_id':str})
    assert list(actual.point_id)==['00000001','00000003']
    assert list(actual.weight_ha)==[20.,50.]
    assert actual.cropland_ha.sum()==70
    assert actual.final_grain_production_kg.sum()==120000
    assert actual.cell_crop.eq(100).all()
    assert actual.samp_meth.eq('cropland_stratified').all()
    assert actual.known_frac.eq(.9).all()
