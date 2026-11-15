"""Offline regression for the direct GridMET archive returning HTTP 404."""
from unittest.mock import Mock

import numpy as np
import pytest
import requests
import xarray as xr

from cropmodel_data import weather_gridmet as gridmet


@pytest.mark.parametrize("abbrev", gridmet._GRIDMET_VARS.values())
@pytest.mark.parametrize("primary", ["valid", "404", "corrupt"])
def test_gridmet_download_fallback(tmp_path, monkeypatch, abbrev, primary):
    source = tmp_path / "source.nc"
    xr.Dataset({abbrev: (("day", "lat", "lon"), np.ones((1, 1, 1)))}).to_netcdf(source)
    payload = source.read_bytes()
    dest = tmp_path / f"{abbrev}_2010.nc"
    url = gridmet._GRIDMET_BASE_URL + dest.name
    urls = []

    def get(request_url, **kwargs):
        urls.append(request_url)
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        if len(urls) == 1 and primary == "404":
            response.raise_for_status.side_effect = requests.HTTPError("404 Client Error")
        response.iter_content.return_value = [
            b"not netcdf" if len(urls) == 1 and primary == "corrupt" else payload
        ]
        return response

    monkeypatch.setattr(gridmet.requests, "get", get)
    assert gridmet._download_gridmet_nc(url, str(dest), abbrev)
    assert gridmet._validate_gridmet_nc(str(dest), abbrev)
    assert not (tmp_path / (dest.name + ".tmp")).exists()
    expected = [url]
    if primary != "valid":
        expected.append(
            f"https://thredds.northwestknowledge.net/thredds/fileServer/MET/{abbrev}/{dest.name}"
        )
    assert urls == expected


def test_both_endpoints_fail_without_publishing_cache(tmp_path, monkeypatch):
    get = Mock(side_effect=requests.HTTPError("404 Client Error"))
    monkeypatch.setattr(gridmet.requests, "get", get)
    dest = tmp_path / "tmmn_2010.nc"
    assert not gridmet._download_gridmet_nc(
        gridmet._GRIDMET_BASE_URL + dest.name, str(dest), "tmmn"
    )
    assert get.call_count == 2
    assert not dest.exists()
    assert not (tmp_path / (dest.name + ".tmp")).exists()
