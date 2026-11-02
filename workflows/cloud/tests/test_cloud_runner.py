"""Tests for the cross-platform cloud_runner module."""

import tarfile
import sys
from pathlib import Path
import pytest

# Add parent cloud directory to sys.path
cloud_dir = Path(__file__).resolve().parents[1]
if str(cloud_dir) not in sys.path:
    sys.path.insert(0, str(cloud_dir))

from cloud_runner import create_posix_tarball, find_gcloud_binary


def test_create_posix_tarball(tmp_path: Path):
    """Verify that create_posix_tarball creates valid archives with POSIX paths."""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "file1.txt").write_text("content1")
    sub_dir = src_dir / "subdir"
    sub_dir.mkdir()
    (sub_dir / "file2.txt").write_text("content2")

    archive = tmp_path / "test.tar.gz"
    create_posix_tarball(archive, src_dir)

    assert archive.exists()
    assert archive.stat().st_size > 0

    with tarfile.open(archive, "r:gz") as tar:
        names = tar.getnames()
        # Verify POSIX separators ('/') are used even on Windows
        assert "file1.txt" in names
        assert "subdir/file2.txt" in names
        for name in names:
            assert "\\" not in name


def test_tarball_excludes(tmp_path: Path):
    """Verify that exclusion patterns are respected."""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "keep.txt").write_text("keep")
    (src_dir / "ignore.log").write_text("ignore")

    archive = tmp_path / "test_exclude.tar.gz"
    create_posix_tarball(archive, src_dir, exclude_patterns=["*.log"])

    with tarfile.open(archive, "r:gz") as tar:
        names = tar.getnames()
        assert "keep.txt" in names
        assert "ignore.log" not in names


def test_gcloud_discovery():
    """Verify that find_gcloud_binary runs and returns a non-empty string or raises expected exception."""
    try:
        path = find_gcloud_binary()
        assert isinstance(path, str)
        assert len(path) > 0
    except FileNotFoundError:
        # Expected in environments where gcloud is not installed
        pass


def test_submit_job_help():
    """Verify that submit-job subcommand help runs without error."""
    import subprocess
    cmd = [sys.executable, str(cloud_dir / "cloud_runner.py"), "submit-job", "--help"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0
    assert "--payload" in res.stdout
    assert "--run-cmd" in res.stdout
    assert "--resume-dir" in res.stdout
    assert "--weather-on-disk" in res.stdout
    assert "--results-on-disk" in res.stdout
    assert "--boot-disk-gb" in res.stdout


def test_build_payload_and_submit_sharded_help():
    """Verify that build-payload and submit-sharded subcommands expose help."""
    import subprocess
    for subcmd, expected_flag in [
        ("build-payload", "--source-dir"),
        ("submit-sharded", "--shards"),
        ("submit-sharded", "--orchestrate-in-cloud"),
        ("submit-orchestrator", "--queue-spec"),
        ("orchestrator-status", "--orchestrator-id"),
        ("orchestrator-collect", "--output-dir"),
        ("orchestrator-teardown", "--orchestrator-id"),
    ]:
        cmd = [sys.executable, str(cloud_dir / "cloud_runner.py"), subcmd, "--help"]
        res = subprocess.run(cmd, capture_output=True, text=True)
        assert res.returncode == 0
        assert expected_flag in res.stdout
