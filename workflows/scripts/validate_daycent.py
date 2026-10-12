"""Real, external revision-491 integration check on the calling OS.

Uses a short synthetic initialization, not a scientifically equilibrated soil.
Never bundles model binaries/parameter files or changes the supplied installation.
"""
import argparse
from dataclasses import asdict, replace
import json
from pathlib import Path
import subprocess
import os
import sys


def validate(installation, output, rscript=None, methods=('lhs',), workers=2):
    from cropmodel_runtime import (run_daycent_study, RunSpec, run, daycent_mapping)
    from cropmodel_calibration import calibrate_specs, leave_one_site_out
    source, output = Path(installation).resolve(), Path(output).resolve()
    if output.exists(): raise FileExistsError('Use a fresh validation directory')
    output.mkdir(parents=True)
    platform = 'Windows' if sys.platform == 'win32' else 'MacOS' if sys.platform == 'darwin' else 'Linux'
    ext = '.exe' if platform == 'Windows' else ''
    native = source / f'{platform}_Version_491'
    executable = native / ('DDcentEVI_rev491'+ext)
    extractor = native / ('DDlist100_rev491'+ext)
    # Linux and Windows examples have the same input format. Prefer the OS twin.
    template = source / ('WoosterExampleWIN' if platform == 'Windows' else 'WoosterExampleLinux')
    rotation = [dict(year=1,day=136,operation='crop',code='C6'),dict(year=1,day=136,operation='plant'),
                dict(year=1,day=136,operation='fertilize',code='(16.5N,1.0F)'),
                dict(year=1,day=289,operation='last'),dict(year=1,day=289,operation='harvest',code='G')]
    schedules=[]
    for name, start, end in [('eq',1,3),('history',1960,1961),('experiment',1962,1963)]:
        schedules.append(dict(file=name+'.sch',header_template=str(template/'wooster_cb_nt_blk1.sch'),
            start_year=start,end_year=end,repeat_years=1,site_file='wooster_site.100',weather_choice='F',
            events=rotation,output_prefix=name, outfiles='few_outfiles.in' if name=='experiment' else 'no_outfiles.in'))
    mappings=[daycent_mapping('yield','harvest.csv','cgrain','g C/m2','event',carbon_fraction=.45,date_column='date'),
              daycent_mapping('n2o_n','year_summary.out','N2Oflux','g N/m2','seasonal'),
              daycent_mapping('soil_organic_carbon','stocks.lis','somsc','g C/m2','seasonal',soc_depth_cm=20,
                              filter={'year':1963})]
    parameter=dict(name='corn_productivity',lower=2.3,upper=2.7,start=2.5,
                   target=dict(file='crop.100',field='PRDX(1)',code='C6'))
    cfg=dict(output_dir=str(output/'study'),template_dir=str(template),executable=str(executable),
        site_file='wooster_site.100',weather_file='forcing.wth',longitude_convention='west_positive',
        points=[dict(site_id='cell1',latitude=40.8,longitude=-82),dict(site_id='cell2',latitude=40.85,longitude=-82.05)],
        weather=dict(format='daycent',path=str(template/'wooster_prism.wth')),
        soil=dict(format='daycent',path=str(template/'soils.in')),schedules=schedules,mappings=mappings,
        parameters=[parameter],workers=workers,timeout=300,
        options=dict(continuous=True,list_executable=str(extractor),
                     list_reports=[dict(output_prefix='stocks',variables_file='few_outvars.txt')]))
    config_path=output/'study.json'; config_path.write_text(json.dumps(cfg,indent=2))
    study=run_daycent_study(config_path)
    if study['failed'] or study['successful'] != 2:
        raise RuntimeError('Real grid failed: '+json.dumps(study))
    manifest=json.loads(Path(study['manifest']).read_text())
    specs=[RunSpec(**s) for s in manifest['specs']]
    results=[run(s,manifest['cache_dir']) for s in specs]
    assert all(r.status=='cached' for r in results)
    # Keep all results mapped during calibration, but score only yields.
    observations=[dict(row,sigma=100) for r in results for row in r.records if row['variable']=='yield']
    fits={}
    for method in methods:
        options={}
        if method=='mcmc': options=dict(engine_options={'bayesian':{'n_iter':8,'burn_in':2}})
        fit=calibrate_specs(specs,observations,[parameter],output/'calibration',method=method,n=3,
                            workers=workers,maxiter=1,popsize=3,**options)
        fits[method]={'best_theta':fit['best_theta'],'training_score':fit['training_score']}
    folds=leave_one_site_out(specs,observations,[parameter],output/'holdout',method='lhs',n=2,workers=workers)
    bridge=None
    if rscript:
        rscript=Path(rscript).resolve()
        if not rscript.is_file(): raise FileNotFoundError(rscript)
        script=output/'bridge.R'
        script.write_text('library(cropmodelruntime)\nlibrary(cropmodelcalibration)\n'
            'a <- commandArgs(TRUE)\nm <- jsonlite::read_json(a[1], simplifyVector=FALSE)\n'
            f'r <- run_grid(m$specs, m$cache_dir, workers={workers}L)\n'
            'stopifnot(all(vapply(r,function(x) x$status %in% c("success","cached"),logical(1))))\n'
            f'r <- run_grid(m$specs, m$cache_dir, workers={workers}L)\n'
            'stopifnot(all(vapply(r,function(x) x$status == "cached",logical(1))))\n'
            'o <- jsonlite::read_json(a[2],simplifyVector=FALSE)\n'
            'p <- m$specs[[1]]$parameters\n'
            f'fit <- calibrate_specs(m$specs,o,p,a[3],method="lhs",n=2L,workers={workers}L)\n'
            'stopifnot(is.finite(fit$training_score))\ncat("DayCent R execution/calibration passed\\n")\n')
        obs_path=output/'observations.json'; obs_path.write_text(json.dumps(observations))
        env=dict(os.environ,CROPMODEL_PYTHON=sys.executable)
        call=subprocess.run([str(rscript),'--vanilla',str(script),study['manifest'],str(obs_path),str(output/'r-calibration')],env=env,text=True,capture_output=True,timeout=300)
        (output/'r-bridge.log').write_text(call.stdout+call.stderr)
        if call.returncode: raise RuntimeError('R bridge failed; see r-bridge.log')
        bridge='passed real grid execution and LHS calibration'
    summary={'platform':platform,'study':study,'cache':'passed','calibration':fits,'site_holdout':folds,
             'r_bridge':bridge,'scientific_validation':False,'initialization':'short synthetic chain'}
    (output/'validation.json').write_text(json.dumps(summary,indent=2))
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('installation');parser.add_argument('output');parser.add_argument('--rscript')
    parser.add_argument('--methods',nargs='+',default=['lhs'])
    parser.add_argument('--workers',type=int,default=2)
    args=parser.parse_args()
    print(json.dumps(validate(args.installation,args.output,args.rscript,args.methods,args.workers),indent=2))


if __name__=='__main__': main()
