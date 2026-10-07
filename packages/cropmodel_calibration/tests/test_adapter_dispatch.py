"""Optional plugins must not silently fall back to DSSAT."""
import pytest
from cropmodel_calibration.adapters import model_adapter, model_platform


def test_dssat_requires_no_extension():
    assert model_adapter({}) is None
    assert model_adapter({'model': {'platform': 'dssat_csm'}}) is None


def test_unknown_adapter_fails_closed():
    with pytest.raises(ValueError, match='installed adapter'):
        model_adapter({'model': {'platform': 'not-a-crop-model'}})


@pytest.mark.parametrize('name', ['apsim', 'apsim-ng', 'apsimx', 'apsim_next_generation'])
def test_platform_aliases(name):
    assert model_platform({'model': {'platform': name}}) == 'apsim_ng'


def test_failed_runtime_task_uses_neutral_missing_output_penalty():
    from types import SimpleNamespace
    import pandas as pd
    from cropmodel_calibration.adapter import RuntimeAdapter
    observations=pd.DataFrame([dict(exp_id='case',treatment=1,variable='seed',kind='scalar',
        date=None,value=2000.,sigma=100.,weight=1.,unit='kg/ha')])
    results={'case':SimpleNamespace(status='error',simulated=pd.DataFrame())}
    residuals=RuntimeAdapter().residuals(results,observations,{'objective':{'missing_simulation_penalty':500.}})
    assert residuals.missing_simulation.tolist()==[True]
    assert residuals.resid.tolist()==[500.]
