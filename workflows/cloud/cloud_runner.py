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

    raise FileNotFoundError(
        "The Google Cloud CLI ('gcloud') was not found in PATH.\n"
        "Please install gcloud:\n"
        "  - Windows: https://cloud.google.com/sdk/docs/install#windows\n"
        "  - macOS: brew install --cask gcloud-cli\n"
        "  - Linux: sudo apt-get install google-cloud-cli\n"
        "Then run: gcloud auth login && gcloud config set project YOUR_PROJECT_ID"
    )


def run_command(cmd: List[str], check: bool = True, capture: bool = True) -> subprocess.CompletedProcess[str]:
    """Execute a command across platforms safely."""
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.PIPE if capture else None,
            text=True,
            check=check,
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


def ensure_gcs_bucket(gcloud_bin: str, bucket_name: str, region: str) -> str:
    """Check if the GCS bucket exists; create it if not."""
    gcs_uri = f"gs://{bucket_name}"
    check = run_command([gcloud_bin, "storage", "buckets", "describe", gcs_uri], check=False)
    if check.returncode != 0:
        print(f">>> Creating regional GCS bucket {gcs_uri} in {region}...")
        run_command([gcloud_bin, "storage", "buckets", "create", gcs_uri, f"--location={region}"])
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


def run_smoke_test(
    project_id: Optional[str] = None,
    region: str = "europe-west1",
    zone: str = "europe-west1-b",
    machine_type: str = "c2d-highcpu-16",
    output_dir: Optional[Path] = None,
) -> int:
    """Run a fast 75ms end-to-end cloud smoke test (< €0.01)."""
    gcloud = find_gcloud_binary()
    project = project_id or get_default_project(gcloud)
    bucket_name = f"dssat-bioenergy-{project}"
    gcs_bucket = ensure_gcs_bucket(gcloud, bucket_name, region)

    downloads_dir = output_dir or (Path.home() / "Downloads" / "cropmodel_cloud_results")
    downloads_dir.mkdir(parents=True, exist_ok=True)

    run_id = f"smoke_test_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}"
    instance_name = "cropmodel-smoke-test"

    script_dir = Path(__file__).resolve().parent
    repo_root = script_dir.parents[1]

    # Find smoke test fixture payload
    fixture_dir = repo_root.parent / "DSSAT_Gridded_Run_Tutorial" / "tests" / "fixtures" / "dssat_model_smoke"
    if not fixture_dir.exists():
        fixture_dir = repo_root / "workflows" / "gridded" / "tests" / "fixtures" / "dssat_model_smoke"

    print("==================================================================")
    print("🚀 Launching CropModel Cloud Compute Smoke Test")
    print(f"Project:      {project}")
    print(f"Region/Zone:  {region} / {zone}")
    print(f"Machine:      {machine_type} (Spot VM)")
    print(f"Bucket:       {gcs_bucket}")
    print(f"Run ID:       {run_id}")
    print(f"Results Dir:  {downloads_dir}")
    print("==================================================================")

    # 1. Package test payload
    staging_tar = script_dir / "smoke_test_payload.tar.gz"
    print(">>> Packaging smoke test payload...")
    with tarfile.open(staging_tar, "w:gz", format=tarfile.PAX_FORMAT) as tar:
        for item in ["00000001.MZX", "00000001.WTH", "DSSBatch.V48", "SOIL.SOL"]:
            item_path = fixture_dir / item
            if item_path.exists():
                tar.add(item_path, arcname=item)
            else:
                raise FileNotFoundError(f"Required fixture file not found: {item_path}")

    # 2. Upload to GCS
    print(f">>> Uploading payload to {gcs_bucket}/staging/...")
    run_command([gcloud, "storage", "cp", str(staging_tar), f"{gcs_bucket}/staging/smoke_test_payload.tar.gz"])
    if staging_tar.exists():
        staging_tar.unlink()

    # Clean previous run state
    run_command([gcloud, "storage", "rm", f"{gcs_bucket}/runs/{run_id}/**"], check=False)
    run_command([gcloud, "compute", "instances", "delete", instance_name, f"--zone={zone}", "--quiet"], check=False)

    # 3. Launch Spot VM
    print(f">>> Launching Spot VM ({instance_name})...")
    startup_script = script_dir / "worker_startup.sh"
    shutdown_script = script_dir / "worker_shutdown.sh"

    metadata = f"gcs-bucket={gcs_bucket},input-tarball=smoke_test_payload.tar.gz,run-id={run_id},run-cmd=smoke-test"
    metadata_files = f"startup-script={startup_script},shutdown-script={shutdown_script}"

    run_command([
        gcloud, "compute", "instances", "create", instance_name,
        f"--project={project}",
        f"--zone={zone}",
        f"--machine-type={machine_type}",
        "--provisioning-model=SPOT",
        "--instance-termination-action=DELETE",
        "--scopes=storage-rw,compute-rw",
        "--image-family=ubuntu-2404-lts-amd64",
        "--image-project=ubuntu-os-cloud",
        "--boot-disk-size=30GB",
        "--boot-disk-type=pd-balanced",
        f"--metadata={metadata}",
        f"--metadata-from-file={metadata_files}",
    ])

    print("==================================================================")
    print("✅ Spot VM running in cloud! Waiting for job completion...")

    # 4. Poll for completion
    start_time = time.time()
    done = False
    while not done:
        time.sleep(15)
        elapsed = int(time.time() - start_time)
        check = run_command([gcloud, "storage", "ls", f"{gcs_bucket}/runs/{run_id}/DONE"], check=False)
        if check.returncode == 0:
            done = True
            print(f"\n🎉 Cloud execution finished successfully in {elapsed} seconds!")
            break

        print(f"\r⏳ Waiting for cloud job... ({elapsed}s elapsed)", end="", flush=True)
        if elapsed > 600:
            print("\n⚠️ Timed out after 10 minutes.")
            break

    # 5. Download results
    print(f"\n>>> Downloading results to {downloads_dir}...")
    run_command([gcloud, "storage", "cp", f"{gcs_bucket}/runs/{run_id}/results/*", str(downloads_dir)], check=False)
    run_command([gcloud, "storage", "cp", f"{gcs_bucket}/runs/{run_id}/logs/*", str(downloads_dir)], check=False)
    run_command([gcloud, "storage", "cp", f"{gcs_bucket}/runs/{run_id}/raw_outputs/*", str(downloads_dir)], check=False)

    print("==================================================================")
    print(f"📁 Completed! Artifacts available at: {downloads_dir}")
    for item in sorted(downloads_dir.glob("*")):
        if item.is_file():
            print(f"  - {item.name} ({item.stat().st_size} bytes)")
    print("==================================================================")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="CropModel Cloud Compute Orchestrator")
    subparsers = parser.add_subparsers(dest="subcommand", help="Available subcommands")

    # Smoke Test Subcommand
    smoke_parser = subparsers.add_parser("smoke-test", help="Run a quick low-cost (< €0.01) cloud verification job")
    smoke_parser.add_argument("--project", default=None, help="GCP Project ID (default: active gcloud project)")
    smoke_parser.add_argument("--region", default="europe-west1", help="GCP Region (default: europe-west1)")
    smoke_parser.add_argument("--zone", default="europe-west1-b", help="GCP Zone (default: europe-west1-b)")
    smoke_parser.add_argument("--machine-type", default="c2d-highcpu-16", help="GCP Machine Type (default: c2d-highcpu-16)")
    smoke_parser.add_argument("--output-dir", type=Path, default=None, help="Directory to save downloaded results")

    # Status Subcommand
    status_parser = subparsers.add_parser("status", help="List active cloud compute instances")
    status_parser.add_argument("--project", default=None, help="GCP Project ID")

    # Teardown Subcommand
    teardown_parser = subparsers.add_parser("teardown", help="Force-terminate a lingering cloud instance")
    teardown_parser.add_argument("instance_name", help="Name of the compute instance to delete")
    teardown_parser.add_argument("--zone", default="europe-west1-b", help="Zone of the compute instance")

    args = parser.parse_args()

    if args.subcommand == "smoke-test":
        sys.exit(run_smoke_test(
            project_id=args.project,
            region=args.region,
            zone=args.zone,
            machine_type=args.machine_type,
            output_dir=args.output_dir,
        ))
    elif args.subcommand == "status":
        gcloud = find_gcloud_binary()
        project = args.project or get_default_project(gcloud)
        res = run_command([gcloud, "compute", "instances", "list", f"--project={project}"], capture=False)
        sys.exit(res.returncode)
    elif args.subcommand == "teardown":
        gcloud = find_gcloud_binary()
        res = run_command([gcloud, "compute", "instances", "delete", args.instance_name, f"--zone={args.zone}", "--quiet"], capture=False)
        sys.exit(res.returncode)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
