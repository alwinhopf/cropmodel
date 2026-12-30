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
try:
    from . import resource_admission as admission
except ImportError:
    import resource_admission as admission
try:
    from . import oci_provider
except ImportError:
    import oci_provider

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
    "oci_provider.py",
    "oci_orchestrator_startup.sh",
    "oci_orchestrator_shutdown.sh",
    "oci_worker_startup.sh",
    "oci_worker_shutdown.sh",
    "orchestrator.py",
    "orchestrator_startup.sh",
    "orchestrator_shutdown.sh",
    "payload_builder.py",
    "worker_startup.sh",
    "worker_shutdown.sh",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def validate_orchestrator_machine(
    machine_type: str | None,
    *,
    provider: str = "gcp",
    ocpus: int | None = None,
    memory_gb: int | None = None,
) -> int:
    """Ensure the orchestrator VM uses a lightweight coordinator machine profile (<= 4 vCPUs)."""
    if oci_provider.normalize_provider(provider) == "oci":
        return oci_provider.validate_oci_orchestrator_machine(
            machine_type, ocpus=ocpus, memory_gb=memory_gb
        )
    if machine_type not in ORCHESTRATOR_SMALL_MACHINES:
        supported = ", ".join(sorted(ORCHESTRATOR_SMALL_MACHINES))
        raise ValueError(f"Unsupported orchestrator machine type '{machine_type}'. Supported: {supported}")
    return ORCHESTRATOR_SMALL_MACHINES[machine_type]


class _CloudStore:
    """Unified Object Storage operations for GCS ('gcp') and OCI Object Storage ('oci')."""

    def __init__(
        self,
        provider: str,
        cli_bin: str,
        bucket_uri: str,
        bucket_name: str,
        *,
        namespace: str | None = None,
        oci_config: Path | str | None = None,
        oci_profile: str | None = None,
    ):
        self.provider = provider
        self.cli_bin = cli_bin
        self.bucket_uri = bucket_uri.rstrip("/")
        self.bucket_name = bucket_name
        self.namespace = namespace
        self.oci_config = oci_config
        self.oci_profile = oci_profile

    def uri(self, rel_path: str) -> str:
        clean = rel_path.lstrip("/")
        if self.provider == "oci":
            return f"oci://{self.namespace}/{self.bucket_name}/{clean}"
        return f"{self.bucket_uri}/{clean}"

    def _rel_object(self, rel_or_uri: str) -> str:
        prefix = f"oci://{self.namespace}/{self.bucket_name}/"
        if rel_or_uri.startswith(prefix):
            return rel_or_uri[len(prefix):]
        if rel_or_uri.startswith("oci://"):
            parts = rel_or_uri[len("oci://"):].split("/", 2)
            return parts[2] if len(parts) == 3 else rel_or_uri
        return rel_or_uri.lstrip("/")

    def put_file(self, local_path: Path, rel_path: str) -> str:
        digest = sha256_file(local_path)
        upload_timeout = min(10800, max(900, int(local_path.stat().st_size / (1024 * 1024)) + 900))
        if self.provider == "oci":
            oci_provider.oci_object_put(
                self.cli_bin, self.namespace or "", self.bucket_name,
                self._rel_object(rel_path), local_path,
                oci_config=self.oci_config, oci_profile=self.oci_profile, timeout=upload_timeout,
            )
        else:
            upload_kwargs = {"timeout": upload_timeout} if upload_timeout > 900 else {}
            cli.run_command([self.cli_bin, "storage", "cp", str(local_path), self.uri(rel_path)], **upload_kwargs)
        return digest

    def put_json_or_file(self, local_path: Path, rel_path: str, *, check: bool = True) -> None:
        if self.provider == "oci":
            oci_provider.oci_object_put(
                self.cli_bin, self.namespace or "", self.bucket_name,
                self._rel_object(rel_path), local_path,
                oci_config=self.oci_config, oci_profile=self.oci_profile, check=check,
            )
        else:
            cli.run_command([self.cli_bin, "storage", "cp", str(local_path), self.uri(rel_path)], check=check)

    def get_file(self, rel_or_uri: str, local_path: Path, *, check: bool = True):
        if self.provider == "oci":
            return oci_provider.oci_object_get(
                self.cli_bin, self.namespace or "", self.bucket_name,
                self._rel_object(rel_or_uri), local_path,
                oci_config=self.oci_config, oci_profile=self.oci_profile, check=check,
            )
        target_uri = rel_or_uri if rel_or_uri.startswith("gs://") else self.uri(rel_or_uri)
        return cli.run_command([self.cli_bin, "storage", "cp", target_uri, str(local_path)], check=check)

    def read_text(self, rel_path: str) -> str | None:
        if self.provider == "oci":
            with tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp) / "obj.txt"
                res = self.get_file(rel_path, dest, check=False)
                if res.returncode == 0 and dest.is_file():
                    return dest.read_text(encoding="utf-8")
            return None
        res = cli.run_command([self.cli_bin, "storage", "cat", self.uri(rel_path)], check=False)
        return res.stdout if res.returncode == 0 else None

    def rsync_up(self, local_dir: Path, rel_prefix: str, *, check: bool = True):
        if self.provider == "oci":
            return oci_provider.oci_object_sync(
                self.cli_bin, self.namespace or "", self.bucket_name, rel_prefix,
                src_dir=local_dir, exclude=("*.tmp",),
                oci_config=self.oci_config, oci_profile=self.oci_profile, check=check,
            )
        return cli.run_command(
            [self.cli_bin, "storage", "rsync", str(local_dir), self.uri(rel_prefix), "--recursive", "--exclude=.*[.]tmp$"],
            check=check,
        )

    def rsync_down(self, rel_prefix: str, local_dir: Path, *, check: bool = True):
        if self.provider == "oci":
            return oci_provider.oci_object_sync(
                self.cli_bin, self.namespace or "", self.bucket_name, rel_prefix,
                dest_dir=local_dir,
                oci_config=self.oci_config, oci_profile=self.oci_profile, check=check,
            )
        return cli.run_command(
            [self.cli_bin, "storage", "rsync", self.uri(rel_prefix), str(local_dir), "--recursive"],
            check=check,
        )

    def rm_object(self, rel_or_uri: str, *, check: bool = False):
        if self.provider == "oci":
            return oci_provider.oci_object_delete(
                self.cli_bin, self.namespace or "", self.bucket_name, self._rel_object(rel_or_uri),
                oci_config=self.oci_config, oci_profile=self.oci_profile, check=check,
            )
        target_uri = rel_or_uri if rel_or_uri.startswith("gs://") else self.uri(rel_or_uri)
        return cli.run_command([self.cli_bin, "storage", "rm", target_uri], check=check)

    def rm_prefix(self, rel_prefix: str, *, check: bool = True):
        if self.provider == "oci":
            return oci_provider.oci_object_bulk_delete(
                self.cli_bin, self.namespace or "", self.bucket_name, rel_prefix.rstrip("/") + "/",
                oci_config=self.oci_config, oci_profile=self.oci_profile, check=check,
            )
        return cli.run_command([self.cli_bin, "storage", "rm", "--recursive", self.uri(rel_prefix)], check=check)


def _open_store(
    *,
    provider: str = "gcp",
    project_id: str | None = None,
    region: str | None = None,
    bucket_name: str | None = None,
    compartment_id: str | None = None,
    tenancy_id: str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    ensure_bucket: bool = True,
) -> tuple[_CloudStore, dict[str, Any]]:
    """Resolve provider CLI binary, cloud context, and object storage adapter."""
    prov = oci_provider.normalize_provider(provider)
    if prov == "oci":
        oci_bin = oci_provider.find_oci_binary()
        ctx = oci_provider.resolve_oci_context(
            project_id=project_id,
            region=region,
            compartment_id=compartment_id,
            tenancy_id=tenancy_id,
            bucket_name=bucket_name,
            oci_config=oci_config,
            oci_profile=oci_profile,
        )
        ns = oci_provider.get_oci_namespace(oci_bin, oci_config=oci_config, oci_profile=oci_profile)
        bkt = ctx["bucket_name"]
        if ensure_bucket:
            oci_provider.ensure_oci_bucket(
                oci_bin, ns, ctx["compartment_id"], bkt, oci_config=oci_config, oci_profile=oci_profile
            )
        store = _CloudStore(
            "oci", oci_bin, f"oci://{ns}/{bkt}", bkt,
            namespace=ns, oci_config=oci_config, oci_profile=oci_profile,
        )
        return store, {**ctx, "project": ctx["compartment_id"], "namespace": ns}

    gcloud = cli.find_gcloud_binary()
    project = project_id or cli.get_default_project(gcloud)
    resolved_bucket = bucket_name or f"cropmodel-{project}"
    if ensure_bucket:
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]", resolved_bucket):
            raise ValueError("Invalid GCS bucket name")
        bucket = cli.ensure_gcs_bucket(gcloud, resolved_bucket, region or "europe-west1", project)
    else:
        bucket = f"gs://{resolved_bucket}"
    store = _CloudStore("gcp", gcloud, bucket, resolved_bucket)
    return store, {"project": project, "region": region or "europe-west1", "bucket_name": resolved_bucket}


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


def _stage_file(store: _CloudStore, local_path: Path, rel_path: str) -> str:
    return store.put_file(local_path, rel_path)


def _stage_resume_archive(
    store: _CloudStore,
    resume_dir: Path | str | None,
    scratch: Path,
    rel_path: str,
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
    digest = _stage_file(store, archive, rel_path)
    return store.uri(rel_path), digest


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
    region: str | None = None,
    zone: str | None = None,
    orchestrator_machine_type: str | None = None,
    orchestrator_zone: str | None = None,
    orchestrator_spot: bool = False,
    orchestrator_boot_disk_gb: int | None = None,
    orchestrator_timeout_seconds: int | None = None,
    bucket_name: str | None = None,
    output_dir: Path | str | None = None,
    wait_for_orchestrator: bool = False,
    poll_interval_seconds: int = 15,
    max_cpus: int | None = None,
    max_workers: int | None = None,
    provider: str = "gcp",
    compartment_id: str | None = None,
    tenancy_id: str | None = None,
    subnet_id: str | None = None,
    image_id: str | None = None,
    ssh_key_file: Path | str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
) -> dict[str, Any]:
    """Stage the orchestrator bundle and launch a GCP or OCI Orchestrator VM."""
    if not plan.get('jobs') or any(not j.get('store_results_in_cloud',False) for j in plan['jobs']):
        raise ValueError('Detached orchestration requires explicit store_results_in_cloud=True for every job')

    prov = oci_provider.normalize_provider(provider)
    if prov == "oci":
        resolved_orch_machine = orchestrator_machine_type or oci_provider.OCI_DEFAULT_ORCHESTRATOR_MACHINE
        resolved_boot_gb = (
            oci_provider.OCI_MIN_BOOT_DISK_GB
            if orchestrator_boot_disk_gb is None
            else int(orchestrator_boot_disk_gb)
        )
        if not oci_provider.OCI_MIN_BOOT_DISK_GB <= resolved_boot_gb <= oci_provider.OCI_MAX_BOOT_DISK_GB:
            raise ValueError(
                f"OCI orchestrator boot disk size must be between {oci_provider.OCI_MIN_BOOT_DISK_GB} "
                f"and {oci_provider.OCI_MAX_BOOT_DISK_GB} GB"
            )
        orch_spec = oci_provider.parse_oci_machine_spec(
            resolved_orch_machine, enforce_budget=True, is_orchestrator=True
        )
        orch_vcpus = int(orch_spec["vcpus"])
        resolved_region = region
        resolved_zone = orchestrator_zone or zone
    else:
        resolved_region = region or "europe-west1"
        resolved_zone = orchestrator_zone or zone or "europe-west1-b"
        resolved_orch_machine = orchestrator_machine_type or "e2-small"
        resolved_boot_gb = 30 if orchestrator_boot_disk_gb is None else int(orchestrator_boot_disk_gb)
        orch_vcpus = validate_orchestrator_machine(resolved_orch_machine, provider="gcp")
        if not resolved_zone.startswith(resolved_region + "-"):
            raise ValueError("Orchestrator zone must belong to the selected region")
        if not 20 <= resolved_boot_gb <= 500:
            raise ValueError("Orchestrator boot disk size must be between 20 and 500 GB")

    resolved_max_cpus, resolved_max_workers = admission.resolve_quota(
        max_cpus=max_cpus if max_cpus is not None else plan.get("max_cpus"),
        max_workers=max_workers if max_workers is not None else plan.get("max_workers"),
    )
    if max_cpus is not None:
        plan["max_cpus"] = resolved_max_cpus
    if max_workers is not None:
        plan["max_workers"] = resolved_max_workers

    store, ctx = _open_store(
        provider=prov,
        project_id=project_id,
        region=resolved_region,
        bucket_name=bucket_name,
        compartment_id=compartment_id,
        tenancy_id=tenancy_id,
        oci_config=oci_config,
        oci_profile=oci_profile,
        ensure_bucket=True,
    )
    project = ctx["project"]
    resolved_bucket = ctx["bucket_name"]
    bucket = store.bucket_uri
    if prov == "oci":
        resolved_region = ctx["region"]

    orch_id = plan["orchestrator_id"]
    instance_name = plan["instance_name"]
    orch_short = plan["orchestrator_short_id"]

    if orchestrator_timeout_seconds is None:
        total_job_timeout = sum(int(j.get("timeout_seconds", 7200)) + int(j.get("collection_timeout_seconds", 600)) for j in plan.get("jobs", []))
        orchestrator_timeout_seconds = min(604800, max(3600, total_job_timeout + 1800))
    if not 60 <= int(orchestrator_timeout_seconds) <= 604800:
        raise ValueError("Orchestrator timeout must be between 60 seconds and 7 days (604800s)")

    plan["provider"] = prov
    plan["project_id"] = project
    plan["region"] = resolved_region
    plan["orchestrator_zone"] = resolved_zone
    plan["bucket"] = bucket
    plan["bucket_name"] = resolved_bucket
    plan["timeout_seconds"] = int(orchestrator_timeout_seconds)
    if prov == "oci":
        resolved_subnet = oci_provider.resolve_subnet_id(
            store.cli_bin, project, subnet_id, oci_config=oci_config, oci_profile=oci_profile
        )
        resolved_orch_image = oci_provider.resolve_ubuntu_image_id(
            store.cli_bin, project, orch_spec["shape"], image_id, oci_config=oci_config, oci_profile=oci_profile
        )
        _, pub_key = oci_provider.resolve_oci_ssh_keys(ssh_key_file)
        ad_candidates = oci_provider.resolve_availability_domains(
            store.cli_bin, project, requested_ad=resolved_zone, oci_config=oci_config, oci_profile=oci_profile
        )
        plan["compartment_id"] = project
        plan["oci_namespace"] = store.namespace
        plan["subnet_id"] = resolved_subnet
        if image_id:
            plan["image_id"] = image_id
    else:
        ad_candidates = []

    scripts_dir = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as scratch_str:
        scratch = Path(scratch_str)
        bundle_file = scratch / "orchestrator_bundle.tar.gz"
        bundle_sha = _build_orchestrator_bundle(bundle_file, plan)
        bundle_name = "orchestrator_bundle.tar.gz"
        bundle_rel = f"orchestrator/{orch_id}/staging/{bundle_name}"
        _stage_file(store, bundle_file, bundle_rel)

        initial_status = {
            "provider": prov,
            "orchestrator_id": orch_id,
            "orchestrator_short_id": orch_short,
            "instance_name": instance_name,
            "project_id": project,
            "region": resolved_region,
            "zone": resolved_zone,
            "machine_type": resolved_orch_machine,
            "provisioning_model": "SPOT" if orchestrator_spot else "STANDARD",
            "bucket": bucket,
            "status_gcs": store.uri(f"orchestrator/{orch_id}/status.json"),
            "results_gcs": store.uri(f"orchestrator/{orch_id}/results"),
            "logs_gcs": store.uri(f"orchestrator/{orch_id}/logs/orchestrator.log"),
            "status": "BOOTING",
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
            "total_jobs": len(plan.get("jobs", [])),
            "completed_jobs": 0,
            "current_job": None,
            "jobs": {j["job_id"]: {"status": "QUEUED", "mode": j["mode"]} for j in plan.get("jobs", [])},
        }
        if prov == "oci":
            initial_status["compartment_id"] = project
            initial_status["oci_namespace"] = store.namespace
        status_path = scratch / "initial_status.json"
        atomic_json(status_path, initial_status)
        store.put_json_or_file(status_path, f"orchestrator/{orch_id}/status.json")

        last_error = "Orchestrator VM creation failed"
        launched_zone = None
        launched_instance_id = None
        if prov == "oci":
            use_public_ip = os.environ.get("CROPMODEL_INTERNAL_IP") != "1"
            meta = {
                "oci-namespace": store.namespace or "",
                "oci-bucket": resolved_bucket,
                "orchestrator-id": orch_id,
                "orchestrator-short-id": orch_short,
                "bundle-object": bundle_rel,
                "bundle-sha256": bundle_sha,
                "timeout-seconds": str(orchestrator_timeout_seconds),
            }
            for candidate_ad in ad_candidates:
                launch_args = [
                    "compute", "instance", "launch",
                    "--availability-domain", candidate_ad,
                    "--compartment-id", project,
                    "--display-name", instance_name,
                    "--shape", orch_spec["shape"],
                    "--subnet-id", resolved_subnet,
                    "--assign-public-ip", "true" if use_public_ip else "false",
                    "--image-id", resolved_orch_image,
                    "--boot-volume-size-in-gbs", str(resolved_boot_gb),
                    "--ssh-authorized-keys-file", str(pub_key),
                    "--user-data-file", str(scripts_dir / "oci_orchestrator_startup.sh"),
                    "--metadata", json.dumps(meta, separators=(",", ":")),
                    "--wait-for-state", "RUNNING",
                ]
                if orch_spec["flex"]:
                    launch_args += [
                        "--shape-config",
                        json.dumps({"ocpus": orch_spec["ocpus"], "memoryInGBs": orch_spec["memory_gb"]}),
                    ]
                if orchestrator_spot:
                    launch_args += [
                        "--preemptible-instance-config",
                        json.dumps({"preemptionAction": {"type": "TERMINATE"}}),
                    ]
                candidate_job = oci_provider.OciRemoteJob(
                    store.cli_bin, project, None, instance_name,
                    zone=candidate_ad, oci_config=oci_config, oci_profile=oci_profile,
                )
                try:
                    with admission.admit(
                        store.cli_bin, project, resolved_region, orch_vcpus,
                        max_cpus=resolved_max_cpus, max_workers=resolved_max_workers,
                        provider="oci", bucket_name=resolved_bucket, namespace=store.namespace,
                        oci_config=oci_config, oci_profile=oci_profile,
                    ):
                        res = oci_provider.run_oci(
                            store.cli_bin, launch_args, oci_config=oci_config, oci_profile=oci_profile, check=False
                        )
                except BaseException:
                    candidate_job.delete()
                    raise
                if res.returncode == 0:
                    created_doc = json.loads(res.stdout or "{}")
                    created_data = created_doc.get("data", created_doc) if isinstance(created_doc, dict) else {}
                    launched_instance_id = str(created_data.get("id") or "")
                    launched_zone = candidate_ad
                    break
                candidate_job.delete()
                last_error = res.stderr or res.stdout or "OCI orchestrator VM creation failed"
                if any(tok in last_error for tok in oci_provider._CAPACITY_ERROR_TOKENS):
                    continue
                raise RuntimeError(last_error)
        else:
            for candidate in [resolved_zone] + [f"{resolved_region}-{s}" for s in "bcd" if f"{resolved_region}-{s}" != resolved_zone]:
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
                    store.cli_bin, "compute", "instances", "create", instance_name,
                    f"--project={project}",
                    f"--zone={candidate}",
                    f"--machine-type={resolved_orch_machine}",
                    f"--provisioning-model={prov_model}",
                    "--instance-termination-action=DELETE",
                    f"--max-run-duration={int(orchestrator_timeout_seconds) + 600}s",
                    *controller.vm_identity_args(),
                    "--image-family=ubuntu-2404-lts-amd64",
                    "--image-project=ubuntu-os-cloud",
                    f"--boot-disk-size={resolved_boot_gb}GB",
                    "--boot-disk-type=pd-balanced",
                    f"--metadata-from-file={spec}",
                    "--quiet",
                ]
                candidate_job = controller.RemoteJob(store.cli_bin, project, candidate, instance_name)
                try:
                    with admission.admit(
                        store.cli_bin, project, resolved_region, orch_vcpus,
                        max_cpus=resolved_max_cpus, max_workers=resolved_max_workers,
                    ):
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
        if launched_instance_id:
            initial_status["instance_id"] = launched_instance_id
        if output_dir:
            out_root = Path(output_dir)
            out_root.mkdir(parents=True, exist_ok=True)
            atomic_json(out_root / "orchestrator_submission.json", initial_status)

        provider_flag = f" --provider {prov}" if prov != "gcp" else ""
        print(
            f"Launched {prov.upper()} Cloud Orchestrator VM '{instance_name}' ({resolved_orch_machine}, "
            f"{'SPOT' if orchestrator_spot else 'STANDARD'}) in {project}/{launched_zone}\n"
            f"  Orchestrator ID : {orch_id}\n"
            f"  Status URI      : {store.uri(f'orchestrator/{orch_id}/status.json')}\n"
            f"  Results URI     : {store.uri(f'orchestrator/{orch_id}/results')}\n"
            f"  Check status    : python workflows/cloud/cloud_runner.py orchestrator-status --orchestrator-id {orch_id} --project {project}{provider_flag}\n"
            f"  Collect results : python workflows/cloud/cloud_runner.py orchestrator-collect --orchestrator-id {orch_id} --project {project}{provider_flag} --output-dir {output_dir or './results'}"
        )

    if wait_for_orchestrator:
        deadline = time.monotonic() + int(orchestrator_timeout_seconds) + 600
        while time.monotonic() < deadline:
            st = orchestrator_status(
                orch_id, project_id=project, bucket_name=resolved_bucket, zone=launched_zone,
                provider=prov, compartment_id=project if prov == "oci" else None,
                tenancy_id=tenancy_id, oci_config=oci_config, oci_profile=oci_profile,
            )
            state_val = st.get("status")
            if state_val in {"DONE", "ERROR"}:
                if output_dir:
                    collect_orchestrator_results(
                        orch_id,
                        output_dir=output_dir,
                        project_id=project,
                        bucket_name=resolved_bucket,
                        provider=prov,
                        compartment_id=project if prov == "oci" else None,
                        tenancy_id=tenancy_id,
                        oci_config=oci_config,
                        oci_profile=oci_profile,
                    )
                if state_val != "DONE" or st.get("exit_code", 0) != 0:
                    raise RuntimeError(f"Cloud orchestrator '{orch_id}' failed: {st}")
                return st
            if st.get("orchestrator_vm_state") in {"TERMINATED", "TERMINATING", "STOPPED"}:
                raise RuntimeError(f"Cloud orchestrator VM '{instance_name}' terminated unexpectedly: {st}")
            time.sleep(poll_interval_seconds)
        raise TimeoutError(f"Waiting for cloud orchestrator '{orch_id}' timed out")

    return initial_status


def _provider_defaults(
    provider: str,
    *,
    region: str | None = None,
    zone: str | None = None,
    machine_type: str | None = None,
    boot_disk_gb: int | None = None,
    orchestrator_machine_type: str | None = None,
    orchestrator_boot_disk_gb: int | None = None,
    default_sharded: bool = False,
) -> dict[str, Any]:
    prov = oci_provider.normalize_provider(provider)
    if prov == "oci":
        return {
            "provider": prov,
            "region": region,
            "zone": zone,
            "machine_type": machine_type or (
                oci_provider.OCI_DEFAULT_SHARDED_MACHINE if default_sharded else oci_provider.OCI_DEFAULT_WORKER_MACHINE
            ),
            "boot_disk_gb": oci_provider.OCI_MIN_BOOT_DISK_GB if boot_disk_gb is None else int(boot_disk_gb),
            "orchestrator_machine_type": orchestrator_machine_type or oci_provider.OCI_DEFAULT_ORCHESTRATOR_MACHINE,
            "orchestrator_boot_disk_gb": (
                oci_provider.OCI_MIN_BOOT_DISK_GB
                if orchestrator_boot_disk_gb is None
                else int(orchestrator_boot_disk_gb)
            ),
        }
    return {
        "provider": prov,
        "region": region or "europe-west1",
        "zone": zone or "europe-west1-b",
        "machine_type": machine_type or ("c2d-highcpu-4" if default_sharded else "c2d-highcpu-16"),
        "boot_disk_gb": 30 if boot_disk_gb is None else int(boot_disk_gb),
        "orchestrator_machine_type": orchestrator_machine_type or "e2-small",
        "orchestrator_boot_disk_gb": 30 if orchestrator_boot_disk_gb is None else int(orchestrator_boot_disk_gb),
    }


def submit_orchestrated_job(
    payload_path: Path | str,
    run_cmd: str,
    *,
    run_id: str | None = None,
    project_id: str | None = None,
    region: str | None = None,
    zone: str | None = None,
    machine_type: str | None = None,
    output_dir: Path | str | None = None,
    timeout_seconds: int = 7200,
    spot_retries: int = 2,
    checkpoint_interval: int = 120,
    resume_dir: Path | str | None = None,
    collection_timeout_seconds: int = 600,
    weather_on_disk: bool = False,
    results_on_disk: bool = False,
    boot_disk_gb: int | None = None,
    bucket_name: str | None = None,
    store_results_in_cloud: bool = False,
    orchestrator_machine_type: str | None = None,
    orchestrator_zone: str | None = None,
    orchestrator_spot: bool = False,
    orchestrator_boot_disk_gb: int | None = None,
    wait_for_orchestrator: bool = False,
    wait_for_instances_pattern: str | None = None,
    max_cpus: int | None = None,
    max_workers: int | None = None,
    provider: str = "gcp",
    compartment_id: str | None = None,
    tenancy_id: str | None = None,
    subnet_id: str | None = None,
    image_id: str | None = None,
    ocpus: int | None = None,
    memory_gb: int | None = None,
    ssh_key_file: Path | str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    preemptible: bool = True,
) -> dict[str, Any]:
    """Stage a single-VM job payload and delegate its execution lifecycle to a Cloud Orchestrator VM."""
    if not store_results_in_cloud:
        raise ValueError('Detached orchestration requires explicit store_results_in_cloud=True')
    defs = _provider_defaults(
        provider,
        region=region,
        zone=zone,
        machine_type=machine_type,
        boot_disk_gb=boot_disk_gb,
        orchestrator_machine_type=orchestrator_machine_type,
        orchestrator_boot_disk_gb=orchestrator_boot_disk_gb,
    )
    prov = defs["provider"]
    resolved_max_cpus, resolved_max_workers = admission.resolve_quota(max_cpus=max_cpus, max_workers=max_workers)
    controller.validate_resources(
        defs["machine_type"], max_cpus=resolved_max_cpus, max_workers=resolved_max_workers,
        provider=prov, ocpus=ocpus, memory_gb=memory_gb,
    )
    validate_orchestrator_machine(defs["orchestrator_machine_type"], provider=prov)
    store, ctx = _open_store(
        provider=prov,
        project_id=project_id,
        region=defs["region"],
        bucket_name=bucket_name,
        compartment_id=compartment_id,
        tenancy_id=tenancy_id,
        oci_config=oci_config,
        oci_profile=oci_profile,
        ensure_bucket=True,
    )
    project = ctx["project"]
    resolved_bucket = ctx["bucket_name"]
    resolved_region = ctx["region"]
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

        payload_rel = f"orchestrator/{orch_id}/payloads/{job_id}/payload.tar.gz"
        payload_sha = _stage_file(store, payload, payload_rel)
        payload_uri = store.uri(payload_rel)
        resume_uri, resume_sha = _stage_resume_archive(
            store,
            resume_dir or output_dir,
            scratch,
            f"orchestrator/{orch_id}/payloads/{job_id}/resume.tar.gz",
        )

        job_entry: dict[str, Any] = {
            "job_id": job_id,
            "mode": "single",
            "payload_gcs": payload_uri,
            "payload_sha256": payload_sha,
            "resume_gcs": resume_uri,
            "resume_sha256": resume_sha,
            "run_cmd": run_cmd,
            "region": resolved_region,
            "zone": defs["zone"],
            "machine_type": defs["machine_type"],
            "timeout_seconds": int(timeout_seconds),
            "spot_retries": int(spot_retries),
            "checkpoint_interval": int(checkpoint_interval),
            "collection_timeout_seconds": int(collection_timeout_seconds),
            "weather_on_disk": bool(weather_on_disk),
            "results_on_disk": bool(results_on_disk),
            "boot_disk_gb": defs["boot_disk_gb"],
            "store_results_in_cloud": bool(store_results_in_cloud),
            **({"max_cpus": resolved_max_cpus} if max_cpus is not None else {}),
            **({"max_workers": resolved_max_workers} if max_workers is not None else {}),
        }
        if prov == "oci":
            job_entry.update(
                provider="oci",
                preemptible=bool(preemptible),
                **({"ocpus": int(ocpus)} if ocpus is not None else {}),
                **({"memory_gb": int(memory_gb)} if memory_gb is not None else {}),
                **({"subnet_id": subnet_id} if subnet_id else {}),
                **({"image_id": image_id} if image_id else {}),
            )

        plan = {
            "schema": 1,
            "provider": prov,
            "orchestrator_id": orch_id,
            "orchestrator_short_id": orch_short,
            "instance_name": instance_name,
            "flatten_single_job": True,
            "wait_for_instances_pattern": wait_for_instances_pattern,
            "jobs": [job_entry],
        }
        return launch_orchestrator_vm(
            plan=plan,
            project_id=project,
            region=resolved_region,
            zone=defs["zone"],
            orchestrator_machine_type=defs["orchestrator_machine_type"],
            orchestrator_zone=orchestrator_zone,
            orchestrator_spot=orchestrator_spot,
            orchestrator_boot_disk_gb=defs["orchestrator_boot_disk_gb"],
            orchestrator_timeout_seconds=int(timeout_seconds) + int(collection_timeout_seconds) + 1800,
            bucket_name=resolved_bucket,
            output_dir=output_dir,
            wait_for_orchestrator=wait_for_orchestrator,
            max_cpus=max_cpus,
            max_workers=max_workers,
            provider=prov,
            compartment_id=project if prov == "oci" else compartment_id,
            tenancy_id=tenancy_id,
            subnet_id=subnet_id,
            image_id=image_id,
            ssh_key_file=ssh_key_file,
            oci_config=oci_config,
            oci_profile=oci_profile,
        )


def _stage_sharded_job_entry(
    *,
    store: _CloudStore,
    orch_id: str,
    job_id: str,
    output_dir: Path,
    num_shards: int,
    max_concurrent_vms: int,
    machine_type: str,
    region: str,
    zone: str | None,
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
    max_cpus: int | None = None,
    max_workers: int | None = None,
    ocpus: int | None = None,
    memory_gb: int | None = None,
    subnet_id: str | None = None,
    image_id: str | None = None,
    preemptible: bool = True,
) -> dict[str, Any]:
    try:
        from .payload_builder import build_sharded_payloads
    except ImportError:
        from payload_builder import build_sharded_payloads

    resolved_max_cpus, resolved_max_workers = admission.resolve_quota(max_cpus=max_cpus, max_workers=max_workers)
    controller.validate_resources(
        machine_type, max_concurrent_vms, max_cpus=resolved_max_cpus, max_workers=resolved_max_workers,
        provider=store.provider, ocpus=ocpus, memory_gb=memory_gb,
    )
    staging_dir = output_dir / "shards_staging"
    shard_records = build_sharded_payloads(staging_dir, num_shards, **build_kwargs)
    plan_meta = json.loads((staging_dir / "shard_plan.json").read_text(encoding="utf-8"))

    staged_shards: list[dict[str, Any]] = []
    for rec in shard_records:
        sname = rec["shard_name"]
        p_path = Path(rec["payload_path"])
        p_rel = f"orchestrator/{orch_id}/payloads/{job_id}/{sname}.tar.gz"
        p_sha = _stage_file(store, p_path, p_rel)
        local_shard_dir = output_dir / "shards" / sname
        r_uri, r_sha = _stage_resume_archive(
            store,
            local_shard_dir,
            scratch,
            f"orchestrator/{orch_id}/payloads/{job_id}/{sname}_resume.tar.gz",
        )
        staged_shards.append(
            {
                "shard_index": rec["shard_index"],
                "shard_name": sname,
                "payload_gcs": store.uri(p_rel),
                "payload_sha256": p_sha,
                "payload_fingerprint": rec["payload_fingerprint"],
                "resume_gcs": r_uri,
                "resume_sha256": r_sha,
                "point_ids": rec["point_ids"],
                "output_name": rec["output_name"],
            }
        )

    batches = max(1, (len(staged_shards) + int(max_concurrent_vms) - 1) // int(max_concurrent_vms))
    entry: dict[str, Any] = {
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
        **({"max_cpus": resolved_max_cpus} if max_cpus is not None else {}),
        **({"max_workers": resolved_max_workers} if max_workers is not None else {}),
    }
    if store.provider == "oci":
        entry.update(
            provider="oci",
            preemptible=bool(preemptible),
            **({"ocpus": int(ocpus)} if ocpus is not None else {}),
            **({"memory_gb": int(memory_gb)} if memory_gb is not None else {}),
            **({"subnet_id": subnet_id} if subnet_id else {}),
            **({"image_id": image_id} if image_id else {}),
        )
    return entry


def submit_orchestrated_sharded_job(
    *,
    output_dir: Path | str,
    num_shards: int,
    max_concurrent_vms: int = 1,
    machine_type: str | None = None,
    project_id: str | None = None,
    region: str | None = None,
    zone: str | None = None,
    timeout_seconds: int = 7200,
    spot_retries: int = 2,
    checkpoint_interval: int = 120,
    collection_timeout_seconds: int = 600,
    weather_on_disk: bool = False,
    results_on_disk: bool = False,
    boot_disk_gb: int | None = None,
    store_results_in_cloud: bool = False,
    bucket_name: str | None = None,
    run_id: str | None = None,
    orchestrator_machine_type: str | None = None,
    orchestrator_zone: str | None = None,
    orchestrator_spot: bool = False,
    orchestrator_boot_disk_gb: int | None = None,
    wait_for_orchestrator: bool = False,
    wait_for_instances_pattern: str | None = None,
    max_cpus: int | None = None,
    max_workers: int | None = None,
    provider: str = "gcp",
    compartment_id: str | None = None,
    tenancy_id: str | None = None,
    subnet_id: str | None = None,
    image_id: str | None = None,
    ocpus: int | None = None,
    memory_gb: int | None = None,
    ssh_key_file: Path | str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    preemptible: bool = True,
    **build_kwargs: Any,
) -> dict[str, Any]:
    """Build sharded payloads locally, stage them, and coordinate all shards on a Cloud Orchestrator VM."""
    if not store_results_in_cloud:
        raise ValueError('Detached orchestration requires explicit store_results_in_cloud=True')
    defs = _provider_defaults(
        provider,
        region=region,
        zone=zone,
        machine_type=machine_type,
        boot_disk_gb=boot_disk_gb,
        orchestrator_machine_type=orchestrator_machine_type,
        orchestrator_boot_disk_gb=orchestrator_boot_disk_gb,
        default_sharded=True,
    )
    prov = defs["provider"]
    validate_orchestrator_machine(defs["orchestrator_machine_type"], provider=prov)
    store, ctx = _open_store(
        provider=prov,
        project_id=project_id,
        region=defs["region"],
        bucket_name=bucket_name,
        compartment_id=compartment_id,
        tenancy_id=tenancy_id,
        oci_config=oci_config,
        oci_profile=oci_profile,
        ensure_bucket=True,
    )
    project = ctx["project"]
    resolved_bucket = ctx["bucket_name"]
    resolved_region = ctx["region"]
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    orch_id, instance_name, orch_short = new_orchestrator_ids(run_id or out_dir.name)
    job_id = run_id or out_dir.name or "sharded_job"

    with tempfile.TemporaryDirectory() as scratch_str:
        scratch = Path(scratch_str)
        job_entry = _stage_sharded_job_entry(
            store=store,
            orch_id=orch_id,
            job_id=job_id,
            output_dir=out_dir,
            num_shards=num_shards,
            max_concurrent_vms=max_concurrent_vms,
            machine_type=defs["machine_type"],
            region=resolved_region,
            zone=defs["zone"],
            timeout_seconds=timeout_seconds,
            spot_retries=spot_retries,
            checkpoint_interval=checkpoint_interval,
            collection_timeout_seconds=collection_timeout_seconds,
            weather_on_disk=weather_on_disk,
            results_on_disk=results_on_disk,
            boot_disk_gb=defs["boot_disk_gb"],
            store_results_in_cloud=store_results_in_cloud,
            scratch=scratch,
            build_kwargs=build_kwargs,
            max_cpus=max_cpus,
            max_workers=max_workers,
            ocpus=ocpus,
            memory_gb=memory_gb,
            subnet_id=subnet_id,
            image_id=image_id,
            preemptible=preemptible,
        )
        plan = {
            "schema": 1,
            "provider": prov,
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
            region=resolved_region,
            zone=defs["zone"],
            orchestrator_machine_type=defs["orchestrator_machine_type"],
            orchestrator_zone=orchestrator_zone,
            orchestrator_spot=orchestrator_spot,
            orchestrator_boot_disk_gb=defs["orchestrator_boot_disk_gb"],
            orchestrator_timeout_seconds=orch_timeout,
            bucket_name=resolved_bucket,
            output_dir=out_dir,
            wait_for_orchestrator=wait_for_orchestrator,
            max_cpus=max_cpus,
            max_workers=max_workers,
            provider=prov,
            compartment_id=project if prov == "oci" else compartment_id,
            tenancy_id=tenancy_id,
            subnet_id=subnet_id,
            image_id=image_id,
            ssh_key_file=ssh_key_file,
            oci_config=oci_config,
            oci_profile=oci_profile,
        )
        if wait_for_orchestrator and (out_dir / "completion.json").is_file():
            return json.loads((out_dir / "completion.json").read_text(encoding="utf-8"))
        return st


def submit_orchestrated_queue(
    jobs: Sequence[dict[str, Any]],
    *,
    output_dir: Path | str | None = None,
    project_id: str | None = None,
    region: str | None = None,
    zone: str | None = None,
    bucket_name: str | None = None,
    run_id: str | None = None,
    orchestrator_machine_type: str | None = None,
    orchestrator_zone: str | None = None,
    orchestrator_spot: bool = False,
    orchestrator_boot_disk_gb: int | None = None,
    orchestrator_timeout_seconds: int | None = None,
    wait_for_orchestrator: bool = False,
    wait_for_instances_pattern: str | None = None,
    max_cpus: int | None = None,
    max_workers: int | None = None,
    provider: str = "gcp",
    compartment_id: str | None = None,
    tenancy_id: str | None = None,
    subnet_id: str | None = None,
    image_id: str | None = None,
    ocpus: int | None = None,
    memory_gb: int | None = None,
    ssh_key_file: Path | str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    preemptible: bool = True,
) -> dict[str, Any]:
    """Submit a multi-job queue (single and/or sharded jobs) to a single Cloud Orchestrator VM."""
    if any(not j.get('store_results_in_cloud',False) for j in jobs):
        raise ValueError('Detached queues require explicit store_results_in_cloud=True for every job')
    if not jobs:
        raise ValueError("At least one job specification is required for submit_orchestrated_queue")
    defs = _provider_defaults(
        provider,
        region=region,
        zone=zone,
        machine_type=None,
        boot_disk_gb=None,
        orchestrator_machine_type=orchestrator_machine_type,
        orchestrator_boot_disk_gb=orchestrator_boot_disk_gb,
    )
    prov = defs["provider"]
    validate_orchestrator_machine(defs["orchestrator_machine_type"], provider=prov)
    store, ctx = _open_store(
        provider=prov,
        project_id=project_id,
        region=defs["region"],
        bucket_name=bucket_name,
        compartment_id=compartment_id,
        tenancy_id=tenancy_id,
        oci_config=oci_config,
        oci_profile=oci_profile,
        ensure_bucket=True,
    )
    project = ctx["project"]
    resolved_bucket = ctx["bucket_name"]
    resolved_region = ctx["region"]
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
            j_region = str(spec.get("region", resolved_region))
            j_zone = spec.get("zone", defs["zone"])
            j_machine = str(spec.get("machine_type", oci_provider.OCI_DEFAULT_WORKER_MACHINE if prov == "oci" else "c2d-highcpu-8"))
            j_timeout = int(spec.get("timeout_seconds", 7200))
            j_retries = int(spec.get("spot_retries", 2))
            j_ckpt = int(spec.get("checkpoint_interval", 120))
            j_collect = int(spec.get("collection_timeout_seconds", 600))
            j_w_disk = bool(spec.get("weather_on_disk", False))
            j_r_disk = bool(spec.get("results_on_disk", False))
            j_boot_gb = int(spec.get("boot_disk_gb", defs["boot_disk_gb"]))
            j_store = bool(spec.get("store_results_in_cloud", False))
            j_max_cpus = spec.get("max_cpus", max_cpus)
            j_max_workers = spec.get("max_workers", max_workers)
            j_ocpus = spec.get("ocpus", ocpus)
            j_mem_gb = spec.get("memory_gb", memory_gb)
            j_subnet = spec.get("subnet_id", subnet_id)
            j_image = spec.get("image_id", image_id)
            j_preempt = bool(spec.get("preemptible", preemptible))

            if mode == "single":
                controller.validate_resources(
                    j_machine, max_cpus=j_max_cpus, max_workers=j_max_workers,
                    provider=prov, ocpus=j_ocpus, memory_gb=j_mem_gb,
                )
                payload = Path(spec["payload_path"])
                if payload.is_dir():
                    archive = scratch / f"{job_id}_payload.tar.gz"
                    cli.create_posix_tarball(archive, payload)
                    payload = archive
                if not payload.is_file():
                    raise FileNotFoundError(payload)
                p_rel = f"orchestrator/{orch_id}/payloads/{job_id}/payload.tar.gz"
                p_sha = _stage_file(store, payload, p_rel)
                r_uri, r_sha = _stage_resume_archive(
                    store,
                    spec.get("resume_dir"),
                    scratch,
                    f"orchestrator/{orch_id}/payloads/{job_id}/resume.tar.gz",
                )
                entry: dict[str, Any] = {
                    "job_id": job_id,
                    "mode": "single",
                    "payload_gcs": store.uri(p_rel),
                    "payload_sha256": p_sha,
                    "resume_gcs": r_uri,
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
                    **({"max_cpus": int(j_max_cpus)} if j_max_cpus is not None else {}),
                    **({"max_workers": int(j_max_workers)} if j_max_workers is not None else {}),
                }
                if prov == "oci":
                    entry.update(
                        provider="oci",
                        preemptible=j_preempt,
                        **({"ocpus": int(j_ocpus)} if j_ocpus is not None else {}),
                        **({"memory_gb": int(j_mem_gb)} if j_mem_gb is not None else {}),
                        **({"subnet_id": j_subnet} if j_subnet else {}),
                        **({"image_id": j_image} if j_image else {}),
                    )
                staged_jobs.append(entry)
                est_timeout += j_timeout + j_collect
            elif mode == "sharded":
                j_out = Path(spec.get("output_dir") or (Path(output_dir) / job_id if output_dir else scratch / job_id))
                j_out.mkdir(parents=True, exist_ok=True)
                build_kwargs = dict(spec.get("build_kwargs") or {})
                for k in (
                    "weather_dir", "soil_path", "template_path", "source_dir", "rust_source_dir", "spatial_meta",
                    "treatments", "run_mode", "sequence_start", "sequence_end",
                    "expected_rows_per_treatment", "genotype_dir", "save_raw_summaries",
                    "require_cropland", "weather_source", "soil_source", "resolution_km",
                    "output_name", "point_ids", "verify_binary_sha256", "verify_fingerprint",
                ):
                    if k in spec and k not in build_kwargs:
                        build_kwargs[k] = spec[k]
                entry = _stage_sharded_job_entry(
                    store=store,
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
                    max_cpus=j_max_cpus,
                    max_workers=j_max_workers,
                    ocpus=j_ocpus,
                    memory_gb=j_mem_gb,
                    subnet_id=j_subnet,
                    image_id=j_image,
                    preemptible=j_preempt,
                )
                staged_jobs.append(entry)
                est_timeout += int(entry["est_total_timeout_seconds"])
            else:
                raise ValueError(f"Unsupported job mode '{mode}' for job '{job_id}'")

        plan = {
            "schema": 1,
            "provider": prov,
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
            region=resolved_region,
            zone=defs["zone"],
            orchestrator_machine_type=defs["orchestrator_machine_type"],
            orchestrator_zone=orchestrator_zone,
            orchestrator_spot=orchestrator_spot,
            orchestrator_boot_disk_gb=defs["orchestrator_boot_disk_gb"],
            orchestrator_timeout_seconds=orchestrator_timeout_seconds or min(604800, est_timeout),
            bucket_name=resolved_bucket,
            output_dir=output_dir,
            wait_for_orchestrator=wait_for_orchestrator,
            max_cpus=max_cpus,
            max_workers=max_workers,
            provider=prov,
            compartment_id=project if prov == "oci" else compartment_id,
            tenancy_id=tenancy_id,
            subnet_id=subnet_id,
            image_id=image_id,
            ssh_key_file=ssh_key_file,
            oci_config=oci_config,
            oci_profile=oci_profile,
        )


def orchestrator_status(
    orchestrator_id: str,
    *,
    project_id: str | None = None,
    bucket_name: str | None = None,
    zone: str | None = None,
    provider: str = "gcp",
    compartment_id: str | None = None,
    tenancy_id: str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
) -> dict[str, Any]:
    """Query status.json and live VM states for a GCP or OCI orchestrated run."""
    prov = oci_provider.normalize_provider(provider)
    store, ctx = _open_store(
        provider=prov,
        project_id=project_id,
        bucket_name=bucket_name,
        compartment_id=compartment_id,
        tenancy_id=tenancy_id,
        oci_config=oci_config,
        oci_profile=oci_profile,
        ensure_bucket=False,
    )
    project = ctx["project"]
    status_rel = f"orchestrator/{orchestrator_id}/status.json"
    status_uri = store.uri(status_rel)

    raw_status = None
    for _ in range(3):
        raw_status = store.read_text(status_rel)
        if raw_status and raw_status.strip():
            break
        time.sleep(1)
    if not raw_status or not raw_status.strip():
        raise FileNotFoundError(f"Could not read orchestrator status at {status_uri}")
    doc = json.loads(raw_status)

    done_raw = store.read_text(f"orchestrator/{orchestrator_id}/DONE")
    if done_raw and done_raw.strip():
        try:
            done_doc = json.loads(done_raw)
            if done_doc.get("status") in {"DONE", "ERROR"}:
                doc["status"] = done_doc["status"]
                doc["exit_code"] = done_doc.get("exit_code", 0)
        except ValueError:
            pass

    instance_name = doc.get("instance_name")
    instance_id = doc.get("instance_id")
    orch_short = doc.get("orchestrator_short_id") or orchestrator_id.rsplit("_", 1)[-1]
    target_zone = zone or doc.get("zone")

    if prov == "oci":
        all_instances = oci_provider.list_oci_instances(
            store.cli_bin, project, oci_config=oci_config, oci_profile=oci_profile
        )
        coord_state = "ABSENT"
        workers = []
        prefix = f"cmw-{orch_short}-"
        for inst in all_instances:
            dname = str(inst.get("display-name") or "")
            ocid = str(inst.get("id") or "")
            lstate = str(inst.get("lifecycle-state") or "").upper()
            ad = str(inst.get("availability-domain") or "")
            if (instance_id and ocid == instance_id) or (instance_name and dname == instance_name):
                coord_state = lstate or "ABSENT"
            elif dname.startswith(prefix):
                workers.append({"name": dname, "id": ocid, "zone": ad, "status": lstate})
        if instance_name or instance_id:
            doc["orchestrator_vm_state"] = coord_state
        doc["active_worker_vms"] = workers
        return doc

    if instance_name:
        list_cmd = [
            store.cli_bin, "compute", "instances", "list",
            f"--project={project}",
            f"--filter=name={instance_name}",
            "--format=value(status)",
        ]
        if target_zone:
            list_cmd.append(f"--zones={target_zone}")
        vm_res = cli.run_command(list_cmd, check=False)
        doc["orchestrator_vm_state"] = vm_res.stdout.strip() if vm_res.returncode == 0 and vm_res.stdout.strip() else "ABSENT"

    worker_cmd = [
        store.cli_bin, "compute", "instances", "list",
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
    provider: str = "gcp",
    compartment_id: str | None = None,
    tenancy_id: str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
) -> dict[str, Any]:
    """Download results, checkpoints, status, and logs for an orchestrated run and verify checksums."""
    prov = oci_provider.normalize_provider(provider)
    store, ctx = _open_store(
        provider=prov,
        project_id=project_id,
        bucket_name=bucket_name,
        compartment_id=compartment_id,
        tenancy_id=tenancy_id,
        oci_config=oci_config,
        oci_profile=oci_profile,
        ensure_bucket=False,
    )
    project = ctx["project"]
    resolved_bucket = ctx["bucket_name"]
    base_rel = f"orchestrator/{orchestrator_id}"

    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    st = orchestrator_status(
        orchestrator_id,
        project_id=project,
        bucket_name=resolved_bucket,
        provider=prov,
        compartment_id=project if prov == "oci" else None,
        tenancy_id=tenancy_id,
        oci_config=oci_config,
        oci_profile=oci_profile,
    )
    atomic_json(out_path / "orchestrator_status.json", st)

    transfer = store.rsync_down(f"{base_rel}/results", out_path)
    if transfer.returncode:
        raise RuntimeError('Result download failed; cloud results retained')
    logs_dir = out_path / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    store.get_file(f"{base_rel}/logs/orchestrator.log", logs_dir / "orchestrator.log", check=False)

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
            directory = out_path if len(jobs)==1 and (out_path/'completion.json').exists() else out_path/jid
            validate_completion(directory)
        if not verified_completions: raise ValueError('No verified completion records; cloud results retained')
    if cleanup_cloud and st.get("status") == "DONE":
        store.rm_prefix(base_rel)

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
    provider: str = "gcp",
    compartment_id: str | None = None,
    tenancy_id: str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
) -> dict[str, Any]:
    """Terminate an Orchestrator VM and any active child Worker VMs it spawned."""
    prov = oci_provider.normalize_provider(provider)
    orch_short = orchestrator_id.rsplit("_", 1)[-1].rsplit("-", 1)[-1]
    instance_name = orchestrator_id if orchestrator_id.startswith("cropmodel-orch-") else f"cropmodel-orch-{orch_short}"

    if prov == "oci":
        oci_bin = oci_provider.find_oci_binary()
        ctx = oci_provider.resolve_oci_context(
            project_id=project_id,
            compartment_id=compartment_id,
            tenancy_id=tenancy_id,
            bucket_name=bucket_name,
            oci_config=oci_config,
            oci_profile=oci_profile,
        )
        comp = ctx["compartment_id"]
        # Delete the coordinator first so it cannot respawn workers during teardown.
        target = orchestrator_id if orchestrator_id.startswith("ocid1.instance.") else instance_name
        oci_provider.terminate_oci_target(oci_bin, comp, target, oci_config=oci_config, oci_profile=oci_profile)
        deleted_workers: list[str] = []
        prefix = f"cmw-{orch_short}-"
        for inst in oci_provider.list_oci_instances(oci_bin, comp, oci_config=oci_config, oci_profile=oci_profile):
            dname = str(inst.get("display-name") or "")
            lstate = str(inst.get("lifecycle-state") or "").upper()
            ocid = str(inst.get("id") or "")
            if dname.startswith(prefix) and lstate not in ("TERMINATED", "TERMINATING") and ocid:
                oci_provider.OciRemoteJob(
                    oci_bin, comp, ocid, dname, oci_config=oci_config, oci_profile=oci_profile
                ).delete()
                deleted_workers.append(dname)
        return {
            "orchestrator_instance": target,
            "deleted_workers": deleted_workers,
        }

    gcloud = cli.find_gcloud_binary()
    project = project_id or cli.get_default_project(gcloud)
    # Delete the coordinator first so it cannot respawn workers during teardown.
    controller.RemoteJob(gcloud, project, zone, instance_name).delete()

    deleted_workers = []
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
    prov = oci_provider.normalize_provider(plan.get("provider", "gcp"))
    orch_id = plan["orchestrator_id"]
    orch_short = plan["orchestrator_short_id"]
    instance_name = plan["instance_name"]
    project = plan["project_id"]
    bucket = plan["bucket"]
    bucket_name = plan.get("bucket_name") or bucket.rsplit("/", 1)[-1]
    flatten_single = bool(plan.get("flatten_single_job", False)) and len(plan.get("jobs", [])) == 1

    if prov == "oci":
        oci_bin = oci_provider.find_oci_binary()
        ns = plan.get("oci_namespace") or oci_provider.get_oci_namespace(oci_bin)
        store = _CloudStore("oci", oci_bin, bucket, bucket_name, namespace=ns)
    else:
        gcloud = cli.find_gcloud_binary()
        store = _CloudStore("gcp", gcloud, bucket, bucket_name)

    status_doc: dict[str, Any] = {
        "provider": prov,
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
            store.put_json_or_file(local_status, f"orchestrator/{orch_id}/status.json", check=False)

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
        sys.stderr.write(f"Waiting for existing instances matching '{wait_pattern}' to terminate...\n")
        sys.stderr.flush()
        with status_lock:
            status_doc["status"] = "WAITING_FOR_EXISTING_INSTANCES"
            status_doc["waiting_for"] = str(wait_pattern)
        _publish_status()
        while True:
            if prov == "oci":
                all_inst = oci_provider.list_oci_instances(store.cli_bin, project)
                running_names = [
                    str(inst.get("display-name") or "")
                    for inst in all_inst
                    if str(inst.get("lifecycle-state") or "").upper() == "RUNNING"
                    and re.search(wait_pattern, str(inst.get("display-name") or ""))
                ]
            else:
                res = cli.run_command(
                    [
                        store.cli_bin, "compute", "instances", "list",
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

    def _job_provider_kwargs(job: dict[str, Any]) -> dict[str, Any]:
        if prov != "oci":
            return {}
        kw: dict[str, Any] = {
            "provider": "oci",
            "compartment_id": plan.get("compartment_id", project),
            "preemptible": bool(job.get("preemptible", True)),
        }
        if job.get("ocpus") is not None:
            kw["ocpus"] = int(job["ocpus"])
        if job.get("memory_gb") is not None:
            kw["memory_gb"] = int(job["memory_gb"])
        if job.get("subnet_id") or plan.get("subnet_id"):
            kw["subnet_id"] = job.get("subnet_id") or plan.get("subnet_id")
        if job.get("image_id") or plan.get("image_id"):
            kw["image_id"] = job.get("image_id") or plan.get("image_id")
        return kw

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

            job_max_cpus = job.get("max_cpus") if job.get("max_cpus") is not None else plan.get("max_cpus")
            job_max_workers = job.get("max_workers") if job.get("max_workers") is not None else plan.get("max_workers")
            extra_quota: dict[str, Any] = _job_provider_kwargs(job)
            if job_max_cpus is not None:
                extra_quota["max_cpus"] = int(job_max_cpus)
            if job_max_workers is not None:
                extra_quota["max_workers"] = int(job_max_workers)

            if mode == "single":
                local_payload = staging_root / f"{jid}_payload.tar.gz"
                store.get_file(job["payload_gcs"], local_payload)
                if sha256_file(local_payload) != job["payload_sha256"]:
                    raise ValueError(f"Staged payload SHA-256 mismatch for job {jid}")

                if job.get("resume_gcs"):
                    local_resume = staging_root / f"{jid}_resume.tar.gz"
                    store.get_file(job["resume_gcs"], local_resume)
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
                    zone=job.get("zone"),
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
                    boot_disk_gb=int(job.get("boot_disk_gb", 50 if prov == "oci" else 30)),
                    bucket_name=bucket_name,
                    **extra_quota,
                )
                comp = validate_completion(job_out)
                final_csv = job_out / comp['output_name']
                local_payload.unlink(missing_ok=True)
                store.rm_object(job["payload_gcs"], check=False)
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
                        store.get_file(srec["resume_gcs"], s_resume)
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
                    store.get_file(srec["payload_gcs"], s_payload)
                    if sha256_file(s_payload) != srec["payload_sha256"]:
                        raise ValueError(f"Shard payload SHA-256 mismatch for {sname}")

                    code = controller.submit_job(
                        payload_path=s_payload,
                        run_cmd="/usr/bin/python3 dssat_worker.py",
                        run_id=sname,
                        instance_name=worker_prefix,
                        project_id=project,
                        region=job["region"],
                        zone=job.get("zone"),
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
                        boot_disk_gb=int(job.get("boot_disk_gb", 50 if prov == "oci" else 30)),
                        bucket_name=bucket_name,
                        **extra_quota,
                    )
                    s_payload.unlink(missing_ok=True)
                    if code != 0:
                        raise RuntimeError(f"Shard {sname} failed with exit code {code}")
                    shard_out = job_out / "shards" / sname
                    store.rsync_up(shard_out, f"orchestrator/{orch_id}/results/{jid}/shards/{sname}", check=False)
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
            published = store.rsync_up(job_out, f"orchestrator/{orch_id}/results/{jid}")
            if published.returncode:
                raise RuntimeError('Result publication failed')
            store.put_json_or_file(
                final_csv,
                f"orchestrator/{orch_id}/results/{jid}/{job.get('output_name', 'cloud_results.csv')}",
            )
            store.put_json_or_file(
                job_out / "completion.json",
                f"orchestrator/{orch_id}/results/{jid}/completion.json",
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
        sync = store.rsync_up(outputs_root, f"orchestrator/{orch_id}/results")
        if sync.returncode:
            raise RuntimeError('Final artifact publication failed')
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
