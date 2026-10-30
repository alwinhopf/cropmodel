import geopandas as gpd
import pytest
from shapely.geometry import Point, box
from cropmodel_runtime.engine import load_existing_points


def test_sampling_ids_and_support_survive_loading(tmp_path):
    source = tmp_path / 'samples.shp'
    gpd.GeoDataFrame({'ID':['00000002','00000054']}, geometry=[Point(-85,30),Point(-84,31)], crs=4326).to_file(source)
    support = source.with_suffix('.cells.gpkg')
    gpd.GeoDataFrame({'point_id':['00000002','00000054']}, geometry=[box(-86,29,-85,30),box(-85,30,-84,31)],crs=4326).to_file(support,layer='sample_support')
    source.with_suffix('.sampling.json').write_text('{"version":1}')
    dest=tmp_path/'loaded.shp'
    result=load_existing_points(str(source),str(dest))
    assert result.ID.tolist()==['00000002','00000054']
    assert dest.with_suffix('.cells.gpkg').read_bytes()==support.read_bytes()
    assert dest.with_suffix('.sampling.json').read_bytes()==source.with_suffix('.sampling.json').read_bytes()
    source.with_suffix('.sampling.json').unlink()
    with pytest.raises(ValueError,match='both cell support'):
        load_existing_points(str(source),str(dest))
