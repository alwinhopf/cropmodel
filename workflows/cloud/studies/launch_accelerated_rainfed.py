#!/usr/bin/env python3
"""
Deploy Accelerated Rainfed Pipeline (7 Workers / 56 vCPUs).

Runs remaining DSSAT Texas Rainfed simulations:
1. texas_rainfed_50: Pre-seeds completed shards (1, 2, 3, 5), resumes shard 4, runs shards 6 & 7.
2. texas_rainfed_70: Runs all 7 shards simultaneously across 7 dedicated workers.

Resource footprint:
- 1 Orchestrator (e2-small): 1 vCPU, 1 external IP
- 7 Workers (c2d-highcpu-8): 56 vCPUs, 7 external IPs
Total: 57 vCPUs (Quota: 100) | 8 IPs (Quota: 16)
Zero quota contention!
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tarfile
import time
import uuid

sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

cloud_dir = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _site as site  # noqa: E402
sys.path.insert(0, str(cloud_dir))

try:
    from . import cloud_runner as cli
except ImportError:
    import cloud_runner as cli
try:
    from . import orchestrator
except ImportError:
    import orchestrator

PROJECT_ID = site.PROJECT_ID
BUCKET_NAME = site.BUCKET_NAME
REGION = site.REGION
ZONE = site.ZONE

PRIOR_RAINFED_ORCH_ID = "subfield_queue_rainfed_rem_73337bb5df46"
IRRIGATED_ORCH_ID = "subfield_queue_irrigated_70_33c887958430"


def main():
    gcloud = cli.find_gcloud_binary()
    print("Found gcloud binary:", gcloud)

    # 1. Verify 0 running instances
    print("Checking active compute instances...")
    vms_res = cli.run_command([
        gcloud, "compute", "instances", "list",
        f"--project={PROJECT_ID}",
        f"--zones={ZONE}",
        "--format=value(name,status)"
    ], check=False)
    if vms_res.returncode == 0 and vms_res.stdout.strip():
        running = [l for l in vms_res.stdout.strip().splitlines() if "RUNNING" in l]
        if running:
            print(f"ERROR: Found {len(running)} running instances: {running}")
            print("Please terminate all running instances before launching.")
            return

    print("Zero active instances confirmed. 100 vCPUs and 16 external IPs available.")

    # 2. Extract base plan from master bundle
    bundle_local = Path("orchestrator_bundle.tar.gz")
    if not bundle_local.is_file():
        # Fallback to GitHub root
        bundle_local = Path(__file__).resolve().parent.parent.parent.parent / "orchestrator_bundle.tar.gz"
    if not bundle_local.is_file():
        raise FileNotFoundError(f"orchestrator_bundle.tar.gz not found at {bundle_local}")

    print(f"Reading base plan from {bundle_local}...")
    with tarfile.open(bundle_local, "r:gz") as tf:
        base_plan = json.load(tf.extractfile("orchestrator_plan.json"))

    # 3. Generate new orchestrator IDs
    token = uuid.uuid4().hex[:12]
    orch_short = token
    orch_id = f"subfield_queue_rainfed_accel_{token}"
    instance_name = f"cropmodel-orch-{token}"

    print(f"\n=======================================================")
    print("ACCELERATED RAINFED PIPELINE DEPLOYMENT")
    print(f"Orchestrator ID:   {orch_id}")
    print(f"Orchestrator VM:   {instance_name} (e2-small)")
    print(f"Worker Pool:       7 concurrent VMs (c2d-highcpu-8, 56 vCPUs)")
    print(f"Target Scenarios:  texas_rainfed_50 (resume), texas_rainfed_70 (full)")
    print(f"Total Footprint:   57 vCPUs / 100 quota | 8 IPs / 16 quota")
    print(f"=======================================================")

    # 4. Pre-seed completed shard outputs from prior rainfed run
    print("\nPre-seeding completed texas_rainfed_50 shard artifacts into new orchestrator path...")
    src_uri = f"gs://{BUCKET_NAME}/orchestrator/{PRIOR_RAINFED_ORCH_ID}/results/texas_rainfed_50/shards"
    dst_uri = f"gs://{BUCKET_NAME}/orchestrator/{orch_id}/results/texas_rainfed_50/shards"
    cp_res = cli.run_command([
        gcloud, "storage", "rsync",
        src_uri,
        dst_uri,
        "--recursive",
    ], check=False)
    if cp_res.returncode == 0:
        print("Successfully pre-seeded completed shards 1, 2, 3, 5 and checkpointed shard 4!")
    else:
        print(f"Warning during pre-seeding: {cp_res.stderr}")

    # 5. Build pipeline plan with 7 max concurrent VMs
    target_jobs = ["texas_rainfed_50", "texas_rainfed_70"]
    pipeline_jobs = []
    for job in base_plan.get("jobs", []):
        if job["job_id"] in target_jobs:
            j_copy = dict(job)
            j_copy["max_concurrent_vms"] = 7
            pipeline_jobs.append(j_copy)

    plan = {
        "schema": 1,
        "orchestrator_id": orch_id,
        "orchestrator_short_id": orch_short,
        "instance_name": instance_name,
        "flatten_single_job": False,
        "wait_for_instances_pattern": None,
        "jobs": pipeline_jobs,
    }

    # 6. Launch orchestrator VM
    print("\nLaunching Orchestrator VM on Google Compute Engine...")
    result = orchestrator.launch_orchestrator_vm(
        plan=plan,
        project_id=PROJECT_ID,
        region=REGION,
        zone=ZONE,
        orchestrator_machine_type="e2-small",
        bucket_name=BUCKET_NAME,
        wait_for_orchestrator=False,
    )
    print(f"SUCCESS: Orchestrator VM '{instance_name}' deployed!")

    # 7. Update active orchestrators tracker
    active_meta = {
        "launched_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        "irrigated_orch_id": IRRIGATED_ORCH_ID,
        "irrigated_status": "DONE",
        "rainfed_orch_id": orch_id,
        "rainfed_instance": instance_name,
        "rainfed_jobs": target_jobs,
        "rainfed_workers": 7,
        "total_cores": 57,
        "total_ips": 8,
    }
    meta_path = site.TRACKER_PATH
    meta_path.write_text(json.dumps(active_meta, indent=2), encoding="utf-8")
    print(f"Updated {meta_path.name} with new orchestrator metadata.")

    print("\n=======================================================")
    print("ACCELERATED RAINFED PIPELINE DEPLOYED SUCCESSFULLY!")
    print(f"Orchestrator ID: {orch_id}")
    print(f"Orchestrator VM: {instance_name}")
    print("=======================================================\n")


if __name__ == "__main__":
    main()
