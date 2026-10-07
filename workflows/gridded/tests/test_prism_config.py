"""Exercise actual PRISM configuration and dispatch expressions in both twins."""
import ast
import json
import os
from pathlib import Path
import subprocess

import pytest
import yaml
from tests.helpers.discovery import find_rscript

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("backend", ["acis", "nacse"])
def test_prism_backend_forwarded_in_both_languages(tmp_path, backend):
    config = yaml.safe_load((ROOT / "config.yml").read_text())
    assert config["prism_backend"] == "acis"
    tree = ast.parse((ROOT / "dssat_main_pipeline.py").read_text())
    names = {"PRISM_BACKEND", "PRISM_CACHE_DIR"}
    selected = [node for node in tree.body if isinstance(node, ast.Assign) and
                any(isinstance(t, ast.Name) and t.id in names for t in node.targets)]
    env = dict(os=os, INPUT_ROOT_DIR=str(tmp_path),
               cfg_get=lambda key, default: backend if key == "prism_backend" else default)
    exec(compile(ast.Module(body=selected, type_ignores=[]), "prism-config", "exec"), env)
    captured = {}
    env.update(common_args={"start_year": 2020, "end_year": 2020},
               process_weather_prism=lambda **kwargs: captured.update(kwargs))
    call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call) and
                isinstance(node.func, ast.Name) and node.func.id == "process_weather_prism")
    eval(compile(ast.Expression(call), "prism-dispatch", "eval"), env)
    expected = dict(start_year=2020, end_year=2020, backend=backend,
                    prism_cache_dir=str(tmp_path / "prism_cache"))
    assert captured == expected
    rscript = find_rscript()
    if not rscript:
        pytest.skip("Rscript unavailable")
    probe = subprocess.run([rscript, "--vanilla", "-e",
        "quit(status=if(requireNamespace('jsonlite',quietly=TRUE)) 0 else 1)"],
        capture_output=True, timeout=30)
    if probe.returncode:
        pytest.skip("Optional R jsonlite unavailable")
    code = '''a <- commandArgs(TRUE); INPUT_ROOT_DIR <- a[1]
cfg_get <- function(key, default) if(key == "prism_backend") a[2] else default
exprs <- parse("dssat_main_pipeline.R")
for (e in exprs) if(is.call(e) && identical(e[[1]], as.name("<-")) &&
  as.character(e[[2]])[1] %in% c("PRISM_CACHE_DIR","PRISM_BACKEND")) eval(e)
find_dispatch <- function(e) {
  if(!is.call(e)) return(NULL)
  if(identical(e[[1]],as.name("do.call")) && identical(e[[2]],as.name("process_weather_prism"))) return(e)
  for(child in as.list(e)[-1]) { found <- tryCatch(find_dispatch(child), error=function(err) NULL); if(!is.null(found)) return(found) }
  NULL
}
common_args <- list(start_year=2020L,end_year=2020L)
process_weather_prism <- function(...) list(...)
for(e in exprs) { found <- find_dispatch(e); if(!is.null(found)) { cat(jsonlite::toJSON(eval(found),auto_unbox=TRUE)); break } }
'''
    result = subprocess.run([rscript, "--vanilla", "-e", code, str(tmp_path), backend],
                            cwd=ROOT, capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(result.stdout) == expected
