"""Offline unit tests for colab_runner.py and colab_example.ipynb."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

CLOUD = Path(__file__).resolve().parents[1]
if str(CLOUD) not in sys.path:
    sys.path.insert(0, str(CLOUD))

import cloud_io
import colab_runner


def _make_valid_payload(tmp_path: Path, more: dict | None = None) -> tuple[Path, str]:
    files = {
        "dssat_source/CMakeLists.txt": b"cmake_minimum_required(VERSION 3.16)\n",
        "cloud_io.py": (CLOUD / "cloud_io.py").read_bytes(),
        "dssat_worker.py": b"import os, pathlib\n(pathlib.Path(os.environ['DSSAT_WORK_DIR']) / 'results' / 'worker_ok.txt').write_text('ok')\n",
        **(more or {}),
    }
    manifest = {
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        "scenario": {"treatments": [1]},
    }
    meta = {"treatments": [1], "expected_point_ids": ["00000001"]}
    archive_path = tmp_path / "payload.tar.gz"
    with tarfile.open(archive_path, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
        for name, obj in (("payload_manifest.json", manifest), ("scenario_meta.json", meta)):
            raw = json.dumps(obj).encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(raw))
    return archive_path, colab_runner.sha256(archive_path)


def test_colab_payload_sha256_mismatch_rejected(tmp_path):
    payload, _ = _make_valid_payload(tmp_path)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        colab_runner.run(payload, "0" * 64, tmp_path / "work", 1, tmp_path / "out.tar.gz")


@pytest.mark.parametrize("bad_name", ["../escape.txt", "/abs/path.txt", "back\\slash.txt"])
def test_colab_extract_rejects_unsafe_paths(tmp_path, bad_name):
    archive = tmp_path / "bad.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        info = tarfile.TarInfo(bad_name)
        info.size = 3
        tar.addfile(info, io.BytesIO(b"bad"))
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(ValueError, match="Unsafe payload member"):
        colab_runner.extract_payload(archive, work)


def test_colab_extract_rejects_manifest_checksum_mismatch(tmp_path):
    payload, _ = _make_valid_payload(tmp_path)
    tampered = tmp_path / "tampered.tar.gz"
    with tarfile.open(payload, "r:gz") as src, tarfile.open(tampered, "w:gz") as dst:
        for member in src.getmembers():
            data = src.extractfile(member).read()
            if member.name == "dssat_source/CMakeLists.txt":
                data = b"corrupted content"
            info = tarfile.TarInfo(member.name)
            info.size = len(data)
            dst.addfile(info, io.BytesIO(data))
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(ValueError, match="Payload checksum mismatch"):
        colab_runner.extract_payload(tampered, work)


def test_colab_build_tools_preflight_and_install(monkeypatch):
    monkeypatch.setattr(colab_runner.shutil, "which", lambda tool: None)
    with pytest.raises(RuntimeError, match="Missing required build tools"):
        colab_runner.ensure_build_tools(install_deps=False)

    calls = []
    def fake_run(cmd, check=True):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    state = {"installed": False}
    def which_after_install(tool):
        if tool == "apt-get":
            return "/usr/bin/apt-get"
        return f"/usr/bin/{tool}" if state["installed"] else None

    def run_and_mark(cmd, check=True):
        calls.append(cmd)
        if "install" in cmd:
            state["installed"] = True
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(colab_runner.shutil, "which", which_after_install)
    monkeypatch.setattr(colab_runner.subprocess, "run", run_and_mark)
    colab_runner.ensure_build_tools(install_deps=True)
    assert any("gfortran" in c for c in calls)


def test_colab_runs_the_rust_version_of_a_payload_with_its_source(tmp_path, monkeypatch):
    payload, digest = _make_valid_payload(tmp_path, {"rust_source/Cargo.toml": b"", "build_rust.sh": b""})
    monkeypatch.setattr(colab_runner.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    monkeypatch.setattr(colab_runner.os, "access", lambda p, mode: True)
    seen = {}

    def fake_run(cmd, **kwargs):
        name = Path(cmd[0]).name
        if name == "cmake" and "--build" in cmd:
            seen["install"] = Path(cmd[2]).parent / "install"
            (seen["install"] / "bin").mkdir(parents=True)
            (seen["install"] / "bin" / "dscsm048").write_bytes(b"fortran")
        elif name == "bash":
            assert [Path(c).name for c in cmd[1:3]] == ["build_rust.sh", "rust_source"]
            program = Path(cmd[3]) / "dssat-csm"
            program.parent.mkdir()
            program.write_bytes(b"rust")
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{program}\n")
        elif name != "cmake":
            seen["env"] = kwargs["env"]
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(colab_runner.subprocess, "run", fake_run)
    work = tmp_path / "work"
    assert colab_runner.run(payload, digest, work, workers=1, output=tmp_path / "out.tar.gz", checkpoint_interval=0) == 0
    assert Path(seen["env"]["DSSAT_CSM"]).name == "dssat-csm"
    assert seen["env"]["DSSAT_ROOT"] == str(seen["install"])
    record = json.loads((work / "results" / "colab_run.json").read_text(encoding="utf-8"))
    assert record["binary_sha256"] == hashlib.sha256(b"rust").hexdigest()


def test_colab_run_periodic_export_and_resume_reuses_work_dir(tmp_path, monkeypatch):
    payload, digest = _make_valid_payload(tmp_path)
    work = tmp_path / "work"
    output = tmp_path / "results.tar.gz"

    monkeypatch.setattr(colab_runner.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    monkeypatch.setattr(colab_runner.os, "access", lambda p, mode: True)

    def fake_run(cmd, **kwargs):
        if Path(cmd[0]).name == "cmake" and "--build" in cmd:
            # Find install dir from previous cmake configure call
            install_dir = Path(cmd[2]).parent / "install" / "bin"
            install_dir.mkdir(parents=True, exist_ok=True)
            exe = install_dir / "dscsm048"
            exe.write_bytes(b"fake-dssat-binary")
            exe.chmod(0o755)
            return subprocess.CompletedProcess(cmd, 0)
        if Path(cmd[0]).name == "cmake":
            return subprocess.CompletedProcess(cmd, 0)
        # Worker execution: write a checkpoint and wait briefly so periodic exporter fires
        wdir = Path(kwargs["env"]["DSSAT_WORK_DIR"])
        ckpt = wdir / "results" / "checkpoints" / "00000001.json.gz"
        ckpt.parent.mkdir(parents=True, exist_ok=True)
        ckpt.write_bytes(b"checkpoint-bytes")
        time.sleep(0.15)
        (wdir / "results" / "worker_ok.txt").write_text("completed")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(colab_runner.subprocess, "run", fake_run)

    code = colab_runner.run(
        payload,
        digest,
        work,
        workers=1,
        output=output,
        checkpoint_interval=0.05,
    )
    assert code == 0
    assert output.is_file()

    extracted = tmp_path / "extracted_first"
    inventory = cloud_io.import_results(output, extracted)
    assert "colab_run.json" in inventory
    assert "checkpoints/00000001.json.gz" in inventory
    assert "worker_ok.txt" in inventory

    # Without --resume or --overwrite-work, existing work dir is rejected
    with pytest.raises(ValueError, match="Work directory already exists"):
        colab_runner.run(payload, digest, work, workers=1, output=output, checkpoint_interval=0)

    # With --resume, existing work dir is automatically cleaned and prior checkpoints are restored
    resumed_output = tmp_path / "resumed_results.tar.gz"
    code2 = colab_runner.run(
        payload,
        digest,
        work,
        workers=1,
        output=resumed_output,
        resume=output,
        checkpoint_interval=0,
    )
    assert code2 == 0
    extracted2 = tmp_path / "extracted_second"
    inv2 = cloud_io.import_results(resumed_output, extracted2)
    assert "checkpoints/00000001.json.gz" in inv2


def test_colab_notebook_is_valid_json():
    nb = json.loads((CLOUD / "colab_example.ipynb").read_text(encoding="utf-8"))
    assert nb["nbformat"] == 4
    sources = "\n".join("".join(cell.get("source", [])) for cell in nb["cells"])
    assert "colab_runner.py" in sources
    assert "--checkpoint-interval" in sources
