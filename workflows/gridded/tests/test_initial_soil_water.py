"""Initial soil water taken from each soil, and the soil-analysis switch."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.helpers.discovery import find_rscript

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python_scripts"))
from initial_soil_water import initial_water_fractions, read_water_limits, set_initial_soil_water  # noqa: E402

SOL = """*00000001   TEST
@  SLB  SLMH  SLLL  SDUL  SSAT
   10    Ap  .100  .300  .450
   40    Bw  .200  .400  .450
"""
FILEX = """*INITIAL CONDITIONS
@C   PCR ICDAT  ICRT
 1    MZ 82056   100
@C  ICBL  SH2O  SNH4  SNO3
 1     5  .086    .5    .1
 1    20  .086    .5    .1
 1    90  .400    .5    .1
@C   PCR ICDAT  ICRT
 2    MZ 82056   100
@C  ICBL  SH2O  SNH4  SNO3
 2    10  .200    .5    .1
*PLANTING DETAILS
@P PDATE
 1 82057
"""


@pytest.fixture
def sol(tmp_path):
    path = tmp_path / "SOIL.SOL"
    path.write_text(SOL, encoding="utf-8")
    return path


def _r(code, tmp_path):
    rscript = find_rscript()
    if not rscript:
        pytest.skip("Rscript is not available")
    script = tmp_path / "check.R"
    script.write_text(f"source({json.dumps(str(ROOT / 'r_scripts/initial_soil_water.R'))})\n{code}", encoding="utf-8")
    done = subprocess.run([rscript, "--vanilla", str(script)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_water_is_a_fraction_of_each_soils_own_range(sol):
    assert read_water_limits(sol) == [(10, .1, .3), (40, .2, .4)]
    lines = set_initial_soil_water(FILEX, sol, 0.5).splitlines()
    # 5-20 cm spans both layers (5 and 10 cm); below 40 cm the last layer continues.
    assert [line[8:14] for line in lines[4:7]] == [" 0.200", " 0.267", " 0.300"]
    assert lines[4][:8] + lines[4][14:] == FILEX.splitlines()[4][:8] + FILEX.splitlines()[4][14:]
    assert lines[-1] == " 1 82057"


def test_one_fraction_per_level_and_round_trip(sol):
    text = set_initial_soil_water(FILEX, sol, [1.0, 0.25])
    assert initial_water_fractions(text, sol) == pytest.approx([1.0, 0.25], abs=0.01)
    assert initial_water_fractions(FILEX, sol)[1] == pytest.approx(0.5)


@pytest.mark.parametrize("fraction", [1.5, -0.1, []])
def test_impossible_fractions_are_errors(sol, fraction):
    with pytest.raises(ValueError):
        set_initial_soil_water(FILEX, sol, fraction)


def test_r_twin_matches(sol, tmp_path):
    source = tmp_path / "x.MZX"
    source.write_text(FILEX, encoding="utf-8")
    out = _r(f"""x <- readLines({json.dumps(str(source))}); s <- {json.dumps(str(sol))}
writeLines(set_initial_soil_water(x, s, c(0.37, 0.8)))
cat("FRACTIONS", format(initial_water_fractions(x, s), digits = 12), "\\n")""", tmp_path)
    text, fractions = out.split("FRACTIONS")
    assert text == set_initial_soil_water(FILEX, sol, [0.37, 0.8])
    assert [float(v) for v in fractions.split()] == pytest.approx(initial_water_fractions(FILEX, sol))


def test_validation_switches_the_soil_analysis_off(tmp_path):
    text = (ROOT / "validate_against_observed.R").read_text(encoding="utf-8")
    start = text.index("drop_soil_analysis <- function")
    block = text[start:text.index("\n}\n", start) + 3]
    out = _r(block + '''
x <- c("*TREATMENTS",
       "@N R O C TNAME.................... CU FL SA IC MP MI MF MR MC MT ME MH SM",
       " 1 1 0 0 RAINFED LOW NITROGEN       1  1  1  1  1  1  1  1  0  0  0  0  1",
       "*CULTIVARS", " 1 MZ IB0035")
cat(drop_soil_analysis(x), sep = "\\n")''', tmp_path).splitlines()
    assert out[2] == " 1 1 0 0 RAINFED LOW NITROGEN       1  1  0  1  1  1  1  1  0  0  0  0  1"
    assert out[4] == " 1 MZ IB0035"
