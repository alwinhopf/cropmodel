import pandas as pd
import sys
import math
import pytest
from types import SimpleNamespace
from cropmodel_calibration.adapter import RuntimeAdapter, normalized


def test_two_harvests_in_one_year_keep_dates_when_scored():
    records=[dict(task_id='site',simulation='1',treatment='1',cycle='2000',kind='event',date=d,
                  variable='yield',value=v,unit='kg/ha') for d,v in [('2000-06-01',10),('2000-10-01',20)]]
    ids={('1','1','2000'):1}
    observations=normalized(records,ids)
    simulated=observations.copy(); simulated['value']=[11,22]
    residuals=RuntimeAdapter().residuals({'site':SimpleNamespace(simulated=simulated)},observations, {})
    assert residuals['resid'].tolist() == [1,2]


@pytest.mark.parametrize('method', ['lhs','glue','smc_pf','mcmc','dream','es_mda','bayesopt',
                                   'abc_smc','history','nelder_mead','de','cmaes','surrogate','nsga2'])
def test_daycent_uses_every_shared_estimator(tmp_path, method):
    from cropmodel_runtime import RunSpec
    from cropmodel_calibration import calibrate_specs
    template=tmp_path/'native';template.mkdir()
    (template/'experiment.sch').write_text('fixture')
    (template/'crop.100').write_text('C6 corn\n2.5 PRDX(1)\n')
    script=template/'model.py'
    script.write_text("from pathlib import Path\n"
        "v=float(Path('crop.100').read_text().splitlines()[1].split()[0])\n"
        "Path('simulation.bin').write_bytes(b'fixture')\n"
        "Path('harvest.csv').write_text('time,dayofyr,cgrain\\n2000.5,180,'+str(v)+'\\n')\n"
        "print('Execution success.')\n")
    p=dict(name='growth',lower=1.,upper=3.,start=2.,target=dict(file='crop.100',field='PRDX(1)',code='C6'))
    spec=RunSpec('daycent','site',str(template),'experiment.sch',[sys.executable,str(script)],
        [dict(kind='event',variable='yield',table='harvest.csv',column='cgrain',date_column='date',cycle_column='year',unit='g C/m2')],
        parameters=[p],metadata={'site_id':'site'})
    obs=[dict(task_id='site',simulation='1',treatment='1',cycle='2000',kind='event',date='2000-06-28',
              variable='yield',value=2.,sigma=1.,unit='g C/m2')]
    settings={'bayesian':dict(n_particles=4,n_steps=2,n_chains=6,n_walkers=4,n_generations=2,burn_in=0,
        ensemble_size=4,iterations=1,n_init=4,n_iter=1,batch_size=1,waves=1,n=4,oversample=1,min_accept=1),
        'surrogate':dict(n_train=4,n_candidates=8,top_k=1), 'multiobjective':dict(pop_size=4,n_gen=1)}
    fit=calibrate_specs([spec],obs,[p],tmp_path/'cache',method=method,n=4,workers=1,
                        maxiter=1,popsize=4,engine_options=settings)
    assert math.isfinite(fit['training_score']) and 1 <= fit['best_theta']['growth'] <= 3
