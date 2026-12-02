"""Offline unit tests for the Cloud Orchestrator VM lifecycle (orchestrator.py)."""
from __future__ import annotations

import json
import subprocess
import sys
import tarfile
from pathlib import Path
from unittest.mock import Mock
import pytest

CLOUD = Path(__file__).resolve().parents[1]
if str(CLOUD) not in sys.path:
    sys.path.insert(0, str(CLOUD))

from cloud_io import sha256_file
import job_controller as controller
import orchestrator


def _ok(stdout: str = "", stderr: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, stdout, stderr)


def test_validate_orchestrator_machine_bounds():
    assert orchestrator.validate_orchestrator_machine("e2-small") == 2
    assert orchestrator.validate_orchestrator_machine("e2-micro") == 2
    assert orchestrator.validate_orchestrator_machine("e2-standard-4") == 4
    with pytest.raises(ValueError, match="Unsupported orchestrator machine type"):
        orchestrator.validate_orchestrator_machine("c2d-highcpu-16")


def test_submit_job_orchestrate_in_cloud_delegates_and_writes_submission(monkeypatch, tmp_path: Path):
    calls: list[list[str]] = []
    creates: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[1:4] == ["compute", "instances", "create"]:
            spec = next(a.split("=", 1)[1] for a in args if a.startswith("--metadata-from-file="))
            metadata = {k: Path(v).read_text() for k, v in (item.split("=", 1) for item in spec.split(","))}
            creates.append((args, metadata))
        return _ok()

    monkeypatch.setattr(orchestrator.cli, "find_gcloud_binary", lambda: "gcloud")
    monkeypatch.setattr(orchestrator.cli, "ensure_gcs_bucket", lambda *a: "gs://test-bucket")
    monkeypatch.setattr(orchestrator.cli, "run_command", fake_run)

    payload = tmp_path / "payload.tar.gz"
    payload.write_bytes(b"test payload bytes")
    out_dir = tmp_path / "out"

    code = controller.submit_job(
        payload_path=payload,
        run_cmd="/usr/bin/python3 dssat_worker.py",
        run_id="smoke_orch",
        project_id="test-proj",
        output_dir=out_dir,
        machine_type="e2-standard-2",
        orchestrate_in_cloud=True,
        store_results_in_cloud=True,
        orchestrator_machine_type="e2-small",
    )
    assert code == 0
    assert len(creates) == 1
    create_args, meta = creates[0]
    assert "--machine-type=e2-small" in create_args
    assert "--provisioning-model=STANDARD" in create_args
    assert meta["gcs-bucket"] == "gs://test-bucket"
    assert meta["orchestrator-id"].startswith("smoke_orch_")
    assert (out_dir / "orchestrator_submission.json").is_file()
    sub_doc = json.loads((out_dir / "orchestrator_submission.json").read_text())
    assert sub_doc["orchestrator_id"] == meta["orchestrator-id"]
    assert sub_doc["status"] == "BOOTING"


def test_execute_orchestrator_plan_single_and_collect(monkeypatch, tmp_path: Path):
    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True)
    bucket_dir = tmp_path / "fake_gcs"
    bucket_dir.mkdir(parents=True)

    payload = tmp_path / "job_payload.tar.gz"
    payload.write_bytes(b"fake payload archive")
    payload_sha = sha256_file(payload)

    plan = {
        "schema": 1,
        "orchestrator_id": "orch_112233445566",
        "orchestrator_short_id": "112233445566",
        "instance_name": "cropmodel-orch-112233445566",
        "project_id": "test-proj",
        "region": "europe-west1",
        "orchestrator_zone": "europe-west1-b",
        "bucket": "gs://test-bucket",
        "bucket_name": "test-bucket",
        "flatten_single_job": True,
        "jobs": [
            {
                "job_id": "test_single",
                "mode": "single",
                "payload_gcs": "gs://test-bucket/orchestrator/orch_112233445566/payloads/test_single/payload.tar.gz",
                "payload_sha256": payload_sha,
                "resume_gcs": None,
                "resume_sha256": None,
                "run_cmd": "/usr/bin/python3 dssat_worker.py",
                "region": "europe-west1",
                "zone": "europe-west1-b",
                "machine_type": "e2-standard-2",
                "timeout_seconds": 600,
                "spot_retries": 1,
                "checkpoint_interval": 60,
                "collection_timeout_seconds": 120,
                "weather_on_disk": False,
                "results_on_disk": False,
                "boot_disk_gb": 30,
                "store_results_in_cloud": True,
            }
        ],
    }
    plan_path = work_dir / "orchestrator_plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    status_uploads: list[dict] = []

    def fake_run(args, **kwargs):
        if args[1:3] == ["storage", "cp"]:
            src, dst = args[3], args[4]
            if src.startswith("gs://") and "payload.tar.gz" in src:
                Path(dst).write_bytes(payload.read_bytes())
            elif dst.endswith("/status.json"):
                status_uploads.append(json.loads(Path(src).read_text()))
        elif args[1:3] == ["storage", "rsync"]:
            src_dir = Path(args[3])
            for p in src_dir.rglob("*"):
                if p.is_file() and not p.name.endswith(".tmp"):
                    target = bucket_dir / p.relative_to(src_dir)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(p.read_bytes())
        return _ok()

    def fake_submit_job(**kwargs):
        assert kwargs["instance_name"] == "cmw-112233445566"
        out = Path(kwargs["output_dir"])
        out.mkdir(parents=True, exist_ok=True)
        csv_file = out / "cloud_results.csv"
        csv_file.write_text("point_id,treatment,run_number,cloud_schema,status,final_grain_kg_ha\n00000001,1,1,3,SUCCESS,9500\n", encoding="utf-8")
        comp = {
            "status": "SUCCESS", "cloud_schema":3,"fingerprint":"payload","run_mode":"experiment",
            "treatments":[1],"expected_rows_per_treatment":1,"expected_point_ids":["00000001"],"successful_point_ids":["00000001"],
            "output_name": "cloud_results.csv",
            "output_sha256": sha256_file(csv_file),
        }
        (out / "completion.json").write_text(json.dumps(comp), encoding="utf-8")
        return 0

    monkeypatch.setattr(orchestrator.cli, "find_gcloud_binary", lambda: "gcloud")
    monkeypatch.setattr(orchestrator.cli, "run_command", fake_run)
    monkeypatch.setattr(orchestrator.controller, "submit_job", fake_submit_job)

    rc = orchestrator.execute_orchestrator_plan(plan_path)
    assert rc == 0
    assert status_uploads[-1]["status"] == "DONE"
    assert status_uploads[-1]["completed_jobs"] == 1
    assert (bucket_dir / "cloud_results.csv").is_file()
    assert (bucket_dir / "completion.json").is_file()

    # Now test orchestrator_status and collect_orchestrator_results
    def fake_collect_run(args, **kwargs):
        if args[1:3] == ["storage", "cat"]:
            if args[3].endswith("/status.json"):
                return _ok(stdout=json.dumps(status_uploads[-1]))
            return _ok(code=1)
        if args[1:4] == ["compute", "instances", "list"]:
            return _ok(stdout="")
        if args[1:3] == ["storage", "rsync"]:
            dst = Path(args[4])
            for p in bucket_dir.rglob("*"):
                if p.is_file():
                    target = dst / p.relative_to(bucket_dir)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(p.read_bytes())
            return _ok()
        return _ok()

    monkeypatch.setattr(orchestrator.cli, "run_command", fake_collect_run)
    collected_dir = tmp_path / "collected"
    res = orchestrator.collect_orchestrator_results("orch_112233445566", collected_dir, project_id="test-proj")
    assert res["status"] == "DONE"
    assert res["verified_completions"] == ["completion.json"]
    assert (collected_dir / "cloud_results.csv").is_file()


def test_submit_orchestrated_queue_and_teardown(monkeypatch, tmp_path: Path):
    creates: list[list[str]] = []
    deletes: list[list[str]] = []

    def fake_run(args, **kwargs):
        if args[1:4] == ["compute", "instances", "create"]:
            creates.append(args)
        elif args[1:4] == ["compute", "instances", "delete"]:
            deletes.append(args)
        elif args[1:4] == ["compute", "instances", "list"]:
            if any("name~'^cmw-" in a for a in args):
                return _ok(stdout="cmw-aabbccddeeff-1234 europe-west1-b\n")
            return _ok(stdout="")
        return _ok()

    monkeypatch.setattr(orchestrator.cli, "find_gcloud_binary", lambda: "gcloud")
    monkeypatch.setattr(orchestrator.cli, "ensure_gcs_bucket", lambda *a: "gs://test-bucket")
    monkeypatch.setattr(orchestrator.cli, "run_command", fake_run)

    p1 = tmp_path / "p1.tar.gz"
    p2 = tmp_path / "p2.tar.gz"
    p1.write_bytes(b"payload 1")
    p2.write_bytes(b"payload 2")

    st = orchestrator.submit_orchestrated_queue(
        [
            {"job_id": "scn_1", "mode": "single", "payload_path": str(p1), "machine_type": "e2-standard-2", "store_results_in_cloud":True},
            {"job_id": "scn_2", "mode": "single", "payload_path": str(p2), "machine_type": "e2-standard-2", "store_results_in_cloud":True},
        ],
        output_dir=tmp_path / "queue_out",
        project_id="test-proj",
    )
    assert st["total_jobs"] == 2
    assert list(st["jobs"].keys()) == ["scn_1", "scn_2"]
    assert len(creates) == 1

    td = orchestrator.teardown_orchestrator("orch_aabbccddeeff", project_id="test-proj")
    assert td["deleted_workers"] == ["cmw-aabbccddeeff-1234"]
    assert len(deletes) == 2


def test_execute_orchestrator_plan_wait_for_instances(monkeypatch, tmp_path: Path):
    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True)
    bucket_dir = tmp_path / "fake_gcs"
    bucket_dir.mkdir(parents=True)

    payload = tmp_path / "job_payload.tar.gz"
    payload.write_bytes(b"fake payload archive")
    payload_sha = sha256_file(payload)

    plan = {
        "schema": 1,
        "orchestrator_id": "orch_wait_test",
        "orchestrator_short_id": "wait_test",
        "instance_name": "cropmodel-orch-wait",
        "project_id": "test-proj",
        "region": "europe-west1",
        "orchestrator_zone": "europe-west1-b",
        "bucket": "gs://test-bucket",
        "bucket_name": "test-bucket",
        "flatten_single_job": True,
        "wait_for_instances_pattern": "cropmodel-",
        "jobs": [
            {
                "job_id": "test_wait",
                "mode": "single",
                "payload_gcs": "gs://test-bucket/orchestrator/orch_wait_test/payloads/test_wait/payload.tar.gz",
                "payload_sha256": payload_sha,
                "resume_gcs": None,
                "resume_sha256": None,
                "run_cmd": "/usr/bin/python3 dssat_worker.py",
                "region": "europe-west1",
                "zone": "europe-west1-b",
                "machine_type": "e2-standard-2",
                "timeout_seconds": 600,
                "spot_retries": 1,
                "checkpoint_interval": 60,
                "collection_timeout_seconds": 120,
                "weather_on_disk": False,
                "results_on_disk": False,
                "boot_disk_gb": 30,
                "store_results_in_cloud": True,
            }
        ],
    }
    plan_path = work_dir / "orchestrator_plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    poll_counts = 0
    status_history: list[str] = []

    def fake_run(args, **kwargs):
        nonlocal poll_counts
        if args[1:4] == ["compute", "instances", "list"]:
            poll_counts += 1
            if poll_counts == 1:
                # First check: Iowa worker still running
                return _ok(stdout="cropmodel-58b6dcdd1a4b47c59292f11f6d485291\n")
            # Second check: Iowa worker finished and deleted
            return _ok(stdout="")
        elif args[1:3] == ["storage", "cp"]:
            src, dst = args[3], args[4]
            if src.startswith("gs://") and "payload.tar.gz" in src:
                Path(dst).write_bytes(payload.read_bytes())
            elif dst.endswith("/status.json"):
                st = json.loads(Path(src).read_text())
                status_history.append(st.get("status", ""))
        elif args[1:3] == ["storage", "rsync"]:
            pass
        return _ok()

    def fake_submit_job(**kwargs):
        out = Path(kwargs["output_dir"])
        out.mkdir(parents=True, exist_ok=True)
        csv_file = out / "cloud_results.csv"
        csv_file.write_text("point_id,treatment,run_number,cloud_schema,status,final_grain_kg_ha\n00000001,1,1,3,SUCCESS,9500\n", encoding="utf-8")
        comp = {"status": "SUCCESS", "cloud_schema":3,"fingerprint":"payload","run_mode":"experiment",
            "treatments":[1],"expected_rows_per_treatment":1,"expected_point_ids":["00000001"],"successful_point_ids":["00000001"], "output_name": "cloud_results.csv", "output_sha256": sha256_file(csv_file)}
        (out / "completion.json").write_text(json.dumps(comp), encoding="utf-8")
        return 0

    monkeypatch.setattr(orchestrator.cli, "find_gcloud_binary", lambda: "gcloud")
    monkeypatch.setattr(orchestrator.cli, "run_command", fake_run)
    monkeypatch.setattr(orchestrator.controller, "submit_job", fake_submit_job)
    # Speed up sleep in wait loop
    monkeypatch.setattr(orchestrator.time, "sleep", lambda s: None)

    rc = orchestrator.execute_orchestrator_plan(plan_path)
    assert rc == 0
    assert poll_counts >= 2
    assert "WAITING_FOR_EXISTING_INSTANCES" in status_history
    assert status_history[-1] == "DONE"


def test_execute_orchestrator_plan_propagates_quota_overrides(monkeypatch, tmp_path: Path):
    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True)
    payload = tmp_path / "job_payload.tar.gz"
    payload.write_bytes(b"fake payload archive")
    payload_sha = sha256_file(payload)

    plan = {
        "schema": 1,
        "orchestrator_id": "orch_quota",
        "orchestrator_short_id": "quota",
        "instance_name": "cropmodel-orch-quota",
        "project_id": "test-proj",
        "region": "europe-west1",
        "orchestrator_zone": "europe-west1-b",
        "bucket": "gs://test-bucket",
        "bucket_name": "test-bucket",
        "flatten_single_job": True,
        "max_cpus": 98,
        "max_workers": 12,
        "jobs": [
            {
                "job_id": "test_single_quota",
                "mode": "single",
                "payload_gcs": "gs://test-bucket/orchestrator/orch_quota/payloads/test_single_quota/payload.tar.gz",
                "payload_sha256": payload_sha,
                "resume_gcs": None,
                "resume_sha256": None,
                "run_cmd": "/usr/bin/python3 dssat_worker.py",
                "region": "europe-west1",
                "zone": "europe-west1-b",
                "machine_type": "c2d-highcpu-16",
                "timeout_seconds": 600,
                "spot_retries": 1,
                "checkpoint_interval": 60,
                "collection_timeout_seconds": 120,
                "weather_on_disk": False,
                "results_on_disk": False,
                "boot_disk_gb": 30,
                "store_results_in_cloud": True,
            }
        ],
    }
    plan_path = work_dir / "orchestrator_plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    seen_kwargs: list[dict] = []

    def fake_run(args, **kwargs):
        if args[1:3] == ["storage", "cp"] and args[3].startswith("gs://") and "payload.tar.gz" in args[3]:
            Path(args[4]).write_bytes(payload.read_bytes())
        return _ok()

    def fake_submit_job(**kwargs):
        seen_kwargs.append(kwargs)
        out = Path(kwargs["output_dir"])
        out.mkdir(parents=True, exist_ok=True)
        csv_file = out / "cloud_results.csv"
        csv_file.write_text("point_id,treatment,run_number,cloud_schema,status,final_grain_kg_ha\n00000001,1,1,3,SUCCESS,9500\n", encoding="utf-8")
        comp = {
            "status": "SUCCESS", "cloud_schema": 3, "fingerprint": "payload", "run_mode": "experiment",
            "treatments": [1], "expected_rows_per_treatment": 1, "expected_point_ids": ["00000001"],
            "successful_point_ids": ["00000001"], "output_name": "cloud_results.csv",
            "output_sha256": sha256_file(csv_file),
        }
        (out / "completion.json").write_text(json.dumps(comp), encoding="utf-8")
        return 0

    monkeypatch.setattr(orchestrator.cli, "find_gcloud_binary", lambda: "gcloud")
    monkeypatch.setattr(orchestrator.cli, "run_command", fake_run)
    monkeypatch.setattr(orchestrator.controller, "submit_job", fake_submit_job)

    assert orchestrator.execute_orchestrator_plan(plan_path) == 0
    assert seen_kwargs[0]["max_cpus"] == 98
    assert seen_kwargs[0]["max_workers"] == 12

