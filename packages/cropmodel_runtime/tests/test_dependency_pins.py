import cropmodel_runtime
import pandas as pd
import importlib.metadata

def test_parser_is_owned_here_and_handles_nonfinite_dates():
    assert cropmodel_runtime.parse_summary.__module__.startswith('cropmodel_runtime')
    assert pd.isna(cropmodel_runtime.yyddd_to_date(float('inf')))

def test_distribution_has_no_old_repository_dependency():
    assert not any(r.lower().startswith(('dssat', 'cropmodelcalibrator')) for r in importlib.metadata.requires('cropmodel-runtime'))
