"""Independent JSON bridge for the cropmodeldata R package."""
import json
from pathlib import Path
import sys
from .serialization import clean

def dispatch(request):
    if request["action"] != "data": raise ValueError("Unknown data action")
    args = request["args"]
    import cropmodel_data
    import pandas as pd
    allowed = {'repair_input_dataset', 'audit_input_quality', 'repair_input_quality', 'fill_soil_hydraulics', 'predict_soil_hydraulics', 'download_soilgrids_cache', 'read_dssat_weather', 'read_dssat_soil', 'weather_to_met',
               'nasa_power', 'soilgrids', 'stage_apsim_inputs', 'read_soil_csv',
               'validate_weather', 'validate_soil', 'write_met', 'write_wth',
               'apsim_physical', 'dssat_soil_layers', 'validate_daycent_weather',
               'write_daycent_weather', 'read_daycent_weather', 'validate_daycent_soil',
               'write_daycent_soil', 'read_daycent_soil', 'daycent_soil_from_profile',
               'update_daycent_site', 'stage_daycent_inputs', 'refine_daycent_soil'}
    if args['name'] not in allowed: raise ValueError('Unknown data operation')
    arguments = args['arguments']
    for name in ('weather', 'soil', 'df'):
        if name in arguments:
            arguments[name] = pd.DataFrame(arguments[name])
            provenance = arguments.pop(name + '_provenance', {}) or {}
            if not isinstance(provenance, dict): raise ValueError('Provenance must be an object')
            arguments[name].attrs['provenance'] = provenance
    value = getattr(cropmodel_data, args['name'])(**arguments)
    if isinstance(value, pd.DataFrame):
        return {'records': value.to_dict('records'), 'columns': list(value.columns), 'dtypes': {k: str(v) for k,v in value.dtypes.items()}, 'provenance': value.attrs.get('provenance', {})}
    return value

if __name__ == "__main__":
    result = dispatch(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    Path(sys.argv[2]).write_text(json.dumps(clean(result), allow_nan=False), encoding="utf-8")
