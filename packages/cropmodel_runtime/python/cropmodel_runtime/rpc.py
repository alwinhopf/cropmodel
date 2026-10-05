"""JSON bridge for the R API; execution and calibration share one implementation."""
import dataclasses
import json
import math
from pathlib import Path
import sys
from .core import RunSpec, RunResult, run, run_grid


def dispatch(request):
    action=request['action'];args=request['args']
    if action=='run':
        return dataclasses.asdict(run(RunSpec(**args['spec']),args['cache_dir']))
    if action=='run_grid':
        return [dataclasses.asdict(r) for r in run_grid([RunSpec(**s) for s in args['specs']],args['cache_dir'],args.get('workers',1))]
    if action == 'data':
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
    from cropmodel_calibration import calibrate, score, leave_one_site_out
    if action=='score':
        return score([RunResult(**r) for r in args['results']],args['observations'])
    if action in ('calibrate','leave_one_site_out'):
        args['specs']=[RunSpec(**s) for s in args['specs']]
        return (calibrate if action=='calibrate' else leave_one_site_out)(**args)
    raise ValueError('Unknown bridge action: '+action)


from cropmodel_data.serialization import clean


if __name__=='__main__':
    result=dispatch(json.loads(Path(sys.argv[1]).read_text()))
    Path(sys.argv[2]).write_text(json.dumps(clean(result),allow_nan=False))
