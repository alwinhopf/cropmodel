import numpy as np
import pandas as pd
import pytest
from test_apsim_adapter import _cfg
from cropmodel_calibration.adapters.apsim import _format_value, _complete, parse_reports


@pytest.mark.parametrize('value,expected', [(True,'true'), (False,'false'), (1.,'true'), (0.,'false'), ('false','false')])
def test_boolean_parameter_rendering(value, expected):
    assert _format_value(value, {'apsim_type':'boolean'}) == expected


def test_invalid_parameter_values():
    with pytest.raises(ValueError, match='boolean'):
        _format_value('invalid', {'apsim_type':'boolean'})
    with pytest.raises(ValueError, match='finite'):
        _format_value(np.inf, {})


def test_nonfinite_output_is_incomplete(tmp_path):
    cfg = _cfg(tmp_path)
    pd.DataFrame({'Date':['2000-01-02'], 'LAI':[np.inf]}).to_csv(tmp_path/'candidate.Daily.csv', index=False)
    pd.DataFrame({'Yield':[20]}).to_csv(tmp_path/'candidate.Final.csv', index=False)
    rows, _ = parse_reports(tmp_path, 'candidate', cfg, 'E1', [1])
    assert not _complete(rows, cfg, [1])


@pytest.mark.parametrize('value', [np.inf, -np.inf, np.nan])
def test_nonfinite_integer_parameter_is_rejected(value):
    with pytest.raises(ValueError, match='finite'):
        _format_value(value, {'apsim_type':'integer'})


def test_sqlite_report_retains_precision_over_rounded_csv(tmp_path):
    import sqlite3
    from cropmodel_calibration.adapters.apsim import _read_report
    exact = 1.234567891
    with sqlite3.connect(tmp_path/'candidate.db') as connection:
        pd.DataFrame({'Date':['2000-01-02'], 'LAI':[exact]}).to_sql('Daily', connection, index=False)
    pd.DataFrame({'Date':['2000-01-02'], 'LAI':[round(exact, 3)]}).to_csv(tmp_path/'candidate.Daily.csv', index=False)
    assert _read_report(tmp_path, 'candidate', 'Daily').LAI.iloc[0] == exact
