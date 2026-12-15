#!/usr/bin/env python3
"""
Launch Dual Orchestrator Queues (Option B) for DSSAT Cloud Execution.

Enforces resource limits under 100 vCPUs and 16 In-Use External IPs:
- Irrigated Queue (texas_irrigated_50, texas_irrigated_70):
    - Orchestrator: e2-small (1 vCPU, Standard)
    - Workers: 7 Spot VMs (c2d-highcpu-8, 56 vCPUs total)
    - All 7 shards run simultaneously!
    - Subtotal: 57 vCPUs, 8 VMs/IPs
- Rainfed Queue (texas_rainfed_30, texas_rainfed_50, texas_rainfed_70):
    - Orchestrator: e2-small (1 vCPU, Standard)
    - Workers: 5 Spot VMs (c2d-highcpu-8, 40 vCPUs total)
    - 5 shards run in parallel, 2 queue
    - Subtotal: 41 vCPUs, 6 VMs/IPs
- Total Cluster Footprint:
    - 57 + 41 = 98 vCPUs (within 100 vCPU quota)
    - 8 + 6 = 14 external IPs (within 16 IP quota)
    - 14 instances (within 24 instance quota)
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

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
OLD_ORCH_ID = "subfield_queue_c31e1a8f6837"


def wait_for_job_completion(gcloud: str, orch_id: str, job_id: str, timeout_seconds: int = 14400) -> bool:
    """Poll GCS until job_id has merged completion.json and output CSV."""
    csv_uri = f"gs://{BUCKET_NAME}/orchestrator/{orch_id}/results/{job_id}/{job_id}.csv"
    comp_uri = f"gs://{BUCKET_NAME}/orchestrator/{orch_id}/results/{job_id}/completion.json"
    print(f"Monitoring {job_id} completion in GCS (timeout: {timeout_seconds}s)...")

    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        res1 = cli.run_command([gcloud, "storage", "ls", comp_uri], check=False)
        res2 = cli.run_command([gcloud, "storage", "ls", csv_uri], check=False)
        if res1.returncode == 0 and res2.returncode == 0:
            print(f"\nSUCCESS: {job_id} merged output confirmed in GCS!")
            return True

        # Check completed shards
        shards_res = cli.run_command([gcloud, "storage", "ls", f"gs://{BUCKET_NAME}/orchestrator/{orch_id}/results/{job_id}/shards/*/completion.json"], check=False)
        completed_shards = len([l for l in shards_res.stdout.splitlines() if "completion.json" in l]) if shards_res.returncode == 0 else 0

        # Check status.json
        s_res = cli.run_command([gcloud, "storage", "cat", f"gs://{BUCKET_NAME}/orchestrator/{orch_id}/status.json"], check=False)
        ckpts = 0
        if s_res.returncode == 0:
            try:
                st = json.loads(s_res.stdout)
                ckpts = st.get("jobs", {}).get(job_id, {}).get("checkpoints_collected", 0)
            except Exception:
                pass

        print(f"  [{time.strftime('%H:%M:%S')}] {job_id}: {completed_shards}/7 shards completed | {ckpts} checkpoints collected locally")
        time.sleep(30)

    print(f"WARNING: Timed out waiting for {job_id} to merge after {timeout_seconds}s.")
    return False


def teardown_old_orchestrator(gcloud: str, orch_id: str):
    """Gracefully terminate old orchestrator and its workers."""
    print(f"\nTearing down old orchestrator '{orch_id}' and worker VMs...")
    res = orchestrator.teardown_orchestrator(
        orch_id,
        project_id=PROJECT_ID,
        zone=ZONE,
        bucket_name=BUCKET_NAME,
    )
    print("Old orchestrator teardown complete:")
    print(json.dumps(res, indent=2))
    # Give GCE a brief moment for IP addresses to release
    print("Waiting 15 seconds for IP address quota to release...")
    time.sleep(15)


def extract_base_plan(gcloud: str) -> dict:
    """Load existing staged plan."""
    bundle_local = Path("orchestrator_bundle.tar.gz")
    if not bundle_local.is_file():
        staged_bundle_uri = f"gs://{BUCKET_NAME}/orchestrator/{OLD_ORCH_ID}/staging/orchestrator_bundle.tar.gz"
        print(f"Downloading master bundle from {staged_bundle_uri}...")
        cli.run_command([gcloud, "storage", "cp", staged_bundle_uri, str(bundle_local)])

    with tarfile.open(bundle_local, "r:gz") as tf:
        plan = json.load(tf.extractfile("orchestrator_plan.json"))
    return plan


def launch_pipeline(
    gcloud: str,
    pipeline_name: str,
    job_ids: list[str],
    max_workers: int,
    base_plan: dict,
) -> dict:
    """Configure and launch an orchestrated queue pipeline."""
    token = uuid.uuid4().hex[:12]
    orch_short = token
    orch_id = f"subfield_queue_{pipeline_name}_{token}"
    instance_name = f"cropmodel-orch-{token}"

    print(f"\n==================================================")
    print(f"Launching Pipeline: {pipeline_name.upper()}")
    print(f"Orchestrator ID: {orch_id}")
    print(f"Instance Name:   {instance_name}")
    print(f"Worker Pool:     {max_workers} VMs (c2d-highcpu-8, {max_workers * 8} vCPUs)")
    print(f"Jobs:            {', '.join(job_ids)}")
    print(f"==================================================")

    # Filter and update jobs
    pipeline_jobs = []
    for job in base_plan.get("jobs", []):
        if job["job_id"] in job_ids:
            j_copy = dict(job)
            j_copy["max_concurrent_vms"] = max_workers
            pipeline_jobs.append(j_copy)

    if not pipeline_jobs:
        raise ValueError(f"No matching jobs found for pipeline '{pipeline_name}' in {job_ids}")

    plan = {
        "schema": 1,
        "orchestrator_id": orch_id,
        "orchestrator_short_id": orch_short,
        "instance_name": instance_name,
        "flatten_single_job": False,
        "wait_for_instances_pattern": None,
        "jobs": pipeline_jobs,
    }

    result = orchestrator.launch_orchestrator_vm(
        plan=plan,
        project_id=PROJECT_ID,
        region=REGION,
        zone=ZONE,
        orchestrator_machine_type="e2-small",
        bucket_name=BUCKET_NAME,
        wait_for_orchestrator=False,
    )
    print(f"Pipeline {pipeline_name.upper()} launched successfully!")
    return result


def main():
    parser = argparse.ArgumentParser(description="Launch Dual Orchestrator Queues (Option B)")
    parser.add_argument("--wait-current", action="store_true", default=True,
                        help="Wait for current texas_irrigated_30 job to finish before launching (default: True)")
    parser.add_argument("--skip-wait", dest="wait_current", action="store_false",
                        help="Do not wait for current job; tear down immediately")
    parser.add_argument("--include-irrigated-30", action="store_true", default=False,
                        help="Include texas_irrigated_30 in irrigated queue (only needed if restarting from scratch)")
    parser.add_argument("--dry-run", action="store_true", default=False,
                        help="Validate plans and print configuration without modifying cloud resources")
    args = parser.parse_args()

    gcloud = cli.find_gcloud_binary()
    print(f"Using gcloud: {gcloud}")

    if args.dry_run:
        print("\n*** DRY RUN MODE: Validating plans and pipeline setup ***")
        base_plan = extract_base_plan(gcloud)
        irrigated_jobs = ["texas_irrigated_50", "texas_irrigated_70"]
        rainfed_jobs = ["texas_rainfed_30", "texas_rainfed_50", "texas_rainfed_70"]

        print(f"\nIrrigated Queue: {len(irrigated_jobs)} jobs, 7 workers (56 cores) + 1 orch = 57 cores")
        for j in base_plan.get("jobs", []):
            if j["job_id"] in irrigated_jobs:
                print(f"  - {j['job_id']}: {len(j.get('shards', []))} shards")

        print(f"\nRainfed Queue: {len(rainfed_jobs)} jobs, 5 workers (40 cores) + 1 orch = 41 cores")
        for j in base_plan.get("jobs", []):
            if j["job_id"] in rainfed_jobs:
                print(f"  - {j['job_id']}: {len(j.get('shards', []))} shards")

        print(f"\nTotal: 12 workers (96 cores) + 2 orchs (2 cores) = 98 cores (quota: 100)")
        print(f"Total VMs: 14 (quota: 16 IPs, 24 instances)")
        print("Dry run validation SUCCESS!")
        return

    # Step 1: Wait for texas_irrigated_30 or verify its completion
    if args.wait_current:
        print("Checking if texas_irrigated_30 is already finished or waiting for completion...")
        done = wait_for_job_completion(gcloud, OLD_ORCH_ID, "texas_irrigated_30", timeout_seconds=14400)
        if not done:
            print("Job did not finish in time; aborting launch to avoid quota conflict.")
            sys.exit(1)

    # Step 2: Teardown old orchestrator and workers
    teardown_old_orchestrator(gcloud, OLD_ORCH_ID)

    # Step 3: Load master plan
    base_plan = extract_base_plan(gcloud)

    # Step 4: Define job lists
    irrigated_jobs = ["texas_irrigated_50", "texas_irrigated_70"]
    if args.include_irrigated_30:
        irrigated_jobs.insert(0, "texas_irrigated_30")

    rainfed_jobs = ["texas_rainfed_30", "texas_rainfed_50", "texas_rainfed_70"]

    # Step 5: Launch Pipeline A (Irrigated Queue: 7 workers x 8 cores = 56 cores)
    irr_res = launch_pipeline(
        gcloud=gcloud,
        pipeline_name="irrigated",
        job_ids=irrigated_jobs,
        max_workers=7,
        base_plan=base_plan,
    )

    # Brief delay between launching orchestrators
    time.sleep(10)

    # Step 6: Launch Pipeline B (Rainfed Queue: 5 workers x 8 cores = 40 cores)
    rf_res = launch_pipeline(
        gcloud=gcloud,
        pipeline_name="rainfed",
        job_ids=rainfed_jobs,
        max_workers=5,
        base_plan=base_plan,
    )

    print("\n==================================================")
    print("BOTH PIPELINES SUCCESSFULLY LAUNCHED!")
    print(f"Irrigated: {irr_res.get('orchestrator_instance')}")
    print(f"Rainfed:   {rf_res.get('orchestrator_instance')}")
    print("Total Worker Concurrency: 12 workers (7 Irrigated + 5 Rainfed)")
    print("Total Cluster Cores:      98 vCPUs (57 Irrigated + 41 Rainfed <= 100 limit)")
    print("Total Cluster VMs/IPs:    14 VMs (8 Irrigated + 6 Rainfed <= 16 limit)")
    print("==================================================")


if __name__ == "__main__":
    main()
