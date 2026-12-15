#!/usr/bin/env python3
"""
Launch Phase 2 DSSAT Clusters:
- Pipeline 1 (Irrigated 70): 7 workers (56 vCPUs) running all 7 shards of texas_irrigated_70 concurrently.
- Pipeline 2 (Rainfed Remainder): 5 workers (40 vCPUs) running texas_rainfed_50 and texas_rainfed_70 in queue.

Total Cluster Footprint:
- 56 + 40 = 96 worker vCPUs + 2 orchestrator vCPUs = 98 vCPUs (within 100 vCPU quota)
- 7 + 5 + 2 = 14 external IPs (within 16 IP quota)
- 14 instances (within 24 instance quota)
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tarfile
import time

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
    from . import launch_dual_queues as ldq
except ImportError:
    import launch_dual_queues as ldq
try:
    from . import orchestrator
except ImportError:
    import orchestrator

PROJECT_ID = site.PROJECT_ID
BUCKET_NAME = site.BUCKET_NAME
REGION = site.REGION
ZONE = site.ZONE


def main():
    gcloud = cli.find_gcloud_binary()
    print("Found gcloud binary:", gcloud)

    # 1. Verify 0 running worker/orch instances
    print("Checking active instances in europe-west1-b...")
    vms_res = cli.run_command([
        gcloud, "compute", "instances", "list",
        f"--project={PROJECT_ID}",
        f"--zones={ZONE}",
        "--format=value(name,status)"
    ], check=False)
    if vms_res.returncode == 0 and vms_res.stdout.strip():
        running = [l for l in vms_res.stdout.strip().splitlines() if "RUNNING" in l]
        if running:
            print(f"WARNING: Found {len(running)} running instances: {running}")
            print("Please ensure prior instances are stopped before launching Phase 2.")
            return

    print("Zero running instances confirmed. 100 vCPUs and 16 external IPs available.")

    # 2. Extract base plan
    bundle_local = Path("orchestrator_bundle.tar.gz")
    if not bundle_local.is_file():
        raise FileNotFoundError("orchestrator_bundle.tar.gz not found locally.")

    with tarfile.open(bundle_local, "r:gz") as tf:
        base_plan = json.load(tf.extractfile("orchestrator_plan.json"))

    # 3. Launch Pipeline 1: texas_irrigated_70 with 7 workers (56 cores)
    print("\n=======================================================")
    print("LAUNCHING PIPELINE 1: TEXAS_IRRIGATED_70 (7 WORKERS)")
    print("=======================================================")
    res_irr = ldq.launch_pipeline(
        gcloud=gcloud,
        pipeline_name="irrigated_70",
        job_ids=["texas_irrigated_70"],
        max_workers=7,
        base_plan=base_plan,
    )
    irr_orch_id = res_irr["orchestrator_id"]
    irr_instance = res_irr["instance_name"]
    print(f"Pipeline 1 Launched: ID={irr_orch_id}, VM={irr_instance}")

    # Brief delay between orchestrator VM creates
    print("Waiting 10 seconds before launching Pipeline 2...")
    time.sleep(10)

    # 4. Launch Pipeline 2: texas_rainfed_50 & 70 with 5 workers (40 cores)
    print("\n=======================================================")
    print("LAUNCHING PIPELINE 2: RAINFED REMAINDER (5 WORKERS)")
    print("=======================================================")
    res_rf = ldq.launch_pipeline(
        gcloud=gcloud,
        pipeline_name="rainfed_rem",
        job_ids=["texas_rainfed_50", "texas_rainfed_70"],
        max_workers=5,
        base_plan=base_plan,
    )
    rf_orch_id = res_rf["orchestrator_id"]
    rf_instance = res_rf["instance_name"]
    print(f"Pipeline 2 Launched: ID={rf_orch_id}, VM={rf_instance}")

    # 5. Save active IDs
    active_meta = {
        "launched_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        "irrigated_orch_id": irr_orch_id,
        "irrigated_instance": irr_instance,
        "irrigated_jobs": ["texas_irrigated_70"],
        "irrigated_workers": 7,
        "rainfed_orch_id": rf_orch_id,
        "rainfed_instance": rf_instance,
        "rainfed_jobs": ["texas_rainfed_50", "texas_rainfed_70"],
        "rainfed_workers": 5,
        "total_cores": 98,
        "total_ips": 14,
    }
    meta_path = site.TRACKER_PATH
    meta_path.write_text(json.dumps(active_meta, indent=2), encoding="utf-8")
    print(f"\nSaved active orchestrator configuration to {meta_path}")

    print("\n=======================================================")
    print("ALL REMAINING DSSAT SIMULATIONS SUCCESSFULLY LAUNCHED!")
    print(f"Total Active Footprint: 98 vCPUs (Quota: 100) | 14 IPs (Quota: 16)")
    print(f"Irrigated-70 Orchestrator : {irr_orch_id}")
    print(f"Rainfed-Rem  Orchestrator : {rf_orch_id}")
    print("=======================================================\n")


if __name__ == "__main__":
    main()
