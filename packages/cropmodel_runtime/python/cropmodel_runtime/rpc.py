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
    if action in ('run_daycent_study', 'prepare_daycent_study', 'execute_daycent_manifest'):
        from . import daycent_study
        return getattr(daycent_study, action)(**args)
    if action in ('write_daycent_schedule', 'daycent_mapping', 'read_daycent_report', 'clone_daycent_crop'):
        from . import daycent
        function = daycent.read_report if action == 'read_daycent_report' else getattr(daycent, action)
        result = function(**args)
        if action == 'read_daycent_report': return result.to_dict('records')
        return result
    if action == 'data':
        from cropmodel_data.rpc import dispatch as data_dispatch
        return data_dispatch(request)
    try:
        from cropmodel_calibration import calibrate, score, leave_one_site_out
    except ImportError as exc:
        raise ImportError("Calibration RPC actions require cropmodel-calibration to be installed.") from exc
    if action=='score':
        return score([RunResult(**r) for r in args['results']],args['observations'])
    if action in ('calibrate','leave_one_site_out'):
        args['specs']=[RunSpec(**s) for s in args['specs']]
        return (calibrate if action=='calibrate' else leave_one_site_out)(**args)
    raise ValueError('Unknown bridge action: '+action)


from cropmodel_data.serialization import clean


if __name__=='__main__':
    result=dispatch(json.loads(Path(sys.argv[1]).read_text(encoding='utf-8')))
    Path(sys.argv[2]).write_text(json.dumps(clean(result),allow_nan=False), encoding='utf-8')
