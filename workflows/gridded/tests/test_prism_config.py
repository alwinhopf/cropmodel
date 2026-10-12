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
@pytest.mark.parametrize("options", [{}, {"prism_srad_method": "prism", "prism_point_chunk_size": 7}])
def test_prism_backend_forwarded_in_both_languages(tmp_path, backend, options):
    config = yaml.safe_load((ROOT / "config.yml").read_text())
    assert config["prism_backend"] == "acis"
    tree = ast.parse((ROOT / "dssat_main_pipeline.py").read_text())
    names = {"PRISM_BACKEND", "PRISM_CACHE_DIR", "PRISM_SRAD_METHOD", "PRISM_POINT_CHUNK_SIZE"}
    selected = [node for node in tree.body if isinstance(node, ast.Assign) and
                any(isinstance(t, ast.Name) and t.id in names for t in node.targets)]
    env = dict(os=os, INPUT_ROOT_DIR=str(tmp_path),
               cfg_get=lambda key, default: backend if key == "prism_backend" else options.get(key, default))
    exec(compile(ast.Module(body=selected, type_ignores=[]), "prism-config", "exec"), env)
    captured = {}
    env.update(common_args={"start_year": 2020, "end_year": 2020},
               process_weather_prism=lambda **kwargs: captured.update(kwargs))
    call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call) and
                isinstance(node.func, ast.Name) and node.func.id == "process_weather_prism")
    eval(compile(ast.Expression(call), "prism-dispatch", "eval"), env)
    expected = dict(start_year=2020, end_year=2020, backend=backend,
                    prism_cache_dir=str(tmp_path / "prism_cache"),
                    srad_method=options.get("prism_srad_method", "bristow_campbell"),
                    point_chunk_size=options.get("prism_point_chunk_size", 32))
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
options <- jsonlite::fromJSON(a[3])
cfg_get <- function(key, default) if(key == "prism_backend") a[2] else if(!is.null(options[[key]])) options[[key]] else default
exprs <- parse("dssat_main_pipeline.R")
for (e in exprs) if(is.call(e) && identical(e[[1]], as.name("<-")) &&
  as.character(e[[2]])[1] %in% c("PRISM_CACHE_DIR","PRISM_BACKEND","PRISM_SRAD_METHOD","PRISM_POINT_CHUNK_SIZE")) eval(e)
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
    script = tmp_path / "prism dispatch.R"
    script.write_text(code, encoding="utf-8")
    result = subprocess.run([rscript, "--vanilla", str(script), str(tmp_path), backend, json.dumps(options)],
                            cwd=ROOT, capture_output=True, text=True, check=True, timeout=30)
    actual = json.loads(result.stdout)
    # R file.path uses forward slashes on Windows; compare path identities.
    assert Path(actual.pop("prism_cache_dir")).resolve() == Path(expected["prism_cache_dir"]).resolve()
    assert actual == {key: value for key, value in expected.items() if key != "prism_cache_dir"}
