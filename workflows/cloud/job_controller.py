"""Bounded cloud lifecycle with direct, verified downloads by default."""
from __future__ import annotations

import json
import os
import getpass
import re
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from datetime import datetime, timedelta, timezone

try:
    from . import cloud_runner as cli
except ImportError:
    import cloud_runner as cli
try:
    from .cloud_io import export_results, import_results, sha256_file
except ImportError:
    from cloud_io import export_results, import_results, sha256_file
try:
    from .resource_admission import admit, preflight_vm, resolve_quota
except ImportError:
    from resource_admission import admit, preflight_vm, resolve_quota

REMOTE = "/var/lib/cropmodel"
_STAGING_LOCK = threading.Lock()


DEFAULT_VM_SCOPES = "storage-rw,compute-rw"


def vm_identity_args() -> list[str]:
    """gcloud flags for the identity of VMs this package creates.

    The controller only calls the Compute and Storage APIs, so VMs get those
    scopes instead of ``cloud-platform``. Set CROPMODEL_VM_SERVICE_ACCOUNT to a
    dedicated least-privilege service account (e.g. Storage Object Admin on
    the bucket, Compute Instance Admin, Service Account User) instead of the
    project's default compute account, which usually holds Editor. Override
    scopes with CROPMODEL_VM_SCOPES only when a workflow needs another API.
    """
    args = [f"--scopes={os.environ.get('CROPMODEL_VM_SCOPES', '').strip() or DEFAULT_VM_SCOPES}"]
    account = os.environ.get("CROPMODEL_VM_SERVICE_ACCOUNT", "").strip()
    if account:
        if not re.fullmatch(r"[a-z0-9-]+@[a-z0-9.-]+", account):
            raise ValueError("CROPMODEL_VM_SERVICE_ACCOUNT must be a service-account email")
        args.append(f"--service-account={account}")
    return args


def _new_ssh_key_expiration() -> str:
    return (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def machine_cpus(machine, max_cpus: int | None = None, enforce_budget: bool = True,
                 provider: str = "gcp", ocpus: int | None = None, memory_gb: int | None = None):
    if (provider or "gcp").strip().lower() == "oci":
        try:
            from .oci_provider import oci_machine_vcpus
        except ImportError:
            from oci_provider import oci_machine_vcpus
        return oci_machine_vcpus(
            machine, ocpus=ocpus, memory_gb=memory_gb, max_cpus=max_cpus, enforce_budget=enforce_budget
        )
    match = re.fullmatch(
        r"(?:c2d|c3d|n2|n2d|e2|c2)-(?:highcpu|standard|highmem)-(2|4|8|16|32|48|56|60|64|80|96|112|128)",
        machine,
    )
    if not match:
        raise ValueError("Supported machines: (c2d|c3d|n2|n2d|e2|c2)-(highcpu|standard|highmem)-*; select a verified memory/CPU profile")
    cpus = int(match.group(1))
    cpus_limit, _ = resolve_quota(max_cpus=max_cpus)
    if enforce_budget and cpus > cpus_limit:
        raise ValueError(f"Machine exceeds the {cpus_limit}-vCPU cloud budget")
    return cpus


def validate_resources(machine, concurrent=1, max_cpus: int | None = None, max_workers: int | None = None,
                       provider: str = "gcp", ocpus: int | None = None, memory_gb: int | None = None):
    cpus_limit, workers_limit = resolve_quota(max_cpus=max_cpus, max_workers=max_workers)
    cpus = machine_cpus(machine, max_cpus=cpus_limit, provider=provider, ocpus=ocpus, memory_gb=memory_gb)
    if not 1 <= concurrent <= workers_limit or cpus * concurrent > cpus_limit:
        raise ValueError(f"At most {workers_limit} VMs and {cpus_limit} vCPUs may be requested concurrently")
    return cpus


def new_ids(prefix="cropmodel"):
    token = uuid.uuid4().hex
    return f"{prefix}_{token}", f"cropmodel-{token}"


def completion_ok(marker):
    return marker.get("status") == "DONE" and marker.get("exit_code") == 0


class RemoteJob:
    def __init__(self, gcloud, project, zone, name):
        self.gcloud, self.project, self.zone, self.name = gcloud, project, zone, name
        self._ssh_key_expiration = _new_ssh_key_expiration()

    def command(self, command, check=True):
        return cli.run_command([self.gcloud, "compute", "ssh", self.name,
                                f"--project={self.project}", f"--zone={self.zone}",
                                "--quiet", f"--ssh-key-expiration={self._ssh_key_expiration}", "--command", command], check=check)

    def scp(self, source, destination, upload=False):
        args = [self.gcloud, "compute", "scp", f"--project={self.project}",
                f"--zone={self.zone}", "--quiet"]
        args += [str(source), f"{self.name}:{destination}"] if upload else [f"{self.name}:{source}", str(destination)]
        return cli.run_command(args)

    def status(self):
        result = self.command(f"sudo cat {REMOTE}/status.json", check=False)
        if result.returncode:
            return None
        try:
            return json.loads(result.stdout)
        except ValueError:
            return None

    def snapshot(self, destination):
        self.command("sudo /usr/bin/python3 $([ -f /dev/shm/dssat_work/cloud_io.py ] && echo /dev/shm/dssat_work/cloud_io.py || echo /var/lib/cropmodel/cloud_io.py) export "
                     "/dev/shm/dssat_work/results /tmp/cropmodel-results.tar.gz && "
                     "sudo chmod 644 /tmp/cropmodel-results.tar.gz")
        with tempfile.TemporaryDirectory() as scratch:
            archive = Path(scratch) / "results.tar.gz"
            self.scp("/tmp/cropmodel-results.tar.gz", archive)
            return import_results(archive, destination)

    def restore(self, source):
        if source.exists() and any(source.iterdir()):
            with tempfile.TemporaryDirectory() as scratch:
                archive = Path(scratch) / "resume.tar.gz"
                count = export_results(source, archive, prefixes=("checkpoints/", "raw_summaries/"))
                if count:
                    self.scp(archive, "/tmp/cropmodel-resume.tar.gz", upload=True)
                    self.command("sudo /usr/bin/python3 $([ -f /dev/shm/dssat_work/cloud_io.py ] && echo /dev/shm/dssat_work/cloud_io.py || echo /var/lib/cropmodel/cloud_io.py) import "
                                 "/tmp/cropmodel-resume.tar.gz /dev/shm/dssat_work/results && "
                                 "rm /tmp/cropmodel-resume.tar.gz")
        self.command(f"sudo touch {REMOTE}/START")

    def delete(self):
        # The API delete is idempotent only when absence is independently observed.
        for _ in range(3):
            result = cli.run_command([self.gcloud, "compute", "instances", "delete", self.name,
                                      f"--project={self.project}", f"--zone={self.zone}", "--quiet"], check=False)
            listing = cli.run_command([self.gcloud, "compute", "instances", "list",
                                       f"--project={self.project}", f"--zones={self.zone}",
                                       f"--filter=name={self.name}", "--format=value(name)"], check=False)
            if listing.returncode == 0 and not listing.stdout.strip():
                return
            time.sleep(2)
        raise RuntimeError(f"Could not verify deletion of {self.name} in {self.project}/{self.zone}: {result.stderr}")


def submit_job(payload_path, run_cmd, run_id=None, instance_name=None, project_id=None,
               region=None, zone=None, machine_type=None,
               output_dir=None, poll=True, timeout_seconds=7200, store_results_in_cloud=False,
               spot_retries=2, checkpoint_interval=120, resume_dir=None, collection_timeout_seconds=600,
               weather_on_disk=False, results_on_disk=False, boot_disk_gb=None, bucket_name=None,
               orchestrate_in_cloud=False, orchestrator_machine_type=None,
               orchestrator_zone=None, orchestrator_spot=False, orchestrator_boot_disk_gb=None,
               wait_for_orchestrator=False, wait_for_instances_pattern=None,
               max_cpus=None, max_workers=None,
               provider="gcp", compartment_id=None, tenancy_id=None, subnet_id=None,
               image_id=None, ocpus=None, memory_gb=None, ssh_key_file=None,
               oci_config=None, oci_profile=None, preemptible=True):
    try:
        from .oci_provider import normalize_provider, submit_oci_job
    except ImportError:
        from oci_provider import normalize_provider, submit_oci_job
    resolved_provider = normalize_provider(provider)
    if orchestrate_in_cloud:
        try:
            from .orchestrator import submit_orchestrated_job
        except ImportError:
            from orchestrator import submit_orchestrated_job
        extra_opts = {}
        if max_cpus is not None:
            extra_opts["max_cpus"] = max_cpus
        if max_workers is not None:
            extra_opts["max_workers"] = max_workers
        if resolved_provider != "gcp":
            extra_opts.update(
                provider=resolved_provider,
                compartment_id=compartment_id,
                tenancy_id=tenancy_id,
                subnet_id=subnet_id,
                image_id=image_id,
                ocpus=ocpus,
                memory_gb=memory_gb,
                ssh_key_file=ssh_key_file,
                oci_config=oci_config,
                oci_profile=oci_profile,
                preemptible=preemptible,
            )
        submit_orchestrated_job(
            payload_path=payload_path,
            run_cmd=run_cmd,
            run_id=run_id,
            project_id=project_id,
            region=region if resolved_provider == "oci" else (region or "europe-west1"),
            zone=zone if resolved_provider == "oci" else (zone or "europe-west1-b"),
            machine_type=machine_type if resolved_provider == "oci" else (machine_type or "c2d-highcpu-16"),
            output_dir=output_dir,
            timeout_seconds=timeout_seconds,
            spot_retries=spot_retries,
            checkpoint_interval=checkpoint_interval,
            resume_dir=resume_dir,
            collection_timeout_seconds=collection_timeout_seconds,
            weather_on_disk=weather_on_disk,
            results_on_disk=results_on_disk,
            boot_disk_gb=boot_disk_gb if resolved_provider == "oci" else (30 if boot_disk_gb is None else boot_disk_gb),
            bucket_name=bucket_name,
            store_results_in_cloud=store_results_in_cloud,
            orchestrator_machine_type=orchestrator_machine_type if resolved_provider == "oci" else (orchestrator_machine_type or "e2-small"),
            orchestrator_zone=orchestrator_zone,
            orchestrator_spot=orchestrator_spot,
            orchestrator_boot_disk_gb=orchestrator_boot_disk_gb if resolved_provider == "oci" else (30 if orchestrator_boot_disk_gb is None else orchestrator_boot_disk_gb),
            wait_for_orchestrator=wait_for_orchestrator,
            wait_for_instances_pattern=wait_for_instances_pattern,
            **extra_opts,
        )
        return 0
    if resolved_provider == "oci":
        return submit_oci_job(
            payload_path=payload_path,
            run_cmd=run_cmd,
            run_id=run_id,
            instance_name=instance_name,
            project_id=project_id,
            compartment_id=compartment_id,
            tenancy_id=tenancy_id,
            region=region,
            zone=zone,
            machine_type=machine_type,
            ocpus=ocpus,
            memory_gb=memory_gb,
            subnet_id=subnet_id,
            image_id=image_id,
            ssh_key_file=ssh_key_file,
            oci_config=oci_config,
            oci_profile=oci_profile,
            output_dir=output_dir,
            resume_dir=resume_dir,
            poll=poll,
            timeout_seconds=timeout_seconds,
            store_results_in_cloud=store_results_in_cloud,
            spot_retries=spot_retries,
            checkpoint_interval=checkpoint_interval,
            collection_timeout_seconds=collection_timeout_seconds,
            weather_on_disk=weather_on_disk,
            results_on_disk=results_on_disk,
            boot_disk_gb=boot_disk_gb,
            bucket_name=bucket_name,
            preemptible=preemptible,
            max_cpus=max_cpus,
            max_workers=max_workers,
        )
    region = region or "europe-west1"
    zone = zone or "europe-west1-b"
    machine_type = machine_type or "c2d-highcpu-16"
    boot_disk_gb = 30 if boot_disk_gb is None else boot_disk_gb
    if os.environ.get("CROPMODEL_NATIVE_SSH") == "1":
        try:
            from .native_ssh import install_native_transport
        except ImportError:
            from native_ssh import install_native_transport
        install_native_transport()
    cpus_limit, workers_limit = resolve_quota(max_cpus=max_cpus, max_workers=max_workers)
    validate_resources(machine_type, max_cpus=cpus_limit, max_workers=workers_limit)
    if timeout_seconds < 60 or timeout_seconds > 86400:
        raise ValueError("Timeout must be between 60 seconds and 24 hours")
    if not 60 <= collection_timeout_seconds <= 7200:
        raise ValueError('Collection timeout must be between 60 seconds and 2 hours')
    if not 30 <= int(boot_disk_gb) <= 500:
        raise ValueError("Boot disk size must be between 30 and 500 GB")
    if not poll and not store_results_in_cloud:
        raise ValueError("--no-wait requires --store-results-in-cloud to preserve results")
    if not 0 <= spot_retries <= 5:
        raise ValueError("Spot retries must be between 0 and 5")
    if not zone.startswith(region + "-"):
        raise ValueError("Zone must belong to the selected region")
    gcloud = cli.find_gcloud_binary()
    project = project_id or cli.get_default_project(gcloud)
    job_id, _ = new_ids()
    if run_id:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", run_id):
            raise ValueError("Invalid run ID")
        job_id = run_id + "_" + uuid.uuid4().hex[:12]
    root = Path(output_dir or Path.home() / "Downloads" / "cropmodel_cloud_results")
    root.mkdir(parents=True, exist_ok=True)
    downloads = Path(resume_dir) if resume_dir else root / (job_id + "_artifacts")
    downloads.mkdir(parents=True, exist_ok=True)
    resolved_bucket = bucket_name or f"cropmodel-{project}"
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]", resolved_bucket):
        raise ValueError("Invalid GCS bucket name")
    bucket = cli.ensure_gcs_bucket(gcloud, resolved_bucket, region, project)
    scripts = Path(__file__).parent
    last_error = "Cloud job did not complete"
    with tempfile.TemporaryDirectory() as scratch:
        scratch = Path(scratch)
        payload = Path(payload_path)
        if payload.is_dir():
            archive = scratch / "payload.tar.gz"
            cli.create_posix_tarball(archive, payload)
            payload = archive
        if not payload.is_file():
            raise FileNotFoundError(payload)
        # Payloads contain inputs/code only. Results never go to GCS by default.
        staged = f"{job_id}_payload.tar.gz"
        detached = False
        try:
            for attempt in range(spot_retries + 1):
                with _STAGING_LOCK:
                    upload_timeout = min(10800, max(900, int(payload.stat().st_size / (1024 * 1024)) + 900))
                    upload_kwargs = {"timeout": upload_timeout} if upload_timeout > 900 else {}
                    cli.run_command([gcloud, "storage", "cp", str(payload), f"{bucket}/staging/{staged}"], **upload_kwargs)
                # Unique per attempt; capacity failover stays inside selected region.
                _, name = new_ids()
                if instance_name:
                    if not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", instance_name):
                        raise ValueError("Instance prefix must be a lowercase GCE name, <=41 characters")
                    name = instance_name + "-" + uuid.uuid4().hex[:16]
                preflight_vm(gcloud, zone, machine_type, payload, boot_disk_gb, weather_on_disk, results_on_disk)
                job = None
                for candidate in [zone] + [f"{region}-{s}" for s in "bcd" if f"{region}-{s}" != zone]:
                    metadata = {
                        "gcs-bucket": bucket, "input-tarball": staged, "run-id": job_id,
                        "run-cmd": run_cmd, "payload-sha256": sha256_file(payload),
                        "store-results-in-cloud": "true" if store_results_in_cloud else "false",
                        "wait-for-controller": "true" if poll else "false",
                        "timeout-seconds": str(timeout_seconds),
                        "collection-timeout-seconds": str(collection_timeout_seconds),
                        "weather-on-disk": 'true' if weather_on_disk else 'false',
                        "results-on-disk": 'true' if results_on_disk else 'false',
                    }
                    if os.environ.get("CROPMODEL_NATIVE_SSH") == "1":
                        public_key = Path.home() / ".ssh/google_compute_engine.pub"
                        if not public_key.is_file():
                            raise ValueError("Native transport requires the existing GCE public key")
                        user = os.environ.get("CROPMODEL_SSH_USER", getpass.getuser())
                        metadata["ssh-keys"] = user + ":" + public_key.read_text(encoding="utf-8").strip()
                    # File-backed values preserve commas and other command characters
                    # without shell-specific dictionary escaping on Windows.
                    metadata_files = {"cloud-io": scripts / "cloud_io.py",
                                      "startup-script": scripts / "worker_startup.sh",
                                      "shutdown-script": scripts / "worker_shutdown.sh"}
                    for key, value in metadata.items():
                        path = scratch / key
                        path.write_text(value, encoding="utf-8")
                        metadata_files[key] = path
                    spec = ",".join(f"{key}={path}" for key, path in metadata_files.items())
                    candidate_job = RemoteJob(gcloud, project, candidate, name)
                    try:
                        with admit(
                            gcloud, project, region, machine_cpus(machine_type, max_cpus=cpus_limit),
                            max_cpus=cpus_limit, max_workers=workers_limit,
                        ):
                            create = cli.run_command([
                                gcloud, "compute", "instances", "create", name, f"--project={project}",
                            f"--zone={candidate}", f"--machine-type={machine_type}",
                            "--provisioning-model=SPOT", "--instance-termination-action=DELETE",
                            # Server-side lifetime remains effective if the controller or guest dies.
                            f"--max-run-duration={timeout_seconds + collection_timeout_seconds + 300}s", *vm_identity_args(),
                            "--image-family=ubuntu-2404-lts-amd64", "--image-project=ubuntu-os-cloud",
                            f"--boot-disk-size={int(boot_disk_gb)}GB", "--boot-disk-type=pd-balanced",
                            f"--metadata-from-file={spec}", "--quiet"], check=False)
                    except BaseException:
                        candidate_job.delete()
                        raise
                    if create.returncode == 0:
                        job = candidate_job
                        break
                    # A timed-out API call might have created a VM: clean it before failover.
                    candidate_job.delete()
                    last_error = create.stderr or create.stdout or "VM creation failed"
                    if any(code in last_error for code in ("IN_USE_ADDRESSES", "QUOTA_EXCEEDED")):
                        print(f"Transient IP quota limit reached; waiting 30s before retry... ({last_error.strip()})")
                        time.sleep(30)
                        continue
                    if not any(code in last_error for code in ("ZONE_RESOURCE_POOL_EXHAUSTED", "RESOURCE_POOL_EXHAUSTED")):
                        raise RuntimeError(last_error)
                if job is None:
                    raise RuntimeError(last_error)
                if not poll:
                    detached = True
                    print(f"Submitted {name} in {project}/{job.zone}; cloud outputs: {bucket}/runs/{job_id}")
                    return 0
                deadline = time.monotonic() + timeout_seconds
                next_snapshot = time.monotonic() + checkpoint_interval
                started = False
                marker = None
                preserve_for_collection = False
                try:
                    while time.monotonic() < deadline:
                        marker = job.status()
                        if marker and marker.get("status") == "READY" and not started:
                            job.restore(downloads)
                            started = True
                        elif marker and marker.get("status") in {"DONE", "ERROR"}:
                            preserve_for_collection = True
                            job.snapshot(downloads)
                            preserve_for_collection = False
                            job.command(f"sudo touch {REMOTE}/COLLECTED", check=False)
                            if not completion_ok(marker):
                                raise RuntimeError(f"Worker failed: {marker}")
                            # Publish top-level artifacts only after verified retrieval.
                            for source in ([] if root.resolve() == downloads.resolve() else downloads.iterdir()):
                                if source.is_file():
                                    import shutil
                                    temp = root / (source.name + ".tmp")
                                    shutil.copy2(source, temp)
                                    temp.replace(root / source.name)
                            print(f"Verified local results: {downloads}")
                            return 0
                        if started and time.monotonic() >= next_snapshot:
                            try:
                                job.snapshot(downloads)
                            except (subprocess.CalledProcessError, OSError, ValueError) as exc:
                                print(f"Checkpoint transfer will retry: {exc}")
                            next_snapshot = time.monotonic() + checkpoint_interval
                        # Distinguish an actual preemption from a temporary SSH failure.
                        state = cli.run_command([gcloud, "compute", "instances", "list", f"--project={project}",
                                                 f"--zones={job.zone}", f"--filter=name={name}",
                                                 "--format=value(status)"], check=False)
                        if state.returncode == 0 and state.stdout.strip() in {"", "TERMINATED", "STOPPED"}:
                            break
                        time.sleep(15)
                    else:
                        raise TimeoutError(f"Cloud job exceeded {timeout_seconds}s")
                    last_error = "Spot VM interrupted; retrying from verified local checkpoints"
                    print(last_error)
                finally:
                    if preserve_for_collection:
                        # Do not destroy the only copy after an unverified transfer.
                        # Guest collection timeout/server lifetime remain bounded;
                        # this is a recovery window, not durable cloud retention.
                        print(f"Final collection failed; leaving {job.name} in {job.zone} "
                              f"available for recovery within its remaining collection/lifetime window. "
                              f"Local destination: {downloads}")
                    else:
                        job.delete()
            raise RuntimeError(last_error)
        finally:
            if not detached:
                cli.run_command([gcloud, "storage", "rm", f"{bucket}/staging/{staged}"], check=False)
