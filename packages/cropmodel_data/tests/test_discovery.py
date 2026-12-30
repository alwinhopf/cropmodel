"""Unit tests for centralized executable discovery."""
from __future__ import annotations

import os
import sys
import pytest

import cropmodel_data
from cropmodel_data.discovery import (
    dssat_environment, dssat_path_issue, dssat_settings, find_dssat, find_mpi_runner,
    find_rscript, is_dssat_rust,
)


def test_discovery_exports_on_package():
    assert hasattr(cropmodel_data, "find_rscript")
    assert hasattr(cropmodel_data, "find_dssat")
    assert hasattr(cropmodel_data, "find_mpi_runner")
    assert callable(cropmodel_data.find_rscript)
    assert callable(cropmodel_data.find_dssat)
    assert callable(cropmodel_data.find_mpi_runner)


def test_find_rscript_explicit_nonexistent():
    assert find_rscript("non_existent_binary_xyz_12345") is None


def test_find_rscript_explicit_valid():
    res = find_rscript(sys.executable)
    assert res is not None
    assert os.path.isabs(res)
    assert os.path.isfile(res)


def test_find_rscript_env_var(monkeypatch, tmp_path):
    fake_exe = tmp_path / ("fake_rscript.exe" if sys.platform == "win32" else "fake_rscript")
    fake_exe.write_text("#!/bin/sh\necho 1\n")
    fake_exe.chmod(0o755)
    monkeypatch.setenv("RSCRIPT", str(fake_exe))
    res = find_rscript()
    assert res == str(fake_exe.resolve())


def test_find_dssat_env_var(monkeypatch, tmp_path):
    fake_exe = tmp_path / ("dscsm048.exe" if sys.platform == "win32" else "dscsm048")
    fake_exe.write_text("#!/bin/sh\necho DSSAT\n")
    fake_exe.chmod(0o755)
    monkeypatch.setenv("DSSAT_EXE", str(fake_exe))
    res = find_dssat()
    assert res == str(fake_exe.resolve())


def _fake_exe(folder, name, content="#!/bin/sh\nexit 0\n"):
    exe = folder / (name + (".exe" if sys.platform == "win32" else ""))
    exe.write_text(content)
    exe.chmod(0o755)
    return exe


def test_find_dssat_finds_the_rust_version_after_the_fortran_version(monkeypatch, tmp_path):
    """The same is checked in tests/testthat/test_discovery.R."""
    for name in ("DSSAT_EXE", "DSSAT_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DSSAT_DIR", str(tmp_path))
    rust = _fake_exe(tmp_path, "dssat-csm")
    assert find_dssat() == str(rust)
    fortran = _fake_exe(tmp_path, "dscsm048")
    assert find_dssat() == str(fortran)
    assert find_dssat(rust) == str(rust)


def test_rust_version_is_known_by_its_content_and_has_no_path_limits(tmp_path):
    fortran = _fake_exe(tmp_path, "dscsm048")
    renamed = _fake_exe(tmp_path, "dscsm049", "\0usage: dssat-csm [MODEL] RUNMODE\0")
    (tmp_path / PROFILE).write_text("STD // /data/my models/StandardData\n", encoding="utf-8")
    assert not is_dssat_rust(fortran) and "first space" in dssat_path_issue(fortran, tmp_path)
    assert is_dssat_rust(renamed) and dssat_path_issue(renamed, tmp_path) is None
    assert not is_dssat_rust(tmp_path / "missing") and not is_dssat_rust(tmp_path)


def test_dssat_environment_and_settings(monkeypatch, tmp_path):
    names = ("DSSAT_RELEASE", "DSSAT_METHANE", "DSSAT_FMOPT", "DSSAT_ROOT", "DSSAT_HOME")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    assert dssat_environment(None) == dssat_environment("") == dssat_environment(tmp_path) == {}
    assert dssat_settings() == {}
    (tmp_path / "Genotype").mkdir()
    assert dssat_environment(tmp_path) == {"DSSAT_ROOT": str(tmp_path)}
    monkeypatch.setenv("DSSAT_RELEASE", "4.8.6.4")
    monkeypatch.setenv("DSSAT_FMOPT", "")
    monkeypatch.setenv("DSSAT_ROOT", "/other")
    assert dssat_settings() == {"DSSAT_RELEASE": "4.8.6.4", "DSSAT_ROOT": "/other"}
    # The folder that is given to the run wins, so the other one has no effect.
    assert dssat_settings(tmp_path) == {"DSSAT_RELEASE": "4.8.6.4"}


def test_find_mpi_runner_env_var(monkeypatch, tmp_path):
    fake_exe = tmp_path / ("mpiexec.exe" if sys.platform == "win32" else "mpiexec")
    fake_exe.write_text("#!/bin/sh\necho MPI\n")
    fake_exe.chmod(0o755)
    monkeypatch.setenv("MPIEXEC", str(fake_exe))
    res = find_mpi_runner()
    assert res == str(fake_exe.resolve())


def test_find_rscript_system():
    # If Rscript is available on this system, find_rscript should return an absolute path
    import shutil
    has_system_r = shutil.which("Rscript")
    res = find_rscript()
    if has_system_r:
        assert res is not None
        assert os.path.isabs(res)
        assert os.path.exists(res)


PROFILE = "DSSATPRO.V48" if sys.platform == "win32" else "DSSATPRO.L48"


@pytest.mark.parametrize("length, expected", [
    (64, None), (65, "need at most 64 characters and this folder has 65"),
    (73, "need at most 64 characters and this folder has 73"),
    (74, "keeps 73 characters of a folder and this one has 74"),
])
def test_dssat_path_limits(tmp_path, length, expected):
    """The same limits are checked in tests/testthat/test_discovery.R."""
    folder = "/" + "x" * (length - 1)
    (tmp_path / PROFILE).write_text(
        f"*** DSSAT PROFILE ***\nDDB // {folder}{folder}\nCRD // {folder}\n", encoding="utf-8")
    issue = dssat_path_issue(tmp_path / "bin" / "dscsm048", tmp_path)
    assert (issue is None) if expected is None else (expected in issue and folder in issue)


def test_dssat_path_issue_covers_crop_models_beyond_column_80(tmp_path):
    line = "MMZ // /" + "x" * 54 + " dscsm048 MZCER048"
    (tmp_path / PROFILE).write_text(line + "\n", encoding="utf-8")
    assert len(line) == 80 and dssat_path_issue(tmp_path / "bin" / "dscsm048", tmp_path) is None
    (tmp_path / PROFILE).write_text(line.replace("/x", "/xx") + "\n", encoding="utf-8")
    assert "1 crop(s) such as MZ" in dssat_path_issue(tmp_path / "bin" / "dscsm048", tmp_path)


def test_dssat_path_issue_covers_spaces_drives_and_long_installs(tmp_path):
    exe = tmp_path / "bin" / "dscsm048"
    assert dssat_path_issue(exe, tmp_path) is None  # no profile to check
    (tmp_path / PROFILE).write_text("WED C: \\" + "x" * 64 + "\\\n", encoding="utf-8")
    assert "at C:\\x" in dssat_path_issue(exe, tmp_path)
    (tmp_path / PROFILE).write_text("STD // /data/my models/DSSAT48/StandardData\n", encoding="utf-8")
    assert "first space" in dssat_path_issue(exe, tmp_path)
    home = tmp_path / ("h" * 90)
    home.mkdir()
    (home / PROFILE).write_text("STD // /short\n", encoding="utf-8")
    assert "keeps 89" in dssat_path_issue(home / "dscsm048")
    # DSSAT opens a profile in the run folder by name, so the length no longer counts.
    assert dssat_path_issue(home / "dscsm048", home) is None
