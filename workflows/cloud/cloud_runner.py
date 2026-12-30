#!/usr/bin/env python3
"""Cross-Platform Google Cloud Compute Orchestrator for CropModel.

Supports Windows, macOS, and Linux without external shell dependencies.
Orchestrates ephemeral Spot VMs with RAM-disk compute, live GCS synchronization,
and automatic self-deletion to stay strictly within low cloud budgets.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional


def find_gcloud_binary() -> str:
    """Locate the gcloud executable on Windows, macOS, or Linux."""
    gcloud_names = ["gcloud.cmd", "gcloud.exe", "gcloud.bat", "gcloud"] if platform.system() == "Windows" else ["gcloud"]
    for name in gcloud_names:
        found = shutil.which(name)
        if found:
            return found

    # Fallback to standard Homebrew/Cask locations on Mac
    mac_paths = [
        "/opt/homebrew/bin/gcloud",
        "/usr/local/bin/gcloud",
        os.path.expanduser("~/google-cloud-sdk/bin/gcloud"),
    ]
    for p in mac_paths:
        if os.path.exists(p) and os.access(p, os.X_OK):
            return p

    # Fallback to standard Google Cloud SDK install locations on Windows
    if platform.system() == 'Windows':
        win_paths = [
            os.path.expanduser(r'~\AppData\Local\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd'),
            os.path.expanduser(r'~\AppData\Local\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.exe'),
            r'C:\Program Files\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd',
            r'C:\Program Files (x86)\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd',
        ]
        for p_win in win_paths:
            if os.path.exists(p_win):
                return p_win

    raise FileNotFoundError(
        "The Google Cloud CLI ('gcloud') was not found in PATH.\n"
        "Please install gcloud:\n"
        "  - Windows: https://cloud.google.com/sdk/docs/install#windows\n"
        "  - macOS: brew install --cask gcloud-cli\n"
        "  - Linux: sudo apt-get install google-cloud-cli\n"
        "Then run: gcloud auth login && gcloud config set project YOUR_PROJECT_ID"
    )


def run_command(cmd: List[str], check: bool = True, capture: bool = True, timeout: int = 900) -> subprocess.CompletedProcess[str]:
    """Execute a command across platforms safely."""
    try:
        if os.environ.get("CROPMODEL_DNS_FALLBACK") == "1" and Path(cmd[0]).name.lower() in {"gcloud", "gcloud.cmd", "gcloud.exe"}:
            sdk = Path(cmd[0]).resolve().parent.parent
            script = sdk / "lib" / "gcloud.py"
            python = sdk / "platform" / "bundledpython" / "python.exe"
            if script.is_file():
                interpreter = str(python) if python.is_file() else sys.executable
                cmd = [interpreter, "-S", str(Path(__file__).with_name("dns_bootstrap.py")), str(script), *cmd[1:]]
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.PIPE if capture else None,
            text=True,
            check=check,
            timeout=timeout,
        )
        return proc
    except subprocess.CalledProcessError as err:
        if capture and err.stderr:
            print(f"Error running {' '.join(cmd)}:\n{err.stderr}", file=sys.stderr)
        raise


def get_default_project(gcloud_bin: str) -> str:
    """Retrieve the currently configured GCP project."""
    proc = run_command([gcloud_bin, "config", "get-value", "project"], check=False)
    proj = proc.stdout.strip() if proc.stdout else ""
    if not proj or proj == "(unset)":
        raise ValueError(
            "No active Google Cloud project configured.\n"
            "Run: gcloud config set project YOUR_PROJECT_ID"
        )
    return proj


def ensure_gcs_bucket(gcloud_bin: str, bucket_name: str, region: str, project: str | None = None) -> str:
    """Check if the GCS bucket exists; create it if not."""
    gcs_uri = f"gs://{bucket_name}"
    check = run_command([gcloud_bin, "storage", "buckets", "describe", gcs_uri], check=False)
    if check.returncode != 0:
        ls_check = run_command([gcloud_bin, "storage", "ls", gcs_uri], check=False)
        if ls_check.returncode == 0:
            return gcs_uri
        print(f">>> Creating regional GCS bucket {gcs_uri} in {region}...")
        args = [gcloud_bin, "storage", "buckets", "create", gcs_uri, f"--location={region}"]
        if project:
            args.append(f"--project={project}")
        created = run_command(args, check=False)
        if created.returncode:
            # Independent scenario threads may create the same study bucket.
            run_command([gcloud_bin, "storage", "buckets", "describe", gcs_uri])
    return gcs_uri


def create_posix_tarball(archive_path: Path, source_dir: Path, exclude_patterns: Optional[List[str]] = None) -> None:
    """Create a standardized POSIX-compliant tar.gz archive on any OS."""
    exclude_patterns = exclude_patterns or [".git", "*.tar.gz", "results", "*.log", "__pycache__"]
    archive_path.parent.mkdir(parents=True, exist_ok=True)

    with tarfile.open(archive_path, "w:gz", format=tarfile.PAX_FORMAT) as tar:
        for root, dirs, files in os.walk(source_dir):
            rel_root = Path(root).relative_to(source_dir)

            # Skip excluded directory names
            dirs[:] = [d for d in dirs if not any(d == pat.strip("*") for pat in exclude_patterns)]

            for file in files:
                rel_file = rel_root / file
                rel_str = str(rel_file).replace("\\", "/")  # Ensure POSIX slashes on Windows
                if any(file.endswith(pat.lstrip("*")) for pat in exclude_patterns if "*" in pat):
                    continue

                full_path = Path(root) / file
                tar.add(full_path, arcname=rel_str)


def run_smoke_test(project_id=None, region=None, zone=None,
                   machine_type=None, output_dir=None, source_dir=None,
                   store_results_in_cloud=False, provider="gcp",
                   compartment_id=None, tenancy_id=None, subnet_id=None,
                   image_id=None, ocpus=None, memory_gb=None,
                   ssh_key_file=None, oci_config=None, oci_profile=None,
                   boot_disk_gb=None, preemptible=True, rust_source_dir=None) -> int:
    """Use the same lifecycle and failure checks as production jobs."""
    import tempfile
    root = Path(__file__).resolve().parents[2]
    fixture = root / "workflows/gridded/tests/fixtures/dssat_model_smoke"
    if not fixture.is_dir():
        raise FileNotFoundError(f"Missing smoke test fixture directory: {fixture}")
    source = Path(source_dir) if source_dir else None
    if source is None or not (source / "CMakeLists.txt").is_file():
        raise ValueError("Smoke test requires --source-dir with an explicit DSSAT source checkout")
    with tempfile.TemporaryDirectory() as scratch:
        payload = Path(scratch) / "payload"
        payload.mkdir()
        for name in ("00000001.MZX", "00000001.WTH", "DSSBatch.V48", "SOIL.SOL"):
            shutil.copy2(fixture / name, payload / name)
        shutil.copytree(source, payload / "dssat_source", ignore=shutil.ignore_patterns(".git", "build*"))
        if rust_source_dir:
            try:
                from .payload_builder import rust_source_files
            except ImportError:
                from payload_builder import rust_source_files
            for name, file in rust_source_files(rust_source_dir).items():
                (payload / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(file, payload / name)
        return submit_job(
            payload, "smoke-test",
            project_id=project_id,
            region=region,
            zone=zone,
            machine_type=machine_type,
            output_dir=output_dir,
            store_results_in_cloud=store_results_in_cloud,
            boot_disk_gb=boot_disk_gb,
            provider=provider,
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


def _add_provider_args(subparser: argparse.ArgumentParser, *, include_vm_opts: bool = True, include_worker_opts: bool = True) -> None:
    subparser.add_argument("--provider", choices=["gcp", "oci"], default="gcp", help="Cloud backend provider (default: gcp)")
    subparser.add_argument("--compartment-id", default=None, help="OCI compartment OCID (defaults to --project, OCI_COMPARTMENT_ID, or tenancy in ~/.oci/config)")
    subparser.add_argument("--tenancy-id", default=None, help="OCI tenancy OCID (defaults to OCI_TENANCY_OCID or ~/.oci/config)")
    subparser.add_argument("--oci-config", type=Path, default=None, help="Path to OCI CLI config file (default: ~/.oci/config)")
    subparser.add_argument("--oci-profile", default=None, help="OCI CLI config profile name (default: DEFAULT)")
    if include_vm_opts:
        subparser.add_argument("--subnet-id", default=None, help="OCI public VCN subnet OCID (optional auto-discovery if unique)")
        subparser.add_argument("--image-id", default=None, help="OCI Ubuntu platform/custom image OCID (default: newest Ubuntu 24.04 for shape)")
        subparser.add_argument("--ssh-key-file", type=Path, default=None, help="Private SSH key path for OCI VM access (public key at <path>.pub)")
    if include_worker_opts:
        subparser.add_argument("--ocpus", type=int, default=None, help="OCPU count for OCI Flex shapes (x86: 1 OCPU = 2 vCPUs; A1 ARM: 1 OCPU = 1 vCPU)")
        subparser.add_argument("--memory-gb", type=int, default=None, help="RAM in GB for OCI Flex shapes")
        subparser.add_argument("--on-demand", action="store_true", help="Launch standard non-preemptible OCI compute instead of preemptible VM")


def _provider_kwargs(args: argparse.Namespace, *, include_vm_opts: bool = True, include_worker_opts: bool = True) -> Dict[str, Any]:
    kw: Dict[str, Any] = {
        "provider": args.provider,
        "compartment_id": args.compartment_id,
        "tenancy_id": args.tenancy_id,
        "oci_config": args.oci_config,
        "oci_profile": args.oci_profile,
    }
    if include_vm_opts:
        kw.update(subnet_id=args.subnet_id, image_id=args.image_id, ssh_key_file=args.ssh_key_file)
    if include_worker_opts:
        kw.update(ocpus=args.ocpus, memory_gb=args.memory_gb, preemptible=not args.on_demand)
    return kw


def submit_job(*args, **kwargs) -> int:
    """Submit with verified local downloads; cloud result storage is opt-in."""
    try:
        from .job_controller import submit_job as submit
    except ImportError:
        from job_controller import submit_job as submit
    return submit(*args, **kwargs)


def main() -> None:
    parser = argparse.ArgumentParser(description="CropModel Cloud Compute Orchestrator")
    subparsers = parser.add_subparsers(dest="subcommand", help="Available subcommands")

    # Smoke Test Subcommand
    smoke_parser = subparsers.add_parser("smoke-test", help="Run a quick low-cost (< €0.01) cloud verification job")
    smoke_parser.add_argument("--source-dir", required=True, type=Path, help="Explicit DSSAT source checkout")
    smoke_parser.add_argument("--rust-source-dir", type=Path, default=None, help="Source checkout of the Rust version of DSSAT; the worker builds and runs it instead of the Fortran version")
    smoke_parser.add_argument("--store-results-in-cloud", action="store_true")
    smoke_parser.add_argument("--project", default=None, help="GCP Project ID or OCI compartment override")
    smoke_parser.add_argument("--region", default=None, help="Cloud region (GCP default: europe-west1; OCI default: ~/.oci/config)")
    smoke_parser.add_argument("--zone", default=None, help="Cloud zone / OCI availability domain")
    smoke_parser.add_argument("--machine-type", default=None, help="Machine profile / OCI shape (GCP: c2d-highcpu-16; OCI: VM.Standard.E5.Flex:8ocpu-32gb)")
    smoke_parser.add_argument("--boot-disk-gb", type=int, default=None, help="Boot disk size in GB (GCP default: 30; OCI min/default: 50)")
    smoke_parser.add_argument("--output-dir", type=Path, default=None, help="Directory to save downloaded results")
    _add_provider_args(smoke_parser)

    # Submit Job Subcommand
    submit_parser = subparsers.add_parser("submit-job", help="Submit a custom simulation workload or sweep to a GCP/OCI VM")
    submit_parser.add_argument("--payload", required=True, type=Path, help="Directory or tarball containing simulation files to stage in /dev/shm")
    submit_parser.add_argument("--run-cmd", required=True, help="Execution command to run on the worker in RAM disk")
    submit_parser.add_argument("--run-id", default=None, help="Custom run/job identifier")
    submit_parser.add_argument("--instance-name", default=None, help="Custom cloud VM instance name")
    submit_parser.add_argument("--project", default=None, help="GCP Project ID or OCI compartment override")
    submit_parser.add_argument("--region", default=None, help="Cloud region (GCP default: europe-west1; OCI default: ~/.oci/config)")
    submit_parser.add_argument("--zone", default=None, help="Cloud zone / OCI availability domain")
    submit_parser.add_argument("--machine-type", default=None, help="Machine profile / OCI shape (GCP: c2d-highcpu-16; OCI: VM.Standard.E5.Flex:8ocpu-32gb)")
    submit_parser.add_argument("--output-dir", type=Path, default=None, help="Directory to save downloaded results")
    submit_parser.add_argument("--resume-dir", type=Path, default=None, help="Directory containing previously downloaded checkpoints to resume from")
    submit_parser.add_argument("--no-wait", action="store_true", help="Submit and detach without polling for completion")
    submit_parser.add_argument("--timeout", type=int, default=7200, help="Timeout in seconds when waiting for completion")
    submit_parser.add_argument("--checkpoint-interval", type=int, default=120, help="Seconds between live checkpoint snapshots (default: 120)")
    submit_parser.add_argument("--collection-timeout-seconds", type=int, default=600, help="Seconds allowed for checkpoint restore and final collection (60-7200)")
    submit_parser.add_argument("--weather-on-disk", action="store_true", help="Bind-mount weather inputs on boot disk instead of RAM")
    submit_parser.add_argument("--results-on-disk", action="store_true", help="Bind-mount results/checkpoints on boot disk instead of RAM")
    submit_parser.add_argument("--boot-disk-gb", type=int, default=None, help="Boot disk size in GB (GCP: 30-500 default 30; OCI: 50-500 default 50)")
    submit_parser.add_argument("--bucket-name", default=None, help="Optional custom cloud staging bucket name")
    submit_parser.add_argument("--store-results-in-cloud", action="store_true", help="Opt in to cloud object result/checkpoint/log storage")
    submit_parser.add_argument("--spot-retries", type=int, default=2)
    submit_parser.add_argument("--orchestrate-in-cloud", action="store_true", help="Delegate job polling, Spot retries, and collection to a lightweight Cloud Orchestrator VM")
    submit_parser.add_argument("--orchestrator-machine-type", default=None, help="Machine type/shape for Cloud Orchestrator VM (GCP: e2-small; OCI: VM.Standard.E5.Flex:1ocpu-8gb)")
    submit_parser.add_argument("--orchestrator-zone", default=None, help="Zone / OCI AD for Cloud Orchestrator VM (default: same as --zone)")
    submit_parser.add_argument("--orchestrator-spot", action="store_true", help="Use Spot/preemptible provisioning for Orchestrator VM (default: STANDARD)")
    submit_parser.add_argument("--orchestrator-boot-disk-gb", type=int, default=None, help="Boot disk size in GB for Orchestrator VM (GCP default: 30; OCI default: 50)")
    submit_parser.add_argument("--wait-for-orchestrator", action="store_true", help="Wait for Cloud Orchestrator VM to finish and collect results automatically")
    _add_provider_args(submit_parser)

    # Build Payload Subcommand
    build_parser = subparsers.add_parser("build-payload", help="Build a fingerprinted cloud/Colab payload archive for any DSSAT study")
    build_parser.add_argument("--weather-dir", required=True, type=Path, help="Directory containing .WTH files")
    build_parser.add_argument("--soil-path", required=True, type=Path, help="Path to combined .SOL file or directory of .SOL files")
    build_parser.add_argument("--template", required=True, type=Path, help="Path to FileX template (.SQX, .MZX, .WHX, etc.)")
    build_parser.add_argument("--source-dir", required=True, type=Path, help="Explicit DSSAT source checkout with CMakeLists.txt")
    build_parser.add_argument("--rust-source-dir", type=Path, default=None, help="Source checkout of the Rust version of DSSAT; the worker builds and runs it instead of the Fortran version")
    build_parser.add_argument("--spatial-meta", required=True, type=Path, help="Path to spatial metadata (.json, .csv, or shapefile)")
    build_parser.add_argument("--output", required=True, type=Path, help="Output .tar.gz payload path")
    build_parser.add_argument("--treatments", default="1", help="Comma-separated treatment IDs (default: 1)")
    build_parser.add_argument("--run-mode", choices=["sequence", "experiment"], default=None, help="DSSAT execution mode (default: inferred from template extension)")
    build_parser.add_argument("--sequence-start", type=int, default=1, help="First sequence phase (sequence mode)")
    build_parser.add_argument("--sequence-end", type=int, default=None, help="Last sequence phase (sequence mode)")
    build_parser.add_argument("--expected-rows", type=int, default=1, help="Expected summary rows per treatment per point")
    build_parser.add_argument("--require-cropland", action="store_true", help="Require cropland_ha/crop_frac fields in spatial metadata")
    build_parser.add_argument("--genotype-dir", type=Path, default=None, help="Directory containing cultivar/ecotype/species files (.CUL, .ECO, .SPE)")
    build_parser.add_argument("--save-raw-summaries", action="store_true", help="Archive original ASCII Summary.OUT files via isolated replay")
    build_parser.add_argument("--weather-source", default="UNKNOWN")
    build_parser.add_argument("--soil-source", default="UNKNOWN")
    build_parser.add_argument("--resolution-km", type=float, default=0)
    build_parser.add_argument("--output-name", default="cloud_results.csv")

    # Submit Sharded Subcommand
    shard_parser = subparsers.add_parser("submit-sharded", help="Partition a large DSSAT study into shards and run across bounded Spot VMs")
    shard_parser.add_argument("--weather-dir", required=True, type=Path)
    shard_parser.add_argument("--soil-path", required=True, type=Path)
    shard_parser.add_argument("--template", required=True, type=Path)
    shard_parser.add_argument("--source-dir", required=True, type=Path)
    shard_parser.add_argument("--rust-source-dir", type=Path, default=None, help="Source checkout of the Rust version of DSSAT; the worker builds and runs it instead of the Fortran version")
    shard_parser.add_argument("--spatial-meta", required=True, type=Path)
    shard_parser.add_argument("--output-dir", required=True, type=Path)
    shard_parser.add_argument("--shards", type=int, required=True, help="Number of point shards to create")
    shard_parser.add_argument("--max-concurrent-vms", type=int, default=1, help="Max concurrent VMs (1-7, <=28 total vCPUs)")
    shard_parser.add_argument("--treatments", default="1")
    shard_parser.add_argument("--run-mode", choices=["sequence", "experiment"], default=None)
    shard_parser.add_argument("--sequence-start", type=int, default=1)
    shard_parser.add_argument("--sequence-end", type=int, default=None)
    shard_parser.add_argument("--expected-rows", type=int, default=1)
    shard_parser.add_argument("--require-cropland", action="store_true")
    shard_parser.add_argument("--genotype-dir", type=Path, default=None, help="Directory containing cultivar/ecotype/species files (.CUL, .ECO, .SPE)")
    shard_parser.add_argument("--save-raw-summaries", action="store_true")
    shard_parser.add_argument("--weather-source", default="UNKNOWN")
    shard_parser.add_argument("--soil-source", default="UNKNOWN")
    shard_parser.add_argument("--resolution-km", type=float, default=0)
    shard_parser.add_argument("--output-name", default="cloud_results.csv")
    shard_parser.add_argument("--project", default=None)
    shard_parser.add_argument("--region", default=None)
    shard_parser.add_argument("--zone", default=None)
    shard_parser.add_argument("--machine-type", default=None)
    shard_parser.add_argument("--timeout", type=int, default=7200)
    shard_parser.add_argument("--checkpoint-interval", type=int, default=120)
    shard_parser.add_argument("--collection-timeout-seconds", type=int, default=600)
    shard_parser.add_argument("--weather-on-disk", action="store_true")
    shard_parser.add_argument("--results-on-disk", action="store_true")
    shard_parser.add_argument("--boot-disk-gb", type=int, default=None)
    shard_parser.add_argument("--bucket-name", default=None)
    shard_parser.add_argument("--store-results-in-cloud", action="store_true")
    shard_parser.add_argument("--spot-retries", type=int, default=2)
    shard_parser.add_argument("--orchestrate-in-cloud", action="store_true", help="Coordinate all shards and merge outputs on a Cloud Orchestrator VM")
    shard_parser.add_argument("--orchestrator-machine-type", default=None, help="Machine type/shape for Cloud Orchestrator VM")
    shard_parser.add_argument("--orchestrator-zone", default=None, help="Zone / OCI AD for Cloud Orchestrator VM")
    shard_parser.add_argument("--orchestrator-spot", action="store_true", help="Use Spot/preemptible provisioning for Orchestrator VM (default: STANDARD)")
    shard_parser.add_argument("--orchestrator-boot-disk-gb", type=int, default=None, help="Boot disk size in GB for Orchestrator VM")
    shard_parser.add_argument("--wait-for-orchestrator", action="store_true", help="Wait for Cloud Orchestrator VM to finish and collect results automatically")
    _add_provider_args(shard_parser)

    # Submit Orchestrator Queue Subcommand
    orch_parser = subparsers.add_parser("submit-orchestrator", help="Submit a multi-job queue specification to a single Cloud Orchestrator VM")
    orch_parser.add_argument("--queue-spec", required=True, type=Path, help="JSON file containing a list of single/sharded job specifications")
    orch_parser.add_argument("--output-dir", type=Path, default=None, help="Local directory to record submission metadata or collected outputs")
    orch_parser.add_argument("--run-id", default=None, help="Custom prefix for orchestrator ID")
    orch_parser.add_argument("--project", default=None, help="GCP Project ID or OCI compartment override")
    orch_parser.add_argument("--region", default=None, help="Cloud Region (GCP: europe-west1; OCI: ~/.oci/config)")
    orch_parser.add_argument("--zone", default=None, help="Default Cloud Zone / OCI availability domain")
    orch_parser.add_argument("--bucket-name", default=None, help="Optional custom cloud bucket name")
    orch_parser.add_argument("--orchestrator-machine-type", default=None, help="Orchestrator VM machine type/shape")
    orch_parser.add_argument("--orchestrator-zone", default=None, help="Orchestrator VM zone / OCI AD")
    orch_parser.add_argument("--orchestrator-spot", action="store_true", help="Use Spot/preemptible provisioning for Orchestrator VM")
    orch_parser.add_argument("--orchestrator-boot-disk-gb", type=int, default=None, help="Orchestrator VM boot disk size in GB")
    orch_parser.add_argument("--timeout", type=int, default=None, help="Total orchestrator timeout in seconds")
    orch_parser.add_argument("--wait-for-orchestrator", action="store_true", help="Wait for queue completion and collect results")
    orch_parser.add_argument("--wait-for-instances-pattern", default=None, help="Pattern of running instance names to wait for before starting child workers")
    _add_provider_args(orch_parser, include_vm_opts=True, include_worker_opts=True)

    # Orchestrator Status Subcommand
    orch_status_parser = subparsers.add_parser("orchestrator-status", help="Query status and active child workers of a Cloud Orchestrator run")
    orch_status_parser.add_argument("--orchestrator-id", required=True, help="Orchestrator ID returned at submission")
    orch_status_parser.add_argument("--project", default=None, help="GCP Project ID or OCI compartment override")
    orch_status_parser.add_argument("--bucket-name", default=None, help="Optional custom cloud bucket name")
    orch_status_parser.add_argument("--zone", default=None, help="Optional orchestrator VM zone / OCI AD")
    _add_provider_args(orch_status_parser, include_vm_opts=False, include_worker_opts=False)

    # Orchestrator Collect Subcommand
    orch_collect_parser = subparsers.add_parser("orchestrator-collect", help="Download and verify outputs from a Cloud Orchestrator run")
    orch_collect_parser.add_argument("--orchestrator-id", required=True, help="Orchestrator ID returned at submission")
    orch_collect_parser.add_argument("--output-dir", required=True, type=Path, help="Local directory to download results into")
    orch_collect_parser.add_argument("--project", default=None, help="GCP Project ID or OCI compartment override")
    orch_collect_parser.add_argument("--bucket-name", default=None, help="Optional custom cloud bucket name")
    orch_collect_parser.add_argument("--cleanup-cloud", action="store_true", help="Delete cloud orchestrator artifacts after verified collection")
    _add_provider_args(orch_collect_parser, include_vm_opts=False, include_worker_opts=False)

    # Orchestrator Teardown Subcommand
    orch_teardown_parser = subparsers.add_parser("orchestrator-teardown", help="Terminate a Cloud Orchestrator VM and any active child Worker VMs")
    orch_teardown_parser.add_argument("--orchestrator-id", required=True, help="Orchestrator ID, instance name, or OCID")
    orch_teardown_parser.add_argument("--project", default=None, help="GCP Project ID or OCI compartment override")
    orch_teardown_parser.add_argument("--zone", default="europe-west1-b", help="Orchestrator VM zone (GCP)")
    orch_teardown_parser.add_argument("--bucket-name", default=None, help="Optional custom cloud bucket name")
    _add_provider_args(orch_teardown_parser, include_vm_opts=False, include_worker_opts=False)

    # Status Subcommand
    status_parser = subparsers.add_parser("status", help="List active cloud compute instances")
    status_parser.add_argument("--project", default=None, help="GCP Project ID or OCI compartment override")
    _add_provider_args(status_parser, include_vm_opts=False, include_worker_opts=False)

    # Teardown Subcommand
    teardown_parser = subparsers.add_parser("teardown", help="Force-terminate a lingering cloud instance")
    teardown_parser.add_argument("--project", default=None, help="GCP project or OCI compartment owning the instance")
    teardown_parser.add_argument("instance_name", help="Name (or OCI instance OCID) of the compute instance to delete")
    teardown_parser.add_argument("--zone", default="europe-west1-b", help="Zone of the GCP compute instance")
    _add_provider_args(teardown_parser, include_vm_opts=False, include_worker_opts=False)

    workflow_parser = subparsers.add_parser('workflow',help='Validate or execute a dependent scientific workflow')
    workflow_parser.add_argument('--spec',required=True,type=Path)
    workflow_parser.add_argument('--output-dir',required=True,type=Path)
    workflow_parser.add_argument('--execute',action='store_true')
    args = parser.parse_args()
    if args.subcommand == 'workflow':
        import json
        try:
            from .study_workflow import validate_workflow, run_workflow
        except ImportError:
            from study_workflow import validate_workflow, run_workflow
        spec=json.loads(args.spec.read_text(encoding="utf-8"));validate_workflow(spec)
        print(json.dumps(run_workflow(spec,args.output_dir) if args.execute else {'status':'validated_plan','stages':[s['id'] for s in spec['stages']]},indent=2))
        return

    if args.subcommand == "smoke-test":
        sys.exit(run_smoke_test(
            source_dir=args.source_dir,
            rust_source_dir=args.rust_source_dir,
            store_results_in_cloud=args.store_results_in_cloud,
            project_id=args.project,
            region=args.region,
            zone=args.zone,
            machine_type=args.machine_type,
            boot_disk_gb=args.boot_disk_gb,
            output_dir=args.output_dir,
            **_provider_kwargs(args),
        ))
    elif args.subcommand == "submit-job":
        sys.exit(submit_job(
            payload_path=args.payload,
            run_cmd=args.run_cmd,
            run_id=args.run_id,
            instance_name=args.instance_name,
            project_id=args.project,
            region=args.region,
            zone=args.zone,
            machine_type=args.machine_type,
            output_dir=args.output_dir,
            resume_dir=args.resume_dir,
            poll=not args.no_wait,
            timeout_seconds=args.timeout,
            checkpoint_interval=args.checkpoint_interval,
            collection_timeout_seconds=args.collection_timeout_seconds,
            weather_on_disk=args.weather_on_disk,
            results_on_disk=args.results_on_disk,
            boot_disk_gb=args.boot_disk_gb,
            bucket_name=args.bucket_name,
            store_results_in_cloud=args.store_results_in_cloud,
            spot_retries=args.spot_retries,
            orchestrate_in_cloud=args.orchestrate_in_cloud,
            orchestrator_machine_type=args.orchestrator_machine_type,
            orchestrator_zone=args.orchestrator_zone,
            orchestrator_spot=args.orchestrator_spot,
            orchestrator_boot_disk_gb=args.orchestrator_boot_disk_gb,
            wait_for_orchestrator=args.wait_for_orchestrator,
            **_provider_kwargs(args),
        ))
    elif args.subcommand == "build-payload":
        try:
            from .payload_builder import build_payload, write_payload
        except ImportError:
            from payload_builder import build_payload, write_payload
        try:
            from .cloud_io import sha256_file
        except ImportError:
            from cloud_io import sha256_file
        mapping, manifest, meta = build_payload(
            weather_dir=args.weather_dir,
            soil_path=args.soil_path,
            template_path=args.template,
            source_dir=args.source_dir,
            rust_source_dir=args.rust_source_dir,
            spatial_meta=args.spatial_meta,
            treatments=args.treatments,
            run_mode=args.run_mode,
            sequence_start=args.sequence_start,
            sequence_end=args.sequence_end,
            expected_rows_per_treatment=args.expected_rows,
            genotype_dir=args.genotype_dir,
            save_raw_summaries=args.save_raw_summaries,
            require_cropland=args.require_cropland,
            weather_source=args.weather_source,
            soil_source=args.soil_source,
            resolution_km=args.resolution_km,
            output_name=args.output_name,
        )
        out = write_payload(args.output, mapping, manifest, meta)
        print(f"Payload written: {out} (sha256={sha256_file(out)}, fingerprint={meta['payload_fingerprint']})")
        sys.exit(0)
    elif args.subcommand == "submit-sharded":
        try:
            from .payload_builder import submit_sharded_job
        except ImportError:
            from payload_builder import submit_sharded_job
        report = submit_sharded_job(
            output_dir=args.output_dir,
            num_shards=args.shards,
            max_concurrent_vms=args.max_concurrent_vms,
            machine_type=args.machine_type,
            project_id=args.project,
            region=args.region,
            zone=args.zone,
            timeout_seconds=args.timeout,
            spot_retries=args.spot_retries,
            checkpoint_interval=args.checkpoint_interval,
            collection_timeout_seconds=args.collection_timeout_seconds,
            weather_on_disk=args.weather_on_disk,
            results_on_disk=args.results_on_disk,
            boot_disk_gb=args.boot_disk_gb,
            store_results_in_cloud=args.store_results_in_cloud,
            bucket_name=args.bucket_name,
            weather_dir=args.weather_dir,
            soil_path=args.soil_path,
            template_path=args.template,
            source_dir=args.source_dir,
            rust_source_dir=args.rust_source_dir,
            spatial_meta=args.spatial_meta,
            treatments=args.treatments,
            run_mode=args.run_mode,
            sequence_start=args.sequence_start,
            sequence_end=args.sequence_end,
            expected_rows_per_treatment=args.expected_rows,
            genotype_dir=args.genotype_dir,
            save_raw_summaries=args.save_raw_summaries,
            require_cropland=args.require_cropland,
            weather_source=args.weather_source,
            soil_source=args.soil_source,
            resolution_km=args.resolution_km,
            output_name=args.output_name,
            orchestrate_in_cloud=args.orchestrate_in_cloud,
            orchestrator_machine_type=args.orchestrator_machine_type,
            orchestrator_zone=args.orchestrator_zone,
            orchestrator_spot=args.orchestrator_spot,
            orchestrator_boot_disk_gb=args.orchestrator_boot_disk_gb,
            wait_for_orchestrator=args.wait_for_orchestrator,
            **_provider_kwargs(args),
        )
        sys.exit(0 if report.get("status") in ("SUCCESS", "BOOTING", "DONE") else 2)
    elif args.subcommand == "submit-orchestrator":
        import json
        try:
            from .orchestrator import submit_orchestrated_queue
        except ImportError:
            from orchestrator import submit_orchestrated_queue
        raw_spec = json.loads(args.queue_spec.read_text(encoding="utf-8"))
        jobs_list = raw_spec["jobs"] if isinstance(raw_spec, dict) and "jobs" in raw_spec else raw_spec
        st = submit_orchestrated_queue(
            jobs_list,
            output_dir=args.output_dir,
            project_id=args.project,
            region=args.region,
            zone=args.zone,
            bucket_name=args.bucket_name,
            run_id=args.run_id,
            orchestrator_machine_type=args.orchestrator_machine_type,
            orchestrator_zone=args.orchestrator_zone,
            orchestrator_spot=args.orchestrator_spot,
            orchestrator_boot_disk_gb=args.orchestrator_boot_disk_gb,
            orchestrator_timeout_seconds=args.timeout,
            wait_for_orchestrator=args.wait_for_orchestrator,
            wait_for_instances_pattern=args.wait_for_instances_pattern,
            **_provider_kwargs(args),
        )
        sys.exit(0 if st.get("status") in ("BOOTING", "DONE") else 2)
    elif args.subcommand == "orchestrator-status":
        import json
        try:
            from .orchestrator import orchestrator_status
        except ImportError:
            from orchestrator import orchestrator_status
        st = orchestrator_status(
            args.orchestrator_id,
            project_id=args.project,
            bucket_name=args.bucket_name,
            zone=args.zone,
            **_provider_kwargs(args, include_vm_opts=False, include_worker_opts=False),
        )
        print(json.dumps(st, indent=2))
        sys.exit(0)
    elif args.subcommand == "orchestrator-collect":
        import json
        try:
            from .orchestrator import collect_orchestrator_results
        except ImportError:
            from orchestrator import collect_orchestrator_results
        res = collect_orchestrator_results(
            args.orchestrator_id,
            output_dir=args.output_dir,
            project_id=args.project,
            bucket_name=args.bucket_name,
            cleanup_cloud=args.cleanup_cloud,
            **_provider_kwargs(args, include_vm_opts=False, include_worker_opts=False),
        )
        print(json.dumps(res, indent=2))
        sys.exit(0)
    elif args.subcommand == "orchestrator-teardown":
        import json
        try:
            from .orchestrator import teardown_orchestrator
        except ImportError:
            from orchestrator import teardown_orchestrator
        res = teardown_orchestrator(
            args.orchestrator_id,
            project_id=args.project,
            zone=args.zone,
            bucket_name=args.bucket_name,
            **_provider_kwargs(args, include_vm_opts=False, include_worker_opts=False),
        )
        print(json.dumps(res, indent=2))
        sys.exit(0)
    elif args.subcommand == "status":
        if args.provider == "oci":
            import json
            try:
                from . import oci_provider
            except ImportError:
                import oci_provider
            oci_bin = oci_provider.find_oci_binary()
            ctx = oci_provider.resolve_oci_context(
                project_id=args.project,
                compartment_id=args.compartment_id,
                tenancy_id=args.tenancy_id,
                oci_config=args.oci_config,
                oci_profile=args.oci_profile,
            )
            rows = oci_provider.list_oci_instances(
                oci_bin, ctx["compartment_id"], oci_config=args.oci_config, oci_profile=args.oci_profile
            )
            summary = [
                {
                    "display_name": r.get("display-name"),
                    "id": r.get("id"),
                    "shape": r.get("shape"),
                    "availability_domain": r.get("availability-domain"),
                    "lifecycle_state": r.get("lifecycle-state"),
                }
                for r in rows
                if str(r.get("lifecycle-state") or "").upper() != "TERMINATED"
            ]
            print(json.dumps(summary, indent=2))
            sys.exit(0)
        gcloud = find_gcloud_binary()
        project = args.project or get_default_project(gcloud)
        res = run_command([gcloud, "compute", "instances", "list", f"--project={project}"], capture=False)
        sys.exit(res.returncode)
    elif args.subcommand == "teardown":
        if args.provider == "oci":
            import json
            try:
                from . import oci_provider
            except ImportError:
                import oci_provider
            oci_bin = oci_provider.find_oci_binary()
            ctx = oci_provider.resolve_oci_context(
                project_id=args.project,
                compartment_id=args.compartment_id,
                tenancy_id=args.tenancy_id,
                oci_config=args.oci_config,
                oci_profile=args.oci_profile,
            )
            terminated = oci_provider.terminate_oci_target(
                oci_bin, ctx["compartment_id"], args.instance_name,
                oci_config=args.oci_config, oci_profile=args.oci_profile,
            )
            print(json.dumps({"terminated": terminated}, indent=2))
            sys.exit(0)
        if not args.project:
            parser.error("--project is required for GCP teardown")
        gcloud = find_gcloud_binary()
        res = run_command([gcloud, "compute", "instances", "delete", args.instance_name, f"--project={args.project}", f"--zone={args.zone}", "--quiet"], capture=False)
        sys.exit(res.returncode)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
