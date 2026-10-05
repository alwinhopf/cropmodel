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
    allowed = {'read_dssat_weather', 'read_dssat_soil', 'weather_to_met',
               'nasa_power', 'soilgrids', 'stage_apsim_inputs', 'read_soil_csv',
               'validate_weather', 'validate_soil', 'write_met', 'write_wth',
               'apsim_physical', 'dssat_soil_layers'}
    if args['name'] not in allowed: raise ValueError('Unknown data operation')
    arguments = args['arguments']
    for name in ('weather', 'soil', 'df'):
        if name in arguments:
            arguments[name] = pd.DataFrame(arguments[name])
            arguments[name].attrs['provenance'] = arguments.pop(name + '_provenance', {})
    value = getattr(cropmodel_data, args['name'])(**arguments)
    if isinstance(value, pd.DataFrame):
        return {'records': value.to_dict('records'), 'provenance': value.attrs.get('provenance', {})}
    return value

if __name__ == "__main__":
    result = dispatch(json.loads(Path(sys.argv[1]).read_text()))
    Path(sys.argv[2]).write_text(json.dumps(clean(result), allow_nan=False))
