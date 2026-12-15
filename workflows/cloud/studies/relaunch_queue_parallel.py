#!/usr/bin/env python3
"""
Relaunch the DSSAT subfield sweep queue with parallel Spot worker VMs.
Utilizes the increased vCPU quota:
- 1 orchestrator VM (e2-small, 1 vCPU)
- N worker VMs (c2d-highcpu-8, N x 8 vCPUs)
- Example for N=6: 1 + 48 = 49 vCPUs <= 50 quota.
Preserves all completed shard outputs and in-flight checkpoints from GCS.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
import tarfile

cloud_dir = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _site as site  # noqa: E402
sys.path.insert(0, str(cloud_dir))

import cloud_runner as cli
import orchestrator

PROJECT_ID = site.PROJECT_ID
BUCKET_NAME = site.BUCKET_NAME
REGION = site.REGION
ZONE = site.ZONE
ORCH_ID = "subfield_queue_c31e1a8f6837"


def main():
    parser = argparse.ArgumentParser(description="Relaunch CropModel queue with parallel workers")
    parser.add_argument("--workers", type=int, default=6, help="Number of concurrent worker VMs (default: 6)")
    args = parser.parse_args()

    num_workers = args.workers
    total_vcpus = 1 + (num_workers * 8)
    print(f"Target concurrency: {num_workers} workers x 8 vCPUs = {num_workers * 8} vCPUs (+ 1 orchestrator vCPU = {total_vcpus} vCPUs)")

    gcloud = cli.find_gcloud_binary()
    print(f"Using gcloud: {gcloud}")

    # 1. Download orchestrator_bundle.tar.gz from GCS staging
    staged_bundle_uri = f"gs://{BUCKET_NAME}/orchestrator/{ORCH_ID}/staging/orchestrator_bundle.tar.gz"
    print(f"Downloading existing plan from {staged_bundle_uri}...")

    with tempfile.TemporaryDirectory() as tmp_str:
        tmp = Path(tmp_str)
        local_bundle = tmp / "bundle.tar.gz"
        cli.run_command([gcloud, "storage", "cp", staged_bundle_uri, str(local_bundle)])

        with tarfile.open(local_bundle, "r:gz") as tf:
            plan = json.load(tf.extractfile("orchestrator_plan.json"))

    print(f"Loaded plan for orchestrator {plan.get('orchestrator_id')}")
    print(f"Number of jobs: {len(plan.get('jobs', []))}")

    # 2. Update max_concurrent_vms for all jobs
    for job in plan.get("jobs", []):
        job["max_concurrent_vms"] = num_workers
        print(f"  Job {job['job_id']}: max_concurrent_vms -> {num_workers}")

    # Clear wait pattern so it doesn't wait
    plan["wait_for_instances_pattern"] = None

    # 3. Launch the orchestrator VM with e2-small (1 vCPU)
    print(f"\nLaunching orchestrator VM with {num_workers} parallel workers configuration...")
    result = orchestrator.launch_orchestrator_vm(
        plan=plan,
        project_id=PROJECT_ID,
        region=REGION,
        zone=ZONE,
        orchestrator_machine_type="e2-small",
        bucket_name=BUCKET_NAME,
        wait_for_orchestrator=False,
    )
    print("Orchestrator VM launched successfully!")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
