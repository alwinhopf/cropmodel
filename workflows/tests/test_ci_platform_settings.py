"""Exercise effective CI settings, including nested Git attribute precedence."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_windows_checkout_preserves_provenance_fixture_hashes(tmp_path):
    git = shutil.which("git")
    if not git:
        pytest.skip("Git unavailable")
    fixtures = Path("packages/cropmodel_calibration/tests/fixtures")
    names = ["sample.CUL", "sample.ECO", "PlantGro.OUT", "spawn_helpers.json"]
    # Include every real ancestor attribute file; a root-only simulation misses
    # package-local rules that take precedence over the root configuration.
    attributes = [p / ".gitattributes" for p in [Path("."), *reversed(fixtures.parents), fixtures]]
    for relative in set(attributes + [fixtures / name for name in names]):
        source = ROOT / relative
        if source.is_file():
            target = tmp_path / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
    def run(*args):
        return subprocess.run([git, "-C", str(tmp_path), *args], check=True,
                              capture_output=True, text=True)
    run("init", "-q")
    run("config", "core.autocrlf", "true")
    run("add", ".")
    for name in names:
        (tmp_path / fixtures / name).unlink()
    run("checkout-index", "-a", "-f")
    gold = json.loads((tmp_path / fixtures / "spawn_helpers.json").read_text())["provenance"]
    for name, expected in [("sample.CUL", gold["filex_sha256"]),
                           ("sample.ECO", gold["genotype_sha256"]["ECO"]),
                           ("PlantGro.OUT", gold["exe_sha256"])]:
        assert hashlib.sha256((tmp_path / fixtures / name).read_bytes()).hexdigest() == expected


def test_macos_tbb_repair_checks_the_installed_version():
    rscript = shutil.which("Rscript")
    if not rscript:
        pytest.skip("R unavailable")
    # Source the same CI entry point; mock only package installation for an
    # offline regression of upgrade detection, enforcement, and failure handling.
    code = r'''
e <- new.env(parent=globalenv())
e$getRversion <- function() numeric_version("4.5")
e$loadNamespace <- function(...) NULL
e$packageVersion <- function(...) numeric_version("6.2.1")
sys.source("workflows/scripts/check_r_dependencies.R", envir=e)
calls <- 0L
install <- function(package, version, lib, repos, type, dependencies, upgrade, force) {
  stopifnot(package == "RcppParallel", version == "5.1.10", type == "source",
            !dependencies, upgrade == "never", force)
  calls <<- calls + 1L
  e$packageVersion <- function(...) numeric_version("5.1.10")
}
e$ensure_r43_macos_tbb("Darwin", numeric_version("4.3"), tempdir(), install)
e$ensure_r43_macos_tbb("Darwin", numeric_version("4.3"), tempdir(), install)
stopifnot(calls == 1L)
e$packageVersion <- function(...) numeric_version("6.2.1")
err <- tryCatch({
  e$ensure_r43_macos_tbb("Darwin", numeric_version("4.3"), tempdir(), function(...) NULL)
  NULL
}, error=identity)
stopifnot(inherits(err, "error"))
e$ensure_r43_macos_tbb("Windows", numeric_version("4.3"), tempdir(), install)
stopifnot(calls == 1L)
'''
    subprocess.run([rscript, "--vanilla", "-e", code], cwd=ROOT, check=True,
                   capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("workflow,job,step_name,log", [
    ("validate.yml", "language-parity", "Verify R dependency loading", "workflows/r-dependencies.log"),
    ("validate.yml", "language-parity", "Native R suites and Python bridge", "packages/cropmodel_data/r-tests.log"),
    ("integration.yml", "real-apsim", "Verify R dependency loading", "workflows/r-dependencies.log"),
    ("integration.yml", "real-apsim", "Real APSIM suite", "workflows/model-tests.log"),
    ("integration.yml", "live-providers", "Live providers", "packages/cropmodel_data/provider-tests.log"),
])
def test_logged_ci_commands_propagate_failure(tmp_path, workflow, job, step_name, log):
    bash = shutil.which("bash")
    if os.name == "nt":
        # Match Actions' Git Bash, rather than a Windows/WSL bash shim on PATH.
        git = shutil.which("git")
        candidate = Path(git).resolve().parents[1] / "bin/bash.exe" if git else None
        if candidate and candidate.is_file():
            bash = str(candidate)
    if not bash:
        pytest.skip("Bash unavailable")
    config = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())
    job_config = config["jobs"][job]
    step = next(s for s in job_config["steps"] if s.get("name") == step_name)
    assert step["shell"] == "bash"
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("python", "Rscript"):
        stub = tools / name
        stub.write_text('#!/bin/sh\n'
                        'if [ "$1" = "-c" ]; then echo /test/python; exit 0; fi\n'
                        'if [ "$1" = "workflows/scripts/install_apsim.py" ]; then exit 0; fi\n'
                        'echo "simulated CI failure"\nexit 23\n', newline="\n")
        stub.chmod(0o755)
    expected_log = tmp_path / log
    expected_log.parent.mkdir(parents=True, exist_ok=True)
    cwd = tmp_path / step.get("working-directory", ".")
    cwd.mkdir(parents=True, exist_ok=True)
    script = tmp_path / "step.sh"
    script.write_text(step["run"], newline="\n")
    # GitHub's explicit `shell: bash` uses these failure-handling flags.
    result = subprocess.run([bash, "--noprofile", "--norc", "-e", "-o", "pipefail", str(script)],
                            cwd=cwd, env=dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"]),
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 23, result.stdout + result.stderr
    assert "simulated CI failure" in expected_log.read_text()
    upload = next(s for s in job_config["steps"] if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert upload["if"] == "always()"
    assert any(expected_log in tmp_path.glob(pattern) for pattern in upload["with"]["path"].splitlines())
