"""Exercise both driver preflight functions without launching the pipeline."""
import ast
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Optional

import pytest

from tests.helpers.discovery import find_rscript

ROOT = Path(__file__).resolve().parents[1]
UTILS = ROOT.parents[1] / "packages" / "cropmodel_data"


@pytest.mark.parametrize("language", ["python", "r"])
def test_driver_rejects_shifted_soil_cache(tmp_path, language):
    fixture_file = UTILS / "tests/fixtures/soil_mapping_rebuild.csv"
    if not (UTILS / "python" / "cropmodel_data" / "soil_validation.py").is_file() or not fixture_file.is_file():
        pytest.skip("updated shared cropmodel_data source checkout needed")
    from cropmodel_data import rebuild_soil_files_from_mapping, soil_file_issue
    records = rebuild_soil_files_from_mapping(
        fixture_file, tmp_path / "soil", "SSURGO")
    point = tmp_path / "00000001"
    point.mkdir()
    soil = point / "SOIL.SOL"
    shutil.copyfile(records.path.iloc[0], soil)

    if language == "python":
        tree = ast.parse((ROOT / "dssat_main_pipeline.py").read_text())
        node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "soil_input_issue")
        namespace = dict(os=os, Optional=Optional, soil_file_issue=soil_file_issue, DSSAT_RUN_DIR=str(tmp_path))
        exec(compile(ast.Module(body=[node], type_ignores=[]), "preflight", "exec"), namespace)
        check = lambda: namespace["soil_input_issue"]("00000001") or "OK"
    else:
        rscript = find_rscript()
        if rscript and subprocess.run([rscript, "--vanilla", "-e", "quit(status=if(requireNamespace('cropmodeldata',quietly=TRUE)) 0 else 1)"], capture_output=True).returncode:
            pytest.skip("installed cropmodeldata R package unavailable")
        if not rscript:
            pytest.skip("Rscript unavailable")
        code = '''args <- commandArgs(TRUE)
# Load the tested source revision, even if another version is installed.
library(cropmodeldata)
expressions <- parse(args[2])
env <- new.env()
for (expr in expressions) {
  if (is.call(expr) && identical(expr[[1]], as.name("<-")) &&
      identical(expr[[2]], as.name("soil_input_issue"))) eval(expr, env)
}
result <- env$soil_input_issue("00000001")
cat(if (is.null(result)) "OK" else result)
'''
        def check():
            import tempfile
            with tempfile.NamedTemporaryFile("w", suffix=".R", delete=False) as tf:
                tf.write(code)
                tf_path = tf.name
            try:
                proc = subprocess.run([rscript, "--vanilla", tf_path, str(UTILS),
                                       str(ROOT / "dssat_main_pipeline.R")], cwd=tmp_path,
                                      capture_output=True, text=True, timeout=60)
                assert proc.returncode == 0, proc.stderr
                return proc.stdout.strip()
            finally:
                if os.path.exists(tf_path):
                    os.unlink(tf_path)
    assert check() == "OK"
    lines = soil.read_text().splitlines()
    h = next(i for i, row in enumerate(lines) if row.startswith("@  SLB"))
    lines[h + 2] = " " + lines[h + 2]
    soil.write_text("\n".join(lines))
    assert "fixed-width" in check()
