"""Protect the packaged subfield experiment's geographic field columns."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PYTHON_ASSET = ROOT / "python/cropmodel_runtime/templates/RYAS8201.WHX"
R_ASSET = ROOT / "R/cropmodelruntime/inst/templates/RYAS8201.WHX"


@pytest.mark.parametrize("path", [PYTHON_ASSET, R_ASSET], ids=["python", "R"])
def test_rye_field_coordinates(path):
    lines = path.read_text().splitlines()
    headers = [i for i, line in enumerate(lines) if line.startswith("@L") and "XCRD" in line]
    assert len(headers) == 1
    row = lines[headers[0] + 1]
    assert row[2:18].strip() == "LONGITUDE"
    assert row[18:34].strip() == "LATITUDE"
    rendered = row.replace("LONGITUDE", f"{-93.62:9.3f}").replace("LATITUDE", f"{42.02:8.3f}")
    assert len(rendered) == len(row)
    assert float(rendered[2:18]) == -93.62
    assert float(rendered[18:34]) == 42.02
    assert rendered[34:] == row[34:]


def test_rye_native_assets_match():
    assert PYTHON_ASSET.read_bytes() == R_ASSET.read_bytes()
