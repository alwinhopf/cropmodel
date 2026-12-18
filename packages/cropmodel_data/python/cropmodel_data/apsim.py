"""Stage neutral forcing onto a complete APSIM soil/management template.

The supplied soil must use the template's exact layers and explicitly supply crop
extraction and initial-water values. Unmeasured properties are never invented.
"""
import copy
import json
from pathlib import Path
import shutil
import numpy as np
from .providers import validate_soil, validate_weather, _numeric_frame
from .writers import apsim_physical, write_met


def stage_apsim_inputs(template_dir, entrypoint, weather, soil, output_dir, *,
                       latitude, longitude, soil_path, weather_path, crop='Wheat',
                       tav=None, amp=None):
    from .bundles import _node
    from .bundles import inside, tree_digest, atomic_json
    source=Path(template_dir).resolve();out=Path(output_dir).resolve()
    if out==source or out.is_relative_to(source):
        raise ValueError('Output must be outside the source template')
    if out.exists():raise FileExistsError(out)
    if not (-90<=latitude<=90 and -180<=longitude<=180):raise ValueError('Invalid coordinates')
    weather=validate_weather(weather);soil=validate_soil(soil)
    tree=json.loads(inside(source,entrypoint).read_text(encoding="utf-8"))
    node=_node(tree,soil_path);physical=_node(tree,soil_path+'/Physical')
    cropnode=_node(tree,soil_path+'/Physical/'+crop+'Soil')
    organic=_node(tree,soil_path+'/Organic');water=_node(tree,soil_path+'/Water')
    required=['air_dry','crop_ll','crop_kl','crop_xf','initial_water']
    if set(required)-set(soil):
        raise ValueError('Explicit air_dry, crop_ll, crop_kl, crop_xf and initial_water are required')
    soil=_numeric_frame(soil,required)
    if not np.isfinite(soil[required].to_numpy(float)).all():
        raise ValueError('Explicit air_dry, crop_ll, crop_kl, crop_xf and initial_water are required')
    native=apsim_physical(soil)
    thickness=native['Thickness']
    if not np.array_equal(physical['Thickness'],thickness):
        raise ValueError('Soil layers must match the full template; remap all state arrays explicitly')
    for component in node.get('Children',[]):
        if 'Thickness' in component and not np.array_equal(component['Thickness'],thickness):
            raise ValueError('Template state layers differ from physical soil layers')
    if ((soil.air_dry<0)|(soil.air_dry>soil.ll15)|(soil.crop_ll<soil.ll15-1e-3)|
        (soil.crop_ll>=soil.dul)|(soil.crop_kl<0)|(soil.crop_kl>1)|
        (soil.crop_xf<0)|(soil.crop_xf>1)|(soil.initial_water<soil.air_dry)|
        (soil.initial_water>soil.sat)).any():raise ValueError('Inconsistent crop extraction or initial soil water')
    if organic.get('CarbonUnits',0)!=0:raise ValueError('Template must express organic carbon in total percent')
    physical.update(native);physical['AirDry']=soil.air_dry.tolist()
    for prop,col in [('LL','crop_ll'),('KL','crop_kl'),('XF','crop_xf')]:cropnode[prop]=soil[col].tolist()
    organic['Carbon']=soil.soc_percent.tolist()
    water['InitialValues']=soil.initial_water.tolist()
    water['InitialPAWmm']=float(np.dot(soil.initial_water-soil.ll15,thickness))
    node['Latitude']=latitude;node['Longitude']=longitude
    # Source-description metadata remains attached, but no claim of a measured cell soil is made.
    node['Comments']=(node.get('Comments') or '')+'; Staged scenario soil: see input-provenance.json.'
    _node(tree,weather_path)['FileName']='cell.met'
    tree_digest(source) # reject untracked symlink inputs before any staging
    shutil.copytree(source,out)
    write_met(weather,inside(out,entrypoint).parent/'cell.met',latitude,longitude,tav=tav,amp=amp)
    inside(out,entrypoint).write_text(json.dumps(tree,indent=2,allow_nan=False), encoding="utf-8")
    atomic_json(out/'input-provenance.json',{'weather':weather.attrs.get('provenance',{}),
        'soil':soil.attrs.get('provenance',{}),'coordinates':[longitude,latitude],
        'preserved_template_properties':['chemistry','nitrogen','carbon partitions','management','hydraulic conductivity'],
        'soil_layer_policy':'exact template layers; explicit crop extraction and initial water'})
    return out
