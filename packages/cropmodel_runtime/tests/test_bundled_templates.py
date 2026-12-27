"""Bundled FileX templates must be complete, consistent and the same in both languages."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / "python/cropmodel_runtime/templates"
R = ROOT / "R/cropmodelruntime/inst/templates"
SEQUENCES = ["CARINATA1984", "CARINATA1985", "CARINATA1986"] + [
    f"{prefix}{stage}" for prefix in ("STG", "IRSTG", "RFSTG") for stage in range(3)]
# Section of each factor in the treatment table, in column order (CU ... SM).
SECTIONS = ["*CULTIVARS", "*FIELDS", "*SOIL ANALYSIS", "*INITIAL CONDITIONS", "*PLANTING", "*IRRIGATION",
            "*FERTILIZERS", "*RESIDUES", "*CHEMICAL", "*TILLAGE", "*ENVIRONMENT", "*HARVEST", "*SIMULATION"]


def _sections(path):
    sections, current = {}, None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("*"):
            current = sections.setdefault(line, [])
        elif current is not None and line[:2].strip().isdigit():
            current.append(line)
    return sections


def _levels(sections, title):
    return {int(line[:2]) for name, lines in sections.items() if name.startswith(title) for line in lines}


def test_python_and_r_bundle_the_same_files():
    python, r = ({p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()} for folder in (PYTHON, R))
    assert sorted(python) == sorted(r)
    assert [name for name in python if python[name] != r[name]] == []


@pytest.mark.parametrize("name", SEQUENCES)
def test_sequence_template_defines_every_level_it_uses(name):
    sections = _sections(PYTHON / f"{name}.SQX")
    rows = next(lines for title, lines in sections.items() if title.startswith("*TREATMENTS"))
    levels = [_levels(sections, title) for title in SECTIONS]
    phases = {}
    for row in rows:
        phases.setdefault(int(row[:2]), []).append(int(row[2:4]))
        used = [int(value) for value in row[34:].split()]
        assert len(used) == len(SECTIONS), row
        assert [(title, value) for title, value, defined in zip(SECTIONS, used, levels)
                if value and value not in defined] == [], row
    assert sorted(phases) == list(range(1, len(phases) + 1))
    assert all(numbers == [1, 2, 3, 4, 5, 6] for numbers in phases.values())


def test_carinata_fallow_is_not_tilled():
    rows = next(lines for title, lines in _sections(PYTHON / "CARINATA1984.SQX").items()
                if title.startswith("*TREATMENTS"))
    fallow = [row for row in rows if "Fallow" in row]
    assert fallow and all(int(row[34:].split()[9]) == 0 for row in fallow)


def test_maize_cold_days_are_an_integer():
    """DSSAT 4.8.6 reads columns 86-90 as an integer and stops on 15.0."""
    lines = (PYTHON / "MZCER048.ECO").read_text(encoding="utf-8").splitlines()
    rows = [line for line in lines if line.startswith(("IB", "DFAULT"))]
    assert len(rows) == 5
    assert all(line[85:90] == "   15" for line in rows)
