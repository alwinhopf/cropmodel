import importlib
import importlib.metadata
import pytest

@pytest.mark.parametrize('module,attribute', [('forecast','forecast_lai'), ('cv','run_cross_validation'),
 ('engines.mcmc','run_mcmc'), ('engines.enkf','EnsembleKalmanFilter'), ('impact','run_impact_atlas')])
def test_inherited_calibration_features_are_owned_here(module, attribute):
    value = getattr(importlib.import_module('cropmodel_calibration.' + module), attribute)
    assert callable(value)
    assert value.__module__.startswith('cropmodel_calibration')

def test_distribution_needs_only_cropmodel_and_third_party_packages():
    requirements = importlib.metadata.requires('cropmodel-calibration')
    assert not any(r.lower().startswith(('dssat', 'cropmodelcalibrator')) for r in requirements)
