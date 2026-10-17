import json
import geopandas as gpd
from shapely.geometry import Point,box
from pyproj import Transformer
import pytest
from cropmodel_data.sampling_records import read_sampling_record,write_sampling_record,constrain_candidates,sampling_provenance
from cropmodel_data.spatial_fallback import spatial_fallback_provider,record_provider_outcome
from test_spatial_fallback import profile
from cropmodel_data.soil_polaris import _format_dssat_sol_file


def test_nominal_and_cached_recovery_provenance_survive_reuse(tmp_path):
    grid=gpd.GeoDataFrame({'ID':['00000001'],'cell_id':['00000001'],'samp_meth':['nearest_cropland']},geometry=[Point(-85,32)],crs=4326)
    calls=[]
    def provider(gridfile,output_sol_dir,id_col):
        calls.append(1)
        if len(calls)==1:return
        if (tmp_path/'00000001.SOL').exists():return
        p=gridfile.geometry.iloc[0]
        _format_dssat_sol_file(profile(lon=p.x,lat=p.y),output_sol_dir)
    wrapper=spatial_fallback_provider(provider,dict(enabled=True,mode='nearest_valid',max_distance_m=100,search_step_m=50,record_provenance=True))
    wrapper(grid,str(tmp_path),'ID')
    first=read_sampling_record(tmp_path,'00000001','.SOL')
    assert first['fallback_applied'] is True and first['fallback_distance_m']==50
    assert first['requested_longitude']==-85 and first['status']=='success'
    wrapper(grid,str(tmp_path),'ID')
    assert read_sampling_record(tmp_path,'00000001','.SOL')==first
    # The record is tied to the actual fixed-width file; unrelated replacements invalidate it.
    with (tmp_path/'00000001.SOL').open('a') as f:f.write('\n')
    assert read_sampling_record(tmp_path,'00000001','.SOL') is None


def test_legacy_cache_is_unknown_not_claimed_nominal(tmp_path):
    grid=gpd.GeoDataFrame({'ID':['00000001']},geometry=[Point(-85,32)],crs=4326)
    _format_dssat_sol_file(profile(),str(tmp_path))
    def provider(gridfile,output_sol_dir,id_col):pass
    wrapper=spatial_fallback_provider(provider,dict(enabled=False,record_provenance=True))
    wrapper(grid,str(tmp_path),'ID')
    rec=read_sampling_record(tmp_path,'00000001','.SOL')
    assert rec['status']=='cached_unknown' and rec['sampled_latitude'] is None and rec['fallback_applied'] is None


def test_nominal_success_and_service_failure(tmp_path):
    grid=gpd.GeoDataFrame({'ID':['00000001']},geometry=[Point(-85,32)],crs=4326)
    def provider(gridfile,output_sol_dir,id_col):_format_dssat_sol_file(profile(),output_sol_dir)
    spatial_fallback_provider(provider,dict(enabled=False,record_provenance=True))(grid,str(tmp_path),'ID')
    rec=read_sampling_record(tmp_path,'00000001','.SOL')
    assert rec['fallback_applied'] is False and rec['sampled_latitude']==32
    (tmp_path/'00000001.SOL').unlink()
    calls=[]
    def failure(gridfile,output_sol_dir,id_col):
        calls.append(1);record_provider_outcome(output_sol_dir,'00000001','retryable','HTTP 500')
    spatial_fallback_provider(failure,dict(enabled=True,mode='nearest_valid'))(grid,str(tmp_path),'ID')
    assert len(calls)==1
    assert read_sampling_record(tmp_path,'00000001','.SOL')['status']=='retryable'
    assert sampling_provenance(tmp_path,['00000001'],'soil').soil_status.iloc[0]=='retryable'


def test_candidates_stay_in_original_support(tmp_path):
    support=gpd.GeoDataFrame({'point_id':['00000001']},geometry=[box(-85.01,31.99,-85,32.01)],crs=4326)
    path=tmp_path/'cells.gpkg';support.to_file(path,layer='sample_support')
    candidates=[(-85.005,32,50),(-84.995,32,50)]
    result=constrain_candidates(candidates,{},'00000001',dict(cell_file=str(path)))
    assert result==[candidates[0]]
    with pytest.raises(ValueError,match='Missing/duplicate'):
        constrain_candidates(candidates,{},'absent',dict(cell_file=str(path)))
