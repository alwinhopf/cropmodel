"""Cloud Orchestrator VM lifecycle for detached single-job, sharded, and multi-scenario queues.

Allows launching a lightweight GCE Orchestrator VM (e.g. e2-small, STANDARD provisioning)
that coordinates one or more Worker Spot VMs inside Google Cloud over the internal VPC network,
persisting live checkpoints, status, and final results to GCS before self-deleting.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
import time
from typing import Any, Sequence
import uuid

try:
    from . import cloud_runner as cli
except ImportError:
    import cloud_runner as cli
try:
    from .cloud_io import atomic_json, export_results, import_results, sha256_file
except ImportError:
    from cloud_io import atomic_json, export_results, import_results, sha256_file
try:
    from .artifact_contract import validate_completion, inventory, verify_publication
except ImportError:
    from artifact_contract import validate_completion, inventory, verify_publication
try:
    from . import job_controller as controller
except ImportError:
    import job_controller as controller

STATE_DIR = Path("/var/lib/cropmodel_orchestrator")
ORCHESTRATOR_SMALL_MACHINES: dict[str, int] = {
    "e2-micro": 2,
    "e2-small": 2,
    "e2-medium": 2,
    "e2-standard-2": 2,
    "e2-standard-4": 4,
    "e2-highmem-2": 2,
    "e2-highmem-4": 4,
    "c2d-highcpu-2": 2,
    "c2d-standard-2": 2,
    "n2-standard-2": 2,
    "n2d-standard-2": 2,
}

BUNDLE_FILES: tuple[str, ...] = (
    "cloud_io.py",
    "artifact_contract.py",
    "resource_admission.py",
    "cloud_runner.py",
    "dns_bootstrap.py",
    "dssat_worker.py",
    "job_controller.py",
    "native_ssh.py",
    "orchestrator.py",
    "orchestrator_startup.sh",
    "orchestrator_shutdown.sh",
    "payload_builder.py",
    "worker_startup.sh",
    "worker_shutdown.sh",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def validate_orchestrator_machine(machine_type: str) -> int:
    """Ensure the orchestrator VM uses a lightweight coordinator machine profile (<= 4 vCPUs)."""
    if machine_type not in ORCHESTRATOR_SMALL_MACHINES:
        supported = ", ".join(sorted(ORCHESTRATOR_SMALL_MACHINES))
        raise ValueError(f"Unsupported orchestrator machine type '{machine_type}'. Supported: {supported}")
    return ORCHESTRATOR_SMALL_MACHINES[machine_type]


def new_orchestrator_ids(run_id: str | None = None) -> tuple[str, str, str]:
    """Return (orchestrator_id, instance_name, short_hex_token)."""
    short_hex = uuid.uuid4().hex[:12]
    if run_id:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", run_id):
            raise ValueError("Invalid orchestrator run_id")
        orch_id = f"{run_id}_{short_hex}"
    else:
        orch_id = f"orch_{short_hex}"
    instance_name = f"cropmodel-orch-{short_hex}"
    return orch_id, instance_name, short_hex


def _stage_file_to_gcs(gcloud: str, local_path: Path, gcs_uri: str) -> str:
    digest = sha256_file(local_path)
    upload_timeout = min(10800, max(900, int(local_path.stat().st_size / (1024 * 1024)) + 900))
    upload_kwargs = {"timeout": upload_timeout} if upload_timeout > 900 else {}
    cli.run_command([gcloud, "storage", "cp", str(local_path), gcs_uri], **upload_kwargs)
    return digest


def _stage_resume_archive(
    gcloud: str,
    resume_dir: Path | str | None,
    scratch: Path,
    gcs_uri: str,
) -> tuple[str | None, str | None]:
    if not resume_dir:
        return None, None
    rdir = Path(resume_dir)
    if not rdir.is_dir() or not any(rdir.iterdir()):
        return None, None
    archive = scratch / f"resume_{uuid.uuid4().hex[:8]}.tar.gz"
    count = export_results(rdir, archive, prefixes=("checkpoints/", "raw_summaries/"))
    if not count:
        return None, None
    digest = _stage_file_to_gcs(gcloud, archive, gcs_uri)
    return gcs_uri, digest


def _build_orchestrator_bundle(bundle_path: Path, plan: dict[str, Any]) -> str:
    cloud_dir = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "bundle"
        stage.mkdir(parents=True, exist_ok=True)
        for name in BUNDLE_FILES:
            src = cloud_dir / name
            if src.is_file():
                shutil.copy2(src, stage / name)
        atomic_json(stage / "orchestrator_plan.json", plan)
        cli.create_posix_tarball(bundle_path, stage, exclude_patterns=[".git", "__pycache__", "*.pyc"])
    return sha256_file(bundle_path)


def launch_orchestrator_vm(
    *,
    plan: dict[str, Any],
    project_id: str | None = None,
    region: str = "europe-west1",
    zone: str = "europe-west1-b",
    orchestrator_machine_type: str = "e2-small",
    orchestrator_zone: str | None = None,
    orchestrator_spot: bool = False,
    orchestrator_boot_disk_gb: int = 30,
    orchestrator_timeout_seconds: int | None = None,
    bucket_name: str | None = None,
    output_dir: Path | str | None = None,
    wait_for_orchestrator: bool = False,
    poll_interval_seconds: int = 15,
) -> dict[str, Any]:
    """Stage the orchestrator bundle to GCS and launch the GCE Orchestrator VM."""
    if not plan.get('jobs') or any(not j.get('store_results_in_cloud',False) for j in plan['jobs']):
        raise ValueError('Detached orchestration requires explicit store_results_in_cloud=True for every job')
    validate_orchestrator_machine(orchestrator_machine_type)
    target_zone = orchestrator_zone or zone
    if not target_zone.startswith(region + "-"):
        raise ValueError("Orchestrator zone must belong to the selected region")
    if not 20 <= int(orchestrator_boot_disk_gb) <= 500:
        raise ValueError("Orchestrator boot disk size must be between 20 and 500 GB")

    gcloud = cli.find_gcloud_binary()
    project = project_id or cli.get_default_project(gcloud)
    resolved_bucket = bucket_name or f"dssat-bioenergy-{project}"
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]", resolved_bucket):
        raise ValueError("Invalid GCS bucket name")
    bucket = cli.ensure_gcs_bucket(gcloud, resolved_bucket, region, project)

    orch_id = plan["orchestrator_id"]
    instance_name = plan["instance_name"]
    orch_short = plan["orchestrator_short_id"]

    if orchestrator_timeout_seconds is None:
        total_job_timeout = sum(int(j.get("timeout_seconds", 7200)) + int(j.get("collection_timeout_seconds", 600)) for j in plan.get("jobs", []))
        orchestrator_timeout_seconds = min(604800, max(3600, total_job_timeout + 1800))
    if not 60 <= int(orchestrator_timeout_seconds) <= 604800:
        raise ValueError("Orchestrator timeout must be between 60 seconds and 7 days (604800s)")

    plan["project_id"] = project
    plan["region"] = region
    plan["orchestrator_zone"] = target_zone
    plan["bucket"] = bucket
    plan["bucket_name"] = resolved_bucket
    plan["timeout_seconds"] = int(orchestrator_timeout_seconds)

    scripts_dir = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as scratch_str:
        scratch = Path(scratch_str)
        bundle_file = scratch / "orchestrator_bundle.tar.gz"
        bundle_sha = _build_orchestrator_bundle(bundle_file, plan)
        bundle_name = "orchestrator_bundle.tar.gz"
        bundle_gcs = f"{bucket}/orchestrator/{orch_id}/staging/{bundle_name}"
        _stage_file_to_gcs(gcloud, bundle_file, bundle_gcs)

        initial_status = {
            "orchestrator_id": orch_id,
            "orchestrator_short_id": orch_short,
            "instance_name": instance_name,
            "project_id": project,
            "region": region,
            "zone": target_zone,
            "machine_type": orchestrator_machine_type,
            "provisioning_model": "SPOT" if orchestrator_spot else "STANDARD",
            "bucket": bucket,
            "status_gcs": f"{bucket}/orchestrator/{orch_id}/status.json",
            "results_gcs": f"{bucket}/orchestrator/{orch_id}/results",
            "logs_gcs": f"{bucket}/orchestrator/{orch_id}/logs/orchestrator.log",
            "status": "BOOTING",
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
            "total_jobs": len(plan.get("jobs", [])),
            "completed_jobs": 0,
            "current_job": None,
            "jobs": {j["job_id"]: {"status": "QUEUED", "mode": j["mode"]} for j in plan.get("jobs", [])},
        }
        status_path = scratch / "initial_status.json"
        atomic_json(status_path, initial_status)
        cli.run_command([gcloud, "storage", "cp", str(status_path), f"{bucket}/orchestrator/{orch_id}/status.json"])

        last_error = "Orchestrator VM creation failed"
        launched_zone = None
        for candidate in [target_zone] + [f"{region}-{s}" for s in "bcd" if f"{region}-{s}" != target_zone]:
            metadata = {
                "gcs-bucket": bucket,
                "orchestrator-id": orch_id,
                "orchestrator-short-id": orch_short,
                "bundle-tarball": bundle_name,
                "bundle-sha256": bundle_sha,
                "timeout-seconds": str(orchestrator_timeout_seconds),
            }
            metadata_files: dict[str, Path] = {
                "startup-script": scripts_dir / "orchestrator_startup.sh",
                "shutdown-script": scripts_dir / "orchestrator_shutdown.sh",
            }
            for key, value in metadata.items():
                p = scratch / key
                p.write_text(value, encoding="utf-8")
                metadata_files[key] = p
            spec = ",".join(f"{k}={v}" for k, v in metadata_files.items())
            prov_model = "SPOT" if orchestrator_spot else "STANDARD"
            create_cmd = [
                gcloud, "compute", "instances", "create", instance_name,
                f"--project={project}",
                f"--zone={candidate}",
                f"--machine-type={orchestrator_machine_type}",
                f"--provisioning-model={prov_model}",
                "--instance-termination-action=DELETE",
                f"--max-run-duration={int(orchestrator_timeout_seconds) + 600}s",
                "--scopes=cloud-platform",
                "--image-family=ubuntu-2404-lts-amd64",
                "--image-project=ubuntu-os-cloud",
                f"--boot-disk-size={int(orchestrator_boot_disk_gb)}GB",
                "--boot-disk-type=pd-balanced",
                f"--metadata-from-file={spec}",
                "--quiet",
            ]
            candidate_job = controller.RemoteJob(gcloud, project, candidate, instance_name)
            try:
                try:
                    from .resource_admission import admit
                except ImportError:
                    from resource_admission import admit
                with admit(gcloud, project, region, validate_orchestrator_machine(orchestrator_machine_type)):
                    res = cli.run_command(create_cmd, check=False)
            except BaseException:
                candidate_job.delete()
                raise
            if res.returncode == 0:
                launched_zone = candidate
                break
            candidate_job.delete()
            last_error = res.stderr or res.stdout or "Orchestrator VM creation failed"
            if any(code in last_error for code in ("ZONE_RESOURCE_POOL_EXHAUSTED", "RESOURCE_POOL_EXHAUSTED")):
                continue
            raise RuntimeError(last_error)

        if launched_zone is None:
            raise RuntimeError(last_error)

        initial_status["zone"] = launched_zone
        if output_dir:
            out_root = Path(output_dir)
            out_root.mkdir(parents=True, exist_ok=True)
            atomic_json(out_root / "orchestrator_submission.json", initial_status)

        print(
            f"Launched Cloud Orchestrator VM '{instance_name}' ({orchestrator_machine_type}, "
            f"{'SPOT' if orchestrator_spot else 'STANDARD'}) in {project}/{launched_zone}\n"
            f"  Orchestrator ID : {orch_id}\n"
            f"  Status URI      : {bucket}/orchestrator/{orch_id}/status.json\n"
            f"  Results URI     : {bucket}/orchestrator/{orch_id}/results\n"
            f"  Check status    : python workflows/cloud/cloud_runner.py orchestrator-status --orchestrator-id {orch_id} --project {project}\n"
            f"  Collect results : python workflows/cloud/cloud_runner.py orchestrator-collect --orchestrator-id {orch_id} --project {project} --output-dir {output_dir or './results'}"
        )

    if wait_for_orchestrator:
        deadline = time.monotonic() + int(orchestrator_timeout_seconds) + 600
        while time.monotonic() < deadline:
            st = orchestrator_status(orch_id, project_id=project, bucket_name=resolved_bucket, zone=launched_zone)
            state_val = st.get("status")
            if state_val in {"DONE", "ERROR"}:
                if output_dir:
                    collect_orchestrator_results(
                        orch_id,
                        output_dir=output_dir,
                        project_id=project,
                        bucket_name=resolved_bucket,
                    )
                if state_val != "DONE" or st.get("exit_code", 0) != 0:
                    raise RuntimeError(f"Cloud orchestrator '{orch_id}' failed: {st}")
                return st
            if st.get("orchestrator_vm_state") in {"TERMINATED", "STOPPED"}:
                raise RuntimeError(f"Cloud orchestrator VM '{instance_name}' terminated unexpectedly: {st}")
            time.sleep(poll_interval_seconds)
        raise TimeoutError(f"Waiting for cloud orchestrator '{orch_id}' timed out")

    return initial_status


def submit_orchestrated_job(
    payload_path: Path | str,
    run_cmd: str,
    *,
    run_id: str | None = None,
    project_id: str | None = None,
    region: str = "europe-west1",
    zone: str = "europe-west1-b",
    machine_type: str = "c2d-highcpu-16",
    output_dir: Path | str | None = None,
    timeout_seconds: int = 7200,
    spot_retries: int = 2,
    checkpoint_interval: int = 120,
    resume_dir: Path | str | None = None,
    collection_timeout_seconds: int = 600,
    weather_on_disk: bool = False,
    results_on_disk: bool = False,
    boot_disk_gb: int = 30,
    bucket_name: str | None = None,
    store_results_in_cloud: bool = False,
    orchestrator_machine_type: str = "e2-small",
    orchestrator_zone: str | None = None,
    orchestrator_spot: bool = False,
    orchestrator_boot_disk_gb: int = 30,
    wait_for_orchestrator: bool = False,
    wait_for_instances_pattern: str | None = None,
) -> dict[str, Any]:
    """Stage a single-VM job payload and delegate its execution lifecycle to a Cloud Orchestrator VM."""
    if not store_results_in_cloud:
        raise ValueError('Detached orchestration requires explicit store_results_in_cloud=True')
    controller.validate_resources(machine_type)
    validate_orchestrator_machine(orchestrator_machine_type)
    gcloud = cli.find_gcloud_binary()
    project = project_id or cli.get_default_project(gcloud)
    resolved_bucket = bucket_name or f"dssat-bioenergy-{project}"
    bucket = cli.ensure_gcs_bucket(gcloud, resolved_bucket, region, project)
    orch_id, instance_name, orch_short = new_orchestrator_ids(run_id)
    job_id = run_id or "job_01"

    with tempfile.TemporaryDirectory() as scratch_str:
        scratch = Path(scratch_str)
        payload = Path(payload_path)
        if payload.is_dir():
            archive = scratch / "payload.tar.gz"
            cli.create_posix_tarball(archive, payload)
            payload = archive
        if not payload.is_file():
            raise FileNotFoundError(payload)

        payload_gcs = f"{bucket}/orchestrator/{orch_id}/payloads/{job_id}/payload.tar.gz"
        payload_sha = _stage_file_to_gcs(gcloud, payload, payload_gcs)
        resume_gcs, resume_sha = _stage_resume_archive(
            gcloud,
            resume_dir or output_dir,
            scratch,
            f"{bucket}/orchestrator/{orch_id}/payloads/{job_id}/resume.tar.gz",
        )

        plan = {
            "schema": 1,
            "orchestrator_id": orch_id,
            "orchestrator_short_id": orch_short,
            "instance_name": instance_name,
            "flatten_single_job": True,
            "wait_for_instances_pattern": wait_for_instances_pattern,
            "jobs": [
                {
                    "job_id": job_id,
                    "mode": "single",
                    "payload_gcs": payload_gcs,
                    "payload_sha256": payload_sha,
                    "resume_gcs": resume_gcs,
                    "resume_sha256": resume_sha,
                    "run_cmd": run_cmd,
                    "region": region,
                    "zone": zone,
                    "machine_type": machine_type,
                    "timeout_seconds": int(timeout_seconds),
                    "spot_retries": int(spot_retries),
                    "checkpoint_interval": int(checkpoint_interval),
                    "collection_timeout_seconds": int(collection_timeout_seconds),
                    "weather_on_disk": bool(weather_on_disk),
                    "results_on_disk": bool(results_on_disk),
                    "boot_disk_gb": int(boot_disk_gb),
                    "store_results_in_cloud": bool(store_results_in_cloud),
                }
            ],
        }
        return launch_orchestrator_vm(
            plan=plan,
            project_id=project,
            region=region,
            zone=zone,
            orchestrator_machine_type=orchestrator_machine_type,
            orchestrator_zone=orchestrator_zone,
            orchestrator_spot=orchestrator_spot,
            orchestrator_boot_disk_gb=orchestrator_boot_disk_gb,
            orchestrator_timeout_seconds=int(timeout_seconds) + int(collection_timeout_seconds) + 1800,
            bucket_name=resolved_bucket,
            output_dir=output_dir,
            wait_for_orchestrator=wait_for_orchestrator,
        )


def _stage_sharded_job_entry(
    *,
    gcloud: str,
    bucket: str,
    orch_id: str,
    job_id: str,
    output_dir: Path,
    num_shards: int,
    max_concurrent_vms: int,
    machine_type: str,
    region: str,
    zone: str,
    timeout_seconds: int,
    spot_retries: int,
    checkpoint_interval: int,
    collection_timeout_seconds: int,
    weather_on_disk: bool,
    results_on_disk: bool,
    boot_disk_gb: int,
    store_results_in_cloud: bool,
    scratch: Path,
    build_kwargs: dict[str, Any],
) -> dict[str, Any]:
    try:
        from .payload_builder import build_sharded_payloads
    except ImportError:
        from payload_builder import build_sharded_payloads

    controller.validate_resources(machine_type, max_concurrent_vms)
    staging_dir = output_dir / "shards_staging"
    shard_records = build_sharded_payloads(staging_dir, num_shards, **build_kwargs)
    plan_meta = json.loads((staging_dir / "shard_plan.json").read_text(encoding="utf-8"))

    staged_shards: list[dict[str, Any]] = []
    for rec in shard_records:
        sname = rec["shard_name"]
        p_path = Path(rec["payload_path"])
        p_gcs = f"{bucket}/orchestrator/{orch_id}/payloads/{job_id}/{sname}.tar.gz"
        p_sha = _stage_file_to_gcs(gcloud, p_path, p_gcs)
        local_shard_dir = output_dir / "shards" / sname
        r_gcs, r_sha = _stage_resume_archive(
            gcloud,
            local_shard_dir,
            scratch,
            f"{bucket}/orchestrator/{orch_id}/payloads/{job_id}/{sname}_resume.tar.gz",
        )
        staged_shards.append(
            {
                "shard_index": rec["shard_index"],
                "shard_name": sname,
                "payload_gcs": p_gcs,
                "payload_sha256": p_sha,
                "payload_fingerprint": rec["payload_fingerprint"],
                "resume_gcs": r_gcs,
                "resume_sha256": r_sha,
                "point_ids": rec["point_ids"],
                "output_name": rec["output_name"],
            }
        )

    batches = max(1, (len(staged_shards) + int(max_concurrent_vms) - 1) // int(max_concurrent_vms))
    return {
        "job_id": job_id,
        "mode": "sharded",
        "shards": staged_shards,
        "expected_point_ids": plan_meta["expected_point_ids"],
        "output_name": build_kwargs.get("output_name", "cloud_results.csv"),
        "max_concurrent_vms": int(max_concurrent_vms),
        "region": region,
        "zone": zone,
        "machine_type": machine_type,
        "timeout_seconds": int(timeout_seconds),
        "est_total_timeout_seconds": batches * (int(timeout_seconds) + int(collection_timeout_seconds)),
        "spot_retries": int(spot_retries),
        "checkpoint_interval": int(checkpoint_interval),
        "collection_timeout_seconds": int(collection_timeout_seconds),
        "weather_on_disk": bool(weather_on_disk),
        "results_on_disk": bool(results_on_disk),
        "boot_disk_gb": int(boot_disk_gb),
        "store_results_in_cloud": bool(store_results_in_cloud),
    }


def submit_orchestrated_sharded_job(
    *,
    output_dir: Path | str,
    num_shards: int,
    max_concurrent_vms: int = 1,
    machine_type: str = "c2d-highcpu-4",
    project_id: str | None = None,
    region: str = "europe-west1",
    zone: str = "europe-west1-b",
    timeout_seconds: int = 7200,
    spot_retries: int = 2,
    checkpoint_interval: int = 120,
    collection_timeout_seconds: int = 600,
    weather_on_disk: bool = False,
    results_on_disk: bool = False,
    boot_disk_gb: int = 30,
    store_results_in_cloud: bool = False,
    bucket_name: str | None = None,
    run_id: str | None = None,
    orchestrator_machine_type: str = "e2-small",
    orchestrator_zone: str | None = None,
    orchestrator_spot: bool = False,
    orchestrator_boot_disk_gb: int = 30,
    wait_for_orchestrator: bool = False,
    wait_for_instances_pattern: str | None = None,
    **build_kwargs: Any,
) -> dict[str, Any]:
    """Build sharded payloads locally, upload them to GCS, and coordinate all shards on a Cloud Orchestrator VM."""
    if not store_results_in_cloud: raise ValueError('Detached orchestration requires explicit store_results_in_cloud=True')
    validate_orchestrator_machine(orchestrator_machine_type)
    gcloud = cli.find_gcloud_binary()
    project = project_id or cli.get_default_project(gcloud)
    resolved_bucket = bucket_name or f"dssat-bioenergy-{project}"
    bucket = cli.ensure_gcs_bucket(gcloud, resolved_bucket, region, project)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    orch_id, instance_name, orch_short = new_orchestrator_ids(run_id or out_dir.name)
    job_id = run_id or out_dir.name or "sharded_job"

    with tempfile.TemporaryDirectory() as scratch_str:
        scratch = Path(scratch_str)
        job_entry = _stage_sharded_job_entry(
            gcloud=gcloud,
            bucket=bucket,
            orch_id=orch_id,
            job_id=job_id,
            output_dir=out_dir,
            num_shards=num_shards,
            max_concurrent_vms=max_concurrent_vms,
            machine_type=machine_type,
            region=region,
            zone=zone,
            timeout_seconds=timeout_seconds,
            spot_retries=spot_retries,
            checkpoint_interval=checkpoint_interval,
            collection_timeout_seconds=collection_timeout_seconds,
            weather_on_disk=weather_on_disk,
            results_on_disk=results_on_disk,
            boot_disk_gb=boot_disk_gb,
            store_results_in_cloud=store_results_in_cloud,
            scratch=scratch,
            build_kwargs=build_kwargs,
        )
        plan = {
            "schema": 1,
            "orchestrator_id": orch_id,
            "orchestrator_short_id": orch_short,
            "instance_name": instance_name,
            "flatten_single_job": True,
            "wait_for_instances_pattern": wait_for_instances_pattern,
            "jobs": [job_entry],
        }
        orch_timeout = min(604800, int(job_entry["est_total_timeout_seconds"]) + 1800)
        st = launch_orchestrator_vm(
            plan=plan,
            project_id=project,
            region=region,
            zone=zone,
            orchestrator_machine_type=orchestrator_machine_type,
            orchestrator_zone=orchestrator_zone,
            orchestrator_spot=orchestrator_spot,
            orchestrator_boot_disk_gb=orchestrator_boot_disk_gb,
            orchestrator_timeout_seconds=orch_timeout,
            bucket_name=resolved_bucket,
            output_dir=out_dir,
            wait_for_orchestrator=wait_for_orchestrator,
        )
        if wait_for_orchestrator and (out_dir / "completion.json").is_file():
            return json.loads((out_dir / "completion.json").read_text(encoding="utf-8"))
        return st


def submit_orchestrated_queue(
    jobs: Sequence[dict[str, Any]],
    *,
    output_dir: Path | str | None = None,
    project_id: str | None = None,
    region: str = "europe-west1",
    zone: str = "europe-west1-b",
    bucket_name: str | None = None,
    run_id: str | None = None,
    orchestrator_machine_type: str = "e2-small",
    orchestrator_zone: str | None = None,
    orchestrator_spot: bool = False,
    orchestrator_boot_disk_gb: int = 30,
    orchestrator_timeout_seconds: int | None = None,
    wait_for_orchestrator: bool = False,
    wait_for_instances_pattern: str | None = None,
) -> dict[str, Any]:
    """Submit a multi-job queue (single and/or sharded jobs) to a single Cloud Orchestrator VM."""
    if any(not j.get('store_results_in_cloud',False) for j in jobs):
        raise ValueError('Detached queues require explicit store_results_in_cloud=True for every job')
    if not jobs:
        raise ValueError("At least one job specification is required for submit_orchestrated_queue")
    validate_orchestrator_machine(orchestrator_machine_type)
    gcloud = cli.find_gcloud_binary()
    project = project_id or cli.get_default_project(gcloud)
    resolved_bucket = bucket_name or f"dssat-bioenergy-{project}"
    bucket = cli.ensure_gcs_bucket(gcloud, resolved_bucket, region, project)
    orch_id, instance_name, orch_short = new_orchestrator_ids(run_id or "queue")

    staged_jobs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    est_timeout = 1800

    with tempfile.TemporaryDirectory() as scratch_str:
        scratch = Path(scratch_str)
        for idx, spec in enumerate(jobs, 1):
            job_id = str(spec.get("job_id") or f"job_{idx:02d}")
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", job_id):
                raise ValueError(f"Invalid job_id '{job_id}'")
            if job_id in seen_ids:
                raise ValueError(f"Duplicate job_id in orchestrator queue: {job_id}")
            seen_ids.add(job_id)

            mode = str(spec.get("mode", "single")).lower()
            j_region = str(spec.get("region", region))
            j_zone = str(spec.get("zone", zone))
            j_machine = str(spec.get("machine_type", "c2d-highcpu-8"))
            j_timeout = int(spec.get("timeout_seconds", 7200))
            j_retries = int(spec.get("spot_retries", 2))
            j_ckpt = int(spec.get("checkpoint_interval", 120))
            j_collect = int(spec.get("collection_timeout_seconds", 600))
            j_w_disk = bool(spec.get("weather_on_disk", False))
            j_r_disk = bool(spec.get("results_on_disk", False))
            j_boot_gb = int(spec.get("boot_disk_gb", 30))
            j_store = bool(spec.get("store_results_in_cloud", False))

            if mode == "single":
                controller.validate_resources(j_machine)
                payload = Path(spec["payload_path"])
                if payload.is_dir():
                    archive = scratch / f"{job_id}_payload.tar.gz"
                    cli.create_posix_tarball(archive, payload)
                    payload = archive
                if not payload.is_file():
                    raise FileNotFoundError(payload)
                p_gcs = f"{bucket}/orchestrator/{orch_id}/payloads/{job_id}/payload.tar.gz"
                p_sha = _stage_file_to_gcs(gcloud, payload, p_gcs)
                r_gcs, r_sha = _stage_resume_archive(
                    gcloud,
                    spec.get("resume_dir"),
                    scratch,
                    f"{bucket}/orchestrator/{orch_id}/payloads/{job_id}/resume.tar.gz",
                )
                staged_jobs.append(
                    {
                        "job_id": job_id,
                        "mode": "single",
                        "payload_gcs": p_gcs,
                        "payload_sha256": p_sha,
                        "resume_gcs": r_gcs,
                        "resume_sha256": r_sha,
                        "run_cmd": str(spec.get("run_cmd", "/usr/bin/python3 dssat_worker.py")),
                        "region": j_region,
                        "zone": j_zone,
                        "machine_type": j_machine,
                        "timeout_seconds": j_timeout,
                        "spot_retries": j_retries,
                        "checkpoint_interval": j_ckpt,
                        "collection_timeout_seconds": j_collect,
                        "weather_on_disk": j_w_disk,
                        "results_on_disk": j_r_disk,
                        "boot_disk_gb": j_boot_gb,
                        "store_results_in_cloud": j_store,
                    }
                )
                est_timeout += j_timeout + j_collect
            elif mode == "sharded":
                j_out = Path(spec.get("output_dir") or (Path(output_dir) / job_id if output_dir else scratch / job_id))
                j_out.mkdir(parents=True, exist_ok=True)
                build_kwargs = dict(spec.get("build_kwargs") or {})
                for k in (
                    "weather_dir", "soil_path", "template_path", "source_dir", "spatial_meta",
                    "treatments", "run_mode", "sequence_start", "sequence_end",
                    "expected_rows_per_treatment", "genotype_dir", "save_raw_summaries",
                    "require_cropland", "weather_source", "soil_source", "resolution_km",
                    "output_name", "point_ids", "verify_binary_sha256", "verify_fingerprint",
                ):
                    if k in spec and k not in build_kwargs:
                        build_kwargs[k] = spec[k]
                entry = _stage_sharded_job_entry(
                    gcloud=gcloud,
                    bucket=bucket,
                    orch_id=orch_id,
                    job_id=job_id,
                    output_dir=j_out,
                    num_shards=int(spec["num_shards"]),
                    max_concurrent_vms=int(spec.get("max_concurrent_vms", 1)),
                    machine_type=j_machine,
                    region=j_region,
                    zone=j_zone,
                    timeout_seconds=j_timeout,
                    spot_retries=j_retries,
                    checkpoint_interval=j_ckpt,
                    collection_timeout_seconds=j_collect,
                    weather_on_disk=j_w_disk,
                    results_on_disk=j_r_disk,
                    boot_disk_gb=j_boot_gb,
                    store_results_in_cloud=j_store,
                    scratch=scratch,
                    build_kwargs=build_kwargs,
                )
                staged_jobs.append(entry)
                est_timeout += int(entry["est_total_timeout_seconds"])
            else:
                raise ValueError(f"Unsupported job mode '{mode}' for job '{job_id}'")

        plan = {
            "schema": 1,
            "orchestrator_id": orch_id,
            "orchestrator_short_id": orch_short,
            "instance_name": instance_name,
            "flatten_single_job": False,
            "wait_for_instances_pattern": wait_for_instances_pattern,
            "jobs": staged_jobs,
        }
        return launch_orchestrator_vm(
            plan=plan,
            project_id=project,
            region=region,
            zone=zone,
            orchestrator_machine_type=orchestrator_machine_type,
            orchestrator_zone=orchestrator_zone,
            orchestrator_spot=orchestrator_spot,
            orchestrator_boot_disk_gb=orchestrator_boot_disk_gb,
            orchestrator_timeout_seconds=orchestrator_timeout_seconds or min(604800, est_timeout),
            bucket_name=resolved_bucket,
            output_dir=output_dir,
            wait_for_orchestrator=wait_for_orchestrator,
        )


def orchestrator_status(
    orchestrator_id: str,
    *,
    project_id: str | None = None,
    bucket_name: str | None = None,
    zone: str | None = None,
) -> dict[str, Any]:
    """Query GCS status.json and live GCE instance states for an orchestrated run."""
    gcloud = cli.find_gcloud_binary()
    project = project_id or cli.get_default_project(gcloud)
    resolved_bucket = bucket_name or f"dssat-bioenergy-{project}"
    status_uri = f"gs://{resolved_bucket}/orchestrator/{orchestrator_id}/status.json"

    res = None
    for _ in range(3):
        res = cli.run_command([gcloud, "storage", "cat", status_uri], check=False)
        if res.returncode == 0 and res.stdout.strip():
            break
        time.sleep(1)
    if res is None or res.returncode != 0 or not res.stdout.strip():
        raise FileNotFoundError(f"Could not read orchestrator status at {status_uri}")
    doc = json.loads(res.stdout)

    done_uri = f"gs://{resolved_bucket}/orchestrator/{orchestrator_id}/DONE"
    done_res = cli.run_command([gcloud, "storage", "cat", done_uri], check=False)
    if done_res.returncode == 0 and done_res.stdout.strip():
        try:
            done_doc = json.loads(done_res.stdout)
            if done_doc.get("status") in {"DONE", "ERROR"}:
                doc["status"] = done_doc["status"]
                doc["exit_code"] = done_doc.get("exit_code", 0)
        except ValueError:
            pass

    instance_name = doc.get("instance_name")
    orch_short = doc.get("orchestrator_short_id") or orchestrator_id.rsplit("_", 1)[-1]
    target_zone = zone or doc.get("zone")

    if instance_name:
        list_cmd = [
            gcloud, "compute", "instances", "list",
            f"--project={project}",
            f"--filter=name={instance_name}",
            "--format=value(status)",
        ]
        if target_zone:
            list_cmd.append(f"--zones={target_zone}")
        vm_res = cli.run_command(list_cmd, check=False)
        doc["orchestrator_vm_state"] = vm_res.stdout.strip() if vm_res.returncode == 0 and vm_res.stdout.strip() else "ABSENT"

    worker_cmd = [
        gcloud, "compute", "instances", "list",
        f"--project={project}",
        f"--filter=name~'^cmw-{orch_short}-'",
        "--format=value(name,zone,status)",
    ]
    w_res = cli.run_command(worker_cmd, check=False)
    workers = []
    if w_res.returncode == 0 and w_res.stdout.strip():
        for line in w_res.stdout.strip().splitlines():
            parts = line.split()
            if len(parts) >= 3:
                workers.append({"name": parts[0], "zone": parts[1], "status": parts[2]})
    doc["active_worker_vms"] = workers
    return doc


def collect_orchestrator_results(
    orchestrator_id: str,
    output_dir: Path | str,
    *,
    project_id: str | None = None,
    bucket_name: str | None = None,
    cleanup_cloud: bool = False,
) -> dict[str, Any]:
    """Download results, checkpoints, status, and logs from GCS for an orchestrated run and verify checksums."""
    gcloud = cli.find_gcloud_binary()
    project = project_id or cli.get_default_project(gcloud)
    resolved_bucket = bucket_name or f"dssat-bioenergy-{project}"
    base_uri = f"gs://{resolved_bucket}/orchestrator/{orchestrator_id}"

    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    st = orchestrator_status(orchestrator_id, project_id=project, bucket_name=resolved_bucket)
    atomic_json(out_path / "orchestrator_status.json", st)

    transfer = cli.run_command([gcloud, "storage", "rsync", f"{base_uri}/results", str(out_path), "--recursive"])
    if transfer.returncode: raise RuntimeError('Result download failed; cloud results retained')
    logs_dir = out_path / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    cli.run_command([gcloud, "storage", "cp", f"{base_uri}/logs/orchestrator.log", str(logs_dir / "orchestrator.log")], check=False)

    verified_completions: list[str] = []
    for comp_path in sorted(out_path.rglob("completion.json")):
        comp = json.loads(comp_path.read_text(encoding="utf-8"))
        out_name = comp.get("output_name")
        expected_sha = comp.get("output_sha256")
        if out_name and expected_sha:
            csv_path = comp_path.parent / out_name
            if not csv_path.is_file():
                raise FileNotFoundError(f"Expected output CSV missing for {comp_path}: {csv_path}")
            actual_sha = sha256_file(csv_path)
            if actual_sha != expected_sha:
                raise ValueError(f"Output SHA-256 mismatch for {csv_path}: expected {expected_sha}, got {actual_sha}")
            verified_completions.append(str(comp_path.relative_to(out_path)))

    if st.get('status') == 'DONE':
        jobs = st.get('jobs', {})
        verify_publication(out_path, jobs)
        for jid, job in jobs.items():
            if job.get('status') != 'DONE': raise ValueError('Incomplete job in completed orchestrator')
            # A single flattened job writes completion.json at the root.
            directory = out_path if len(jobs)==1 and (out_path/'completion.json').exists() else out_path/jid
            validate_completion(directory)
        if not verified_completions: raise ValueError('No verified completion records; cloud results retained')
    if cleanup_cloud and st.get("status") == "DONE":
        cli.run_command([gcloud, "storage", "rm", "--recursive", base_uri])

    return {
        "orchestrator_id": orchestrator_id,
        "status": st.get("status"),
        "output_dir": str(out_path),
        "verified_completions": verified_completions,
    }


def teardown_orchestrator(
    orchestrator_id: str,
    *,
    project_id: str | None = None,
    zone: str = "europe-west1-b",
    bucket_name: str | None = None,
) -> dict[str, Any]:
    """Terminate an Orchestrator VM and any active child Worker VMs it spawned."""
    gcloud = cli.find_gcloud_binary()
    project = project_id or cli.get_default_project(gcloud)
    orch_short = orchestrator_id.rsplit("_", 1)[-1].rsplit("-", 1)[-1]
    instance_name = orchestrator_id if orchestrator_id.startswith("cropmodel-orch-") else f"cropmodel-orch-{orch_short}"

    deleted_workers: list[str] = []
    w_res = cli.run_command(
        [
            gcloud, "compute", "instances", "list",
            f"--project={project}",
            f"--filter=name~'^cmw-{orch_short}-'",
            "--format=value(name,zone)",
        ],
        check=False,
    )
    if w_res.returncode == 0 and w_res.stdout.strip():
        for line in w_res.stdout.strip().splitlines():
            parts = line.split()
            if len(parts) >= 2:
                controller.RemoteJob(gcloud, project, parts[1], parts[0]).delete()
                deleted_workers.append(parts[0])

    controller.RemoteJob(gcloud, project, zone, instance_name).delete()
    return {
        "orchestrator_instance": instance_name,
        "deleted_workers": deleted_workers,
    }


def execute_orchestrator_plan(plan_path: Path | str) -> int:
    """Internal entrypoint run on the Cloud Orchestrator VM to execute the staged plan."""
    try:
        from .payload_builder import CLOUD_SCHEMA, merge_shard_results
    except ImportError:
        from payload_builder import CLOUD_SCHEMA, merge_shard_results

    plan_file = Path(plan_path).resolve()
    work_dir = plan_file.parent
    outputs_root = work_dir / "outputs"
    outputs_root.mkdir(parents=True, exist_ok=True)
    state_dir = STATE_DIR if STATE_DIR.is_dir() else work_dir

    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    if any(not j.get('store_results_in_cloud',False) for j in plan.get('jobs',[])):
        raise ValueError('Detached plans require explicit cloud result storage')
    orch_id = plan["orchestrator_id"]
    orch_short = plan["orchestrator_short_id"]
    instance_name = plan["instance_name"]
    project = plan["project_id"]
    bucket = plan["bucket"]
    flatten_single = bool(plan.get("flatten_single_job", False)) and len(plan.get("jobs", [])) == 1
    gcloud = cli.find_gcloud_binary()

    status_doc: dict[str, Any] = {
        "orchestrator_id": orch_id,
        "orchestrator_short_id": orch_short,
        "instance_name": instance_name,
        "project_id": project,
        "bucket": bucket,
        "status": "RUNNING",
        "exit_code": 0,
        "started_at": _utc_now(),
        "updated_at": _utc_now(),
        "total_jobs": len(plan.get("jobs", [])),
        "completed_jobs": 0,
        "current_job": None,
        "jobs": {
            j["job_id"]: {"status": "QUEUED", "mode": j["mode"], "checkpoints_collected": 0}
            for j in plan.get("jobs", [])
        },
    }
    status_lock = threading.Lock()
    publication = {"schema":1,"jobs":{}}
    stop_heartbeat = threading.Event()

    def _publish_status() -> None:
        with status_lock:
            status_doc["updated_at"] = _utc_now()
            for j in plan.get("jobs", []):
                jid = j["job_id"]
                jdir = outputs_root if flatten_single else outputs_root / jid
                if jdir.is_dir():
                    ckpts = list(jdir.rglob("checkpoints/*.json.gz"))
                    status_doc["jobs"][jid]["checkpoints_collected"] = len(ckpts)
            local_status = state_dir / "status.json"
            atomic_json(local_status, status_doc)
            cli.run_command(
                [gcloud, "storage", "cp", str(local_status), f"{bucket}/orchestrator/{orch_id}/status.json"],
                check=False,
            )

    def _heartbeat_loop() -> None:
        while not stop_heartbeat.wait(30):
            try:
                _publish_status()
            except Exception:
                pass

    hb_thread = threading.Thread(target=_heartbeat_loop, daemon=True)
    hb_thread.start()
    _publish_status()

    worker_prefix = f"cmw-{orch_short}"
    staging_root = work_dir / "job_staging"
    staging_root.mkdir(parents=True, exist_ok=True)

    wait_pattern = plan.get("wait_for_instances_pattern")
    if wait_pattern:
        sys.stderr.write(f"Waiting for existing GCE instances matching '{wait_pattern}' to terminate...\n")
        sys.stderr.flush()
        with status_lock:
            status_doc["status"] = "WAITING_FOR_EXISTING_INSTANCES"
            status_doc["waiting_for"] = str(wait_pattern)
        _publish_status()
        while True:
            res = cli.run_command(
                [
                    gcloud, "compute", "instances", "list",
                    f"--project={project}",
                    f"--filter=name~'{wait_pattern}' AND status=RUNNING",
                    "--format=value(name)",
                ],
                check=False,
            )
            running_names = res.stdout.strip().split() if res.returncode == 0 and res.stdout.strip() else []
            running_names = [
                n for n in running_names
                if n != instance_name and not n.startswith(worker_prefix) and not n.startswith("cropmodel-orch-")
            ]
            if not running_names:
                sys.stderr.write(f"No running instances matching '{wait_pattern}' found. Proceeding with execution.\n")
                sys.stderr.flush()
                with status_lock:
                    status_doc["status"] = "RUNNING"
                    status_doc.pop("waiting_for", None)
                _publish_status()
                break
            sys.stderr.write(f"Waiting for running instances to terminate: {running_names} (checking again in 30s)\n")
            sys.stderr.flush()
            time.sleep(30)

    try:
        for job in plan.get("jobs", []):
            jid = job["job_id"]
            mode = job["mode"]
            job_out = outputs_root if flatten_single else (outputs_root / jid)
            job_out.mkdir(parents=True, exist_ok=True)

            with status_lock:
                status_doc["current_job"] = jid
                status_doc["jobs"][jid]["status"] = "RUNNING"
                status_doc["jobs"][jid]["started_at"] = _utc_now()
            _publish_status()

            if mode == "single":
                local_payload = staging_root / f"{jid}_payload.tar.gz"
                cli.run_command([gcloud, "storage", "cp", job["payload_gcs"], str(local_payload)])
                if sha256_file(local_payload) != job["payload_sha256"]:
                    raise ValueError(f"Staged payload SHA-256 mismatch for job {jid}")

                if job.get("resume_gcs"):
                    local_resume = staging_root / f"{jid}_resume.tar.gz"
                    cli.run_command([gcloud, "storage", "cp", job["resume_gcs"], str(local_resume)])
                    if job.get("resume_sha256") and sha256_file(local_resume) != job["resume_sha256"]:
                        raise ValueError(f"Resume archive SHA-256 mismatch for job {jid}")
                    import_results(local_resume, job_out)
                    local_resume.unlink(missing_ok=True)

                code = controller.submit_job(
                    payload_path=local_payload,
                    run_cmd=job["run_cmd"],
                    run_id=jid,
                    instance_name=worker_prefix,
                    project_id=project,
                    region=job["region"],
                    zone=job["zone"],
                    machine_type=job["machine_type"],
                    output_dir=job_out,
                    resume_dir=job_out,
                    poll=True,
                    timeout_seconds=int(job["timeout_seconds"]),
                    store_results_in_cloud=bool(job.get("store_results_in_cloud", False)),
                    spot_retries=int(job.get("spot_retries", 2)),
                    checkpoint_interval=int(job.get("checkpoint_interval", 120)),
                    collection_timeout_seconds=int(job.get("collection_timeout_seconds", 600)),
                    weather_on_disk=bool(job.get("weather_on_disk", False)),
                    results_on_disk=bool(job.get("results_on_disk", False)),
                    boot_disk_gb=int(job.get("boot_disk_gb", 30)),
                    bucket_name=plan["bucket_name"],
                )
                comp = validate_completion(job_out)
                final_csv = job_out / comp['output_name']
                local_payload.unlink(missing_ok=True)
                cli.run_command([gcloud, "storage", "rm", job["payload_gcs"]], check=False)
                if code != 0:
                    raise RuntimeError(f"Single job {jid} failed with exit code {code}")

            elif mode == "sharded":
                shards = job["shards"]
                max_vms = int(job.get("max_concurrent_vms", 1))
                errors: list[str] = []

                def _run_shard(srec: dict[str, Any]) -> Path:
                    sname = srec["shard_name"]
                    s_artifacts = job_out / "shards" / sname
                    s_artifacts.mkdir(parents=True, exist_ok=True)
                    comp_file = s_artifacts / "completion.json"
                    shard_csv = s_artifacts / srec["output_name"]

                    if srec.get("resume_gcs"):
                        s_resume = staging_root / f"{jid}_{sname}_resume.tar.gz"
                        cli.run_command([gcloud, "storage", "cp", srec["resume_gcs"], str(s_resume)])
                        if srec.get("resume_sha256") and sha256_file(s_resume) != srec["resume_sha256"]:
                            raise ValueError(f"Shard resume SHA-256 mismatch for {sname}")
                        import_results(s_resume, s_artifacts)
                        s_resume.unlink(missing_ok=True)

                    if comp_file.is_file() and shard_csv.is_file():
                        try:
                            comp = json.loads(comp_file.read_text(encoding="utf-8"))
                            if (
                                comp.get("status") == "SUCCESS"
                                and comp.get("fingerprint") == srec["payload_fingerprint"]
                                and int(comp.get("cloud_schema", 0)) == CLOUD_SCHEMA
                                and sha256_file(shard_csv) == comp.get("output_sha256")
                                and sorted(comp.get("successful_point_ids", [])) == sorted(srec["point_ids"])
                            ):
                                validate_completion(s_artifacts, srec["payload_fingerprint"], srec["point_ids"])
                                return s_artifacts
                        except Exception:
                            pass

                    s_payload = staging_root / f"{jid}_{sname}.tar.gz"
                    cli.run_command([gcloud, "storage", "cp", srec["payload_gcs"], str(s_payload)])
                    if sha256_file(s_payload) != srec["payload_sha256"]:
                        raise ValueError(f"Shard payload SHA-256 mismatch for {sname}")

                    code = controller.submit_job(
                        payload_path=s_payload,
                        run_cmd="/usr/bin/python3 dssat_worker.py",
                        run_id=sname,
                        instance_name=worker_prefix,
                        project_id=project,
                        region=job["region"],
                        zone=job["zone"],
                        machine_type=job["machine_type"],
                        output_dir=s_artifacts,
                        resume_dir=s_artifacts,
                        poll=True,
                        timeout_seconds=int(job["timeout_seconds"]),
                        store_results_in_cloud=bool(job.get("store_results_in_cloud", False)),
                        spot_retries=int(job.get("spot_retries", 2)),
                        checkpoint_interval=int(job.get("checkpoint_interval", 120)),
                        collection_timeout_seconds=int(job.get("collection_timeout_seconds", 600)),
                        weather_on_disk=bool(job.get("weather_on_disk", False)),
                        results_on_disk=bool(job.get("results_on_disk", False)),
                        boot_disk_gb=int(job.get("boot_disk_gb", 30)),
                        bucket_name=plan["bucket_name"],
                    )
                    s_payload.unlink(missing_ok=True)
                    # Keep staged payload in GCS intact for reproducibility
                    if code != 0:
                        raise RuntimeError(f"Shard {sname} failed with exit code {code}")
                    shard_out = job_out / "shards" / sname
                    cli.run_command(
                        [
                            gcloud, "storage", "rsync", str(shard_out),
                            f"{bucket}/orchestrator/{orch_id}/results/{jid}/shards/{sname}",
                            "--recursive", "--exclude=.*[.]tmp$",
                        ],
                        check=False,
                    )
                    return s_artifacts

                with ThreadPoolExecutor(max_workers=max_vms) as pool:
                    fmap = {pool.submit(_run_shard, rec): rec for rec in shards}
                    for fut in as_completed(fmap):
                        rec = fmap[fut]
                        try:
                            fut.result()
                        except Exception as exc:
                            errors.append(f"{rec['shard_name']}: {exc}")

                if errors:
                    raise RuntimeError("One or more shards failed: " + "; ".join(errors))

                ordered_dirs = [job_out / "shards" / rec["shard_name"] for rec in shards]
                final_csv = job_out / job.get("output_name", "cloud_results.csv")
                merged = merge_shard_results(
                    ordered_dirs,
                    final_csv,
                    job_out / "completion.json",
                    expected_point_ids=job["expected_point_ids"],
                )
                if merged.get("status") != "SUCCESS":
                    raise RuntimeError(f"Merged shard output incomplete for {jid}: {merged}")

            validate_completion(job_out)
            published = cli.run_command([gcloud, 'storage', 'rsync', str(job_out),
                f'{bucket}/orchestrator/{orch_id}/results/{jid}', '--recursive', '--exclude=.*[.]tmp$'])
            if published.returncode: raise RuntimeError('Result publication failed')
            cli.run_command(
                [
                    gcloud, "storage", "cp", str(final_csv),
                    f"{bucket}/orchestrator/{orch_id}/results/{jid}/{job.get('output_name', 'cloud_results.csv')}",
                ],
            )
            cli.run_command(
                [
                    gcloud, "storage", "cp", str(job_out / "completion.json"),
                    f"{bucket}/orchestrator/{orch_id}/results/{jid}/completion.json",
                ],
            )
            accepted = validate_completion(job_out)
            publication['jobs'][jid] = dict(directory=job_out.relative_to(outputs_root).as_posix(),
                fingerprint=accepted['fingerprint'], files=inventory(job_out))
            with status_lock:
                status_doc["jobs"][jid]["status"] = "DONE"
                status_doc["jobs"][jid]["finished_at"] = _utc_now()
                status_doc["completed_jobs"] = int(status_doc["completed_jobs"]) + 1
            _publish_status()

        atomic_json(outputs_root/'publication.json', publication)
        sync = cli.run_command([gcloud,'storage','rsync',str(outputs_root),
            f'{bucket}/orchestrator/{orch_id}/results','--recursive','--exclude=.*[.]tmp$'])
        if sync.returncode: raise RuntimeError('Final artifact publication failed')
        with status_lock:
            status_doc["status"] = "DONE"
            status_doc["exit_code"] = 0
            status_doc["current_job"] = None
            status_doc["finished_at"] = _utc_now()
        _publish_status()
        return 0

    except Exception as exc:
        with status_lock:
            cur = status_doc.get("current_job")
            if cur and cur in status_doc["jobs"]:
                status_doc["jobs"][cur]["status"] = "ERROR"
                status_doc["jobs"][cur]["error"] = str(exc)
            status_doc["status"] = "ERROR"
            status_doc["exit_code"] = 1
            status_doc["error"] = str(exc)
            status_doc["finished_at"] = _utc_now()
        _publish_status()
        raise
    finally:
        stop_heartbeat.set()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "_execute-plan":
        sys.exit(execute_orchestrator_plan(sys.argv[2]))
    raise SystemExit("Usage: orchestrator.py _execute-plan <orchestrator_plan.json>")
