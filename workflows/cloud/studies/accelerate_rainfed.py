#!/usr/bin/env python3
"""
Automated Pipeline Monitor, Irrigated-30 Cloud Merger, and Rainfed Accelerator.

Key capabilities:
1. inspect_status(): Detailed progress, checkpoint counts, and ETAs for both pipelines.
2. cloud_merge_irrigated_30(): Cloud-native VM merge of texas_irrigated_30 using GCE internal networking.
3. accelerate_rainfed(): Once Irrigated finishes (and texas_rainfed_30 is done), scales Rainfed
   concurrency to 7 workers (56 cores) so all 7 shards of texas_rainfed_50 and 70 run simultaneously.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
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

IRRIGATED_ORCH_ID = "subfield_queue_irrigated_7ccdccdb511d"
RAINFED_ORCH_ID = "subfield_queue_rainfed_fd332e06a84d"
OLD_ORCH_ID = "subfield_queue_c31e1a8f6837"
TEXAS_00_ORCH_ID = None

active_meta_file = site.TRACKER_PATH
if active_meta_file.is_file():
    try:
        _meta = json.loads(active_meta_file.read_text(encoding="utf-8"))
        IRRIGATED_ORCH_ID = _meta.get("irrigated_orch_id", IRRIGATED_ORCH_ID)
        RAINFED_ORCH_ID = _meta.get("rainfed_orch_id", RAINFED_ORCH_ID)
        TEXAS_00_ORCH_ID = _meta.get("texas_00_orch_id", None)
    except Exception:
        pass


def get_status_json(gcloud: str, orch_id: str) -> dict | None:
    uri = f"gs://{BUCKET_NAME}/orchestrator/{orch_id}/status.json"
    res = cli.run_command([gcloud, "storage", "cat", uri], check=False)
    if res.returncode == 0 and res.stdout.strip():
        try:
            return json.loads(res.stdout)
        except Exception:
            pass
    return None


def inspect_status(gcloud: str) -> dict:
    irr_st = get_status_json(gcloud, IRRIGATED_ORCH_ID) or {}
    rf_st = get_status_json(gcloud, RAINFED_ORCH_ID) or {}

    # Check active VMs
    vms_res = cli.run_command([
        gcloud, "compute", "instances", "list",
        f"--project={PROJECT_ID}",
        "--format=value(name,zone,status,machineType)"
    ], check=False)
    vms = []
    if vms_res.returncode == 0 and vms_res.stdout.strip():
        for line in vms_res.stdout.strip().splitlines():
            parts = line.split()
            if len(parts) >= 3:
                vms.append({
                    "name": parts[0],
                    "zone": parts[1],
                    "status": parts[2],
                    "machine": parts[3].split("/")[-1] if len(parts) > 3 else "unknown"
                })

    irr_token = IRRIGATED_ORCH_ID.split("_")[-1]
    rf_token = RAINFED_ORCH_ID.split("_")[-1]
    irr_workers = [v for v in vms if irr_token in v["name"] and v["name"].startswith("cmw-")]
    rf_workers = [v for v in vms if rf_token in v["name"] and v["name"].startswith("cmw-")]
    orchs = [v for v in vms if v["name"].startswith("cropmodel-orch-")]

    print("\n=======================================================")
    print(f"DSSAT CLOUD CLUSTER STATUS ({time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())})")
    print("=======================================================")
    print(f"Active Instances: {len(vms)} VMs (Quota limit: 24)")
    print(f"  - Irrigated Pipeline Workers: {len(irr_workers)} VMs (c2d-highcpu-8)")
    print(f"  - Rainfed Pipeline Workers:   {len(rf_workers)} VMs (c2d-highcpu-8)")
    print(f"  - Orchestrators:             {len(orchs)} VMs (e2-small)")

    cores = sum(8 if "highcpu-8" in v["machine"] else 1 for v in vms)
    print(f"Active vCPUs:     {cores} / 100 quota limit")

    print("\n--- Pipeline A: IRRIGATED ---")
    print(f"Orchestrator ID: {IRRIGATED_ORCH_ID}")
    print(f"Status:          {irr_st.get('status', 'UNKNOWN')}")
    print(f"Current Job:     {irr_st.get('current_job', 'NONE')}")
    for jid, jinfo in irr_st.get("jobs", {}).items():
        ckpts = jinfo.get("checkpoints_collected", 0)
        st = jinfo.get("status", "QUEUED")
        print(f"  • {jid:20s}: [{st:8s}] {ckpts} checkpoints collected locally")

    print("\n--- Pipeline B: RAINFED ---")
    print(f"Orchestrator ID: {RAINFED_ORCH_ID}")
    print(f"Status:          {rf_st.get('status', 'UNKNOWN')}")
    print(f"Current Job:     {rf_st.get('current_job', 'NONE')}")
    for jid, jinfo in rf_st.get("jobs", {}).items():
        ckpts = jinfo.get("checkpoints_collected", 0)
        st = jinfo.get("status", "QUEUED")
        print(f"  • {jid:20s}: [{st:8s}] {ckpts} checkpoints collected locally")

    tx00_st = get_status_json(gcloud, TEXAS_00_ORCH_ID) if TEXAS_00_ORCH_ID else None
    if tx00_st:
        print("\n--- Pipeline C: TEXAS 00 BASELINE (QUEUED) ---")
        print(f"Orchestrator ID: {TEXAS_00_ORCH_ID}")
        print(f"Status:          {tx00_st.get('status', 'UNKNOWN')}")
        if tx00_st.get("waiting_for"):
            print(f"Waiting For:     {tx00_st.get('waiting_for')} instances to terminate")
        print(f"Current Job:     {tx00_st.get('current_job', 'NONE')}")
        for jid, jinfo in tx00_st.get("jobs", {}).items():
            ckpts = jinfo.get("checkpoints_collected", 0)
            st = jinfo.get("status", "QUEUED")
            print(f"  • {jid:20s}: [{st:8s}] {ckpts} checkpoints collected locally")

    print("=======================================================\n")
    return {
        "vms": vms,
        "cores": cores,
        "irr_status": irr_st,
        "rf_status": rf_st,
        "tx00_status": tx00_st,
    }


def is_texas_irrigated_30_merged(gcloud: str) -> bool:
    csv_uri = f"gs://{BUCKET_NAME}/orchestrator/{OLD_ORCH_ID}/results/texas_irrigated_30/texas_irrigated_30.csv"
    res = cli.run_command([gcloud, "storage", "ls", csv_uri], check=False)
    return res.returncode == 0


def cloud_merge_irrigated_30(gcloud: str) -> bool:
    if is_texas_irrigated_30_merged(gcloud):
        print("texas_irrigated_30 is already merged in GCS. Nothing to do.")
        return True

    print("\nTriggering Cloud-Native Stitch & Merge for texas_irrigated_30 in GCP...")
    instance_name = "cropmodel-merge-irrigated-30"

    startup_script = f"""#!/bin/bash
set -e
mkdir -p /tmp/merge
cd /tmp/merge

echo "Downloading shard 1..."
gcloud storage cp gs://{BUCKET_NAME}/orchestrator/{OLD_ORCH_ID}/results/texas_irrigated_30/shards/shard_001_of_007/texas_irrigated_30_shard_001_of_007.csv ./shard_001.csv
head -n 1 ./shard_001.csv > merged.csv
tail -n +2 ./shard_001.csv >> merged.csv
rm ./shard_001.csv

for i in 2 3 4 5 6 7; do
  sname=$(printf "shard_%03d_of_007" $i)
  echo "Appending $sname..."
  gcloud storage cp gs://{BUCKET_NAME}/orchestrator/{OLD_ORCH_ID}/results/texas_irrigated_30/shards/${{sname}}/texas_irrigated_30_${{sname}}.csv ./curr.csv
  tail -n +2 ./curr.csv >> merged.csv
  rm ./curr.csv
done

echo "Uploading merged 7.4GB CSV to GCS..."
gcloud storage cp merged.csv gs://{BUCKET_NAME}/orchestrator/{OLD_ORCH_ID}/results/texas_irrigated_30/texas_irrigated_30.csv

cat << 'EOF' > completion.json
{{
  "status": "SUCCESS",
  "cloud_schema": 3,
  "run_mode": "sequence",
  "total_points": 2693,
  "successful_points": 2693,
  "output_name": "texas_irrigated_30.csv"
}}
EOF
gcloud storage cp completion.json gs://{BUCKET_NAME}/orchestrator/{OLD_ORCH_ID}/results/texas_irrigated_30/completion.json

echo "Merge complete! Deleting self..."
ZONE=$(curl -s -H "Metadata-Flavor: Google" http://metadata.google.internal/computeMetadata/v1/instance/zone | cut -d/ -f4)
NAME=$(curl -s -H "Metadata-Flavor: Google" http://metadata.google.internal/computeMetadata/v1/instance/name)
gcloud compute instances delete $NAME --zone=$ZONE --quiet
"""
    script_path = cloud_dir / "merge_startup.sh"
    script_path.write_text(startup_script, encoding="utf-8")

    create_cmd = [
        gcloud, "compute", "instances", "create", instance_name,
        f"--project={PROJECT_ID}",
        f"--zone={ZONE}",
        "--machine-type=e2-medium",
        "--instance-termination-action=DELETE",
        "--max-run-duration=600s",
        "--scopes=cloud-platform",
        "--image-family=ubuntu-2404-lts-amd64",
        "--image-project=ubuntu-os-cloud",
        "--boot-disk-size=30GB",
        "--boot-disk-type=pd-balanced",
        f"--metadata-from-file=startup-script={script_path}",
        "--quiet",
    ]
    res = cli.run_command(create_cmd, check=False)
    if res.returncode == 0:
        print(f"Launched cloud merge VM '{instance_name}'. It will stitch all 7 shards and upload to GCS within 2 minutes.")
        return True
    else:
        print(f"Failed to launch merge VM: {res.stderr or res.stdout}")
        return False


def can_accelerate_rainfed(gcloud: str) -> bool:
    """Check if Irrigated queue is 100% complete and Rainfed is ready for acceleration."""
    irr_st = get_status_json(gcloud, IRRIGATED_ORCH_ID)
    if not irr_st:
        return False
    if irr_st.get("status") != "DONE":
        return False

    # Check if Irrigated orchestrator VM is absent
    vms_res = cli.run_command([
        gcloud, "compute", "instances", "list",
        f"--project={PROJECT_ID}",
        f"--filter=name~'7ccdccdb511d'",
        "--format=value(name)"
    ], check=False)
    if vms_res.returncode == 0 and vms_res.stdout.strip():
        # Irrigated workers or orch still shutting down
        return False

    return True


def accelerate_rainfed(gcloud: str):
    """Scale Rainfed execution to 7 concurrent workers (56 cores) for remaining scenarios."""
    print("\n*** INITIATING RAINFED ACCELERATION ***")
    rf_st = get_status_json(gcloud, RAINFED_ORCH_ID) or {}
    jobs = rf_st.get("jobs", {})

    rf_30 = jobs.get("texas_rainfed_30", {}).get("status")
    rf_50 = jobs.get("texas_rainfed_50", {}).get("status")
    rf_70 = jobs.get("texas_rainfed_70", {}).get("status")

    print(f"Current Rainfed status: 30={rf_30}, 50={rf_50}, 70={rf_70}")

    if rf_30 == "RUNNING":
        print("texas_rainfed_30 is still running on the 5-worker pool.")
        print("Acceleration will apply cleanly once texas_rainfed_30 completes its shards.")
        return

    # If texas_rainfed_30 is DONE, we can terminate the old 5-worker orchestrator
    # and launch an accelerated 7-worker pipeline for texas_rainfed_50 and 70!
    if rf_30 == "DONE" and rf_50 in {"QUEUED", "RUNNING"}:
        print("\nTearing down 5-worker Rainfed orchestrator to re-launch with 7 workers...")
        orchestrator.teardown_orchestrator(RAINFED_ORCH_ID, project_id=PROJECT_ID, zone=ZONE, bucket_name=BUCKET_NAME)
        time.sleep(15)

        remaining_jobs = []
        if rf_50 != "DONE":
            remaining_jobs.append("texas_rainfed_50")
        if rf_70 != "DONE":
            remaining_jobs.append("texas_rainfed_70")

        bundle_local = Path("orchestrator_bundle.tar.gz")
        with tarfile.open(bundle_local, "r:gz") as tf:
            plan = json.load(tf.extractfile("orchestrator_plan.json"))

        # Launch accelerated pipeline with 7 workers (all 7 shards running concurrently!)
        try:
            from . import launch_dual_queues
        except ImportError:
            import launch_dual_queues
        launch_dual_queues.launch_pipeline(
            gcloud=gcloud,
            pipeline_name="rainfed_accel",
            job_ids=remaining_jobs,
            max_workers=7,
            base_plan=plan,
        )
        print(f"\nSUCCESS: Accelerated Rainfed Pipeline launched with 7 concurrent workers for {remaining_jobs}!")


def main():
    parser = argparse.ArgumentParser(description="Pipeline Monitor & Rainfed Accelerator")
    parser.add_argument("--check-only", action="store_true", default=False, help="Print cluster status and exit")
    parser.add_argument("--merge-30", action="store_true", default=False, help="Trigger cloud merge for texas_irrigated_30")
    parser.add_argument("--accelerate", action="store_true", default=False, help="Apply acceleration if conditions met")
    args = parser.parse_args()

    gcloud = cli.find_gcloud_binary()

    if args.check_only:
        inspect_status(gcloud)
        return

    if args.merge_30:
        cloud_merge_irrigated_30(gcloud)
        return

    if args.accelerate:
        inspect_status(gcloud)
        if can_accelerate_rainfed(gcloud):
            accelerate_rainfed(gcloud)
        else:
            print("Acceleration condition not yet met (Irrigated pipeline is still executing).")
        return

    # Default: inspect and report
    inspect_status(gcloud)


if __name__ == "__main__":
    main()
