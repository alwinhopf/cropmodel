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


@pytest.mark.parametrize("language", ["python", "r"])
def test_apply_soil_repairs_respects_toggle_and_cleans_sols(tmp_path, language):
    from cropmodel_data.input_quality import audit_input_quality, repair_input_quality

    sol_dir = tmp_path / "indiv"
    sol_dir.mkdir()
    indiv = sol_dir / "00000001.SOL"
    combined = tmp_path / "combined.SOL"
    raw_profile = (
        "*SOILS: test\n\n"
        "*00000001    SSURGO      -99     150 SSURGO Alderman profile\n"
        "@SITE        COUNTRY          LAT     LONG SCS FAMILY\n"
        " 00000001    World            28.427   -99.055 \n"
        "@ SCOM  SALB\n"
        "    BN   .13\n"
        "@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF\n"
        "     5 Oa or  .120  .250  .255  0.01  1.20   -99  1.50  80.0  30.0    99\n"
        "    20     C  .120  .250  .420  0.80  1.20  0.30  1.00  30.0  -0.2     0\n"
        "   150     R   -99   -99   -99  0.01  0.00   -99   -99   -99   -99    99\n"
    )
    indiv.write_text(raw_profile, encoding="utf-8")
    combined.write_text(raw_profile.split("\n*", 1)[1], encoding="utf-8")
    raw_bytes = indiv.read_bytes()
    combined_raw = combined.read_bytes()

    policy = {
        "truncate_bedrock": True,
        "normalize_texture": True,
        "saturation_gap": True,
        "bulk_density_floor": True,
        "site_spacing": True,
        "compact_slmh": True,
    }

    if language == "python":
        tree = ast.parse((ROOT / "dssat_main_pipeline.py").read_text(encoding="utf-8"))
        nodes = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef) and n.name in ("_combine_sol_files", "apply_soil_repairs")
        ]
        ns = {
            "os": os,
            "repair_input_quality": repair_input_quality,
            "SOIL_REPAIR_POLICY": policy,
            "REPAIR_SOIL_PROFILES": False,
        }
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "soil_repair_hook", "exec"), ns)
        ns["apply_soil_repairs"](str(sol_dir), target_ids=["00000001"], combined_sol=str(combined))
        assert indiv.read_bytes() == raw_bytes
        assert combined.read_bytes() == combined_raw
        ns["REPAIR_SOIL_PROFILES"] = True
        ns["apply_soil_repairs"](str(sol_dir), target_ids=["00000001"], combined_sol=str(combined))
    else:
        rscript = find_rscript()
        if not rscript:
            pytest.skip("Rscript unavailable")
        if subprocess.run(
            [rscript, "--vanilla", "-e", "quit(status=if(requireNamespace('cropmodeldata',quietly=TRUE)) 0 else 1)"],
            capture_output=True,
        ).returncode:
            pytest.skip("installed cropmodeldata R package unavailable")
        code = '''args <- commandArgs(TRUE)
utils_root <- args[1]; pipeline_r <- args[2]; sol_dir <- args[3]; combined <- args[4]; py_exe <- args[5]
Sys.setenv(CROPMODEL_PYTHON = py_exe, PYTHONPATH = file.path(utils_root, "python"))
if (requireNamespace("pkgload", quietly = TRUE)) {
  pkgload::load_all(file.path(utils_root, "R", "cropmodeldata"), quiet = TRUE)
} else {
  library(cropmodeldata)
}
expressions <- parse(pipeline_r)
env <- new.env()
for (expr in expressions) {
  if (is.call(expr) && identical(expr[[1]], as.name("<-")) && identical(expr[[2]], as.name("apply_soil_repairs"))) {
    eval(expr, env)
  } else if (is.call(expr)) {
    sub_exprs <- Filter(function(e) is.call(e) && identical(e[[1]], as.name("<-")) &&
      length(e) >= 2 && is.symbol(e[[2]]) && identical(as.character(e[[2]]), "apply_soil_repairs"), as.list(expr))
    for (se in sub_exprs) eval(se, env)
  }
}
if (!exists("apply_soil_repairs", envir = env)) {
  find_fn <- function(e) {
    if (!is.call(e) && !is.expression(e)) return(NULL)
    if (is.call(e) && identical(e[[1]], as.name("<-")) && is.symbol(e[[2]]) && identical(as.character(e[[2]]), "apply_soil_repairs")) return(e)
    for (i in seq_along(as.list(e))) { r <- find_fn(e[[i]]); if (!is.null(r)) return(r) }
    NULL
  }
  fn_expr <- find_fn(expressions)
  stopifnot(!is.null(fn_expr))
  eval(fn_expr, env)
}
env$SOIL_REPAIR_POLICY <- list(
  truncate_bedrock = TRUE, normalize_texture = TRUE,
  saturation_gap = TRUE, bulk_density_floor = TRUE,
  site_spacing = TRUE, compact_slmh = TRUE
)
env$REPAIR_SOIL_PROFILES <- FALSE
env$apply_soil_repairs(sol_dir, target_ids = "00000001", combined_sol = combined)
stopifnot(file.size(sol_dir) >= 0)
env$raw_check <- paste(readLines(file.path(sol_dir, "00000001.SOL"), warn = FALSE), collapse = "\\n")
env$REPAIR_SOIL_PROFILES <- TRUE
env$apply_soil_repairs(sol_dir, target_ids = "00000001", combined_sol = combined)
'''
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".R", delete=False) as tf:
            tf.write(code)
            tf_path = tf.name
        try:
            proc = subprocess.run(
                [rscript, "--vanilla", tf_path, str(UTILS), str(ROOT / "dssat_main_pipeline.R"), str(sol_dir), str(combined), sys.executable],
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert proc.returncode == 0, proc.stdout + proc.stderr
        finally:
            if os.path.exists(tf_path):
                os.unlink(tf_path)

    assert audit_input_quality(indiv, "soil")["valid"]
    assert audit_input_quality(combined, "soil")["valid"]
    assert (sol_dir / "soil_repair.log").is_file()
    names = {p.name for p in sol_dir.iterdir()}
    assert names == {"00000001.SOL", "soil_repair.log"}
    fixed_lines = indiv.read_text(encoding="utf-8").splitlines()
    assert abs(float(fixed_lines[4][25:33]) - 28.427) < 1e-3
    assert abs(float(fixed_lines[4][34:42]) - (-99.055)) < 1e-3
    assert len(fixed_lines) == 10
    assert fixed_lines[8].split()[1] == "Oaor"
    assert "*00000001" in combined.read_text(encoding="utf-8")
