import pytest
from cropmodel_data.provider_retry import provider_retry, ProviderConnectivityError


def test_default_budget_and_cap():
    calls, waits = [], []
    def unavailable():
        calls.append(1)
        raise OSError("SSL connection reset")
    with pytest.raises(ProviderConnectivityError, match="SSL connection reset"):
        provider_retry(unavailable, sleep=waits.append)
    assert len(calls) == 5
    assert waits == [5, 10, 20, 40]
    waits.clear()
    with pytest.raises(ProviderConnectivityError):
        provider_retry(unavailable, attempts=4, delay_seconds=50, sleep=waits.append)
    assert waits == [50, 60, 60]


def test_nontransient_and_invalid_budget():
    waits = []
    def invalid():
        raise ValueError("invalid variable name")
    with pytest.raises(ValueError, match="invalid variable"):
        provider_retry(invalid, sleep=waits.append)
    assert waits == []
    for kwargs in ({"attempts": 0}, {"attempts": 1.5}, {"delay_seconds": -1},
                   {"max_delay_seconds": float("nan")}):
        with pytest.raises(ValueError, match="Retry attempts"):
            provider_retry(lambda: None, **kwargs)


def test_nasa_fetch_uses_shared_budget(monkeypatch):
    from cropmodel_data import weather_nasapower as nasa
    calls, waits = [], []
    def reset(*args, **kwargs):
        calls.append(1)
        raise OSError("SSL connection reset")
    monkeypatch.setattr(nasa.requests, 'get', reset)
    monkeypatch.setattr(nasa.time, 'sleep', waits.append)
    with pytest.raises(ProviderConnectivityError):
        nasa._fetch_nasa_power(32, -90, '20010101', '20011231')
    assert len(calls) == 5
    assert waits == [5, 10, 20, 40]
