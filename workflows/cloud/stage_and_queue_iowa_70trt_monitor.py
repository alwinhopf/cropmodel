#!/usr/bin/env python3
"""
Monitor and Retrieve Full 70-Treatment Iowa Rainfed Campaigns from Google Cloud.

Watches the Cloud Orchestrator VM progress on GCS:
- gs://dssat-bioenergy-project-62485079-bc1e-47a8-bc1/orchestrator/{orch_id}/status.json
- gs://dssat-bioenergy-project-62485079-bc1e-47a8-bc1/orchestrator/{orch_id}/results/{job_id}/{job_id}.csv

Downloads and verifies each completed campaign (00%, 30%, 50%, 70%) to:
results/campaigns/cloud_iowa_rainfed_70trt_{pct}/
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

cloud_dir = Path(__file__).resolve().parent
sys.path.insert(0, str(cloud_dir))

try:
    from . import cloud_runner as cli
except ImportError:
    import cloud_runner as cli

PROJECT_ID = "project-62485079-bc1e-47a8-bc1"
BUCKET_NAME = "dssat-bioenergy-project-62485079-bc1e-47a8-bc1"
ZONE = "europe-west1-b"

WORKSPACE_ROOT = Path("C:/Users/alwin/Documents/GitHub")
SUBFIELD_ROOT = WORKSPACE_ROOT / "DSSAT-SubField-MILP-Analysis"
CAMPAIGNS_DIR = SUBFIELD_ROOT / "results" / "campaigns"

TRACKER_PATH = cloud_dir / "active_orchestrators.json"
EXPECTED_ROWS = 2419200
EXPECTED_POINTS = 432
EXPECTED_TRTS = 70


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1048576):
            h.update(chunk)
    return h.hexdigest()


def count_csv_rows(path: Path) -> int:
    with path.open("r", encoding="utf-8", errors="replace") as f:
        return sum(1 for _ in f) - 1


def check_gcs_file_exists(gcloud: str, gcs_uri: str) -> bool:
    res = subprocess.run([gcloud, "storage", "ls", gcs_uri], capture_output=True, text=True)
    return res.returncode == 0 and gcs_uri in res.stdout


def fetch_gcs_json(gcloud: str, gcs_uri: str) -> dict | None:
    res = subprocess.run([gcloud, "storage", "cat", gcs_uri], capture_output=True, text=True)
    if res.returncode == 0 and res.stdout.strip():
        try:
            return json.loads(res.stdout)
        except Exception:
            return None
    return None


def main():
    gcloud = cli.find_gcloud_binary()
    print("Found gcloud binary:", gcloud)

    if not TRACKER_PATH.is_file():
        raise FileNotFoundError(f"Missing {TRACKER_PATH}")

    tracker = json.loads(TRACKER_PATH.read_text(encoding="utf-8"))
    orch_id = tracker.get("iowa_70trt_orch_id")
    instance_name = tracker.get("iowa_70trt_instance")
    jobs = tracker.get("iowa_70trt_jobs", [
        "iowa_rainfed_70trt_00",
        "iowa_rainfed_70trt_30",
        "iowa_rainfed_70trt_50",
        "iowa_rainfed_70trt_70",
    ])

    if not orch_id:
        raise ValueError("No active iowa_70trt_orch_id found in tracker")

    print(f"Monitoring Orchestrator: {orch_id} (VM: {instance_name})")
    print(f"Target Campaigns: {jobs}")

    completed_jobs = set()
    poll_interval = 30

    while len(completed_jobs) < len(jobs):
        # 1. Check orchestrator status.json
        status_uri = f"gs://{BUCKET_NAME}/orchestrator/{orch_id}/status.json"
        status_data = fetch_gcs_json(gcloud, status_uri)
        curr_state = status_data.get("state") if status_data else "UNKNOWN"
        curr_job = status_data.get("current_job") if status_data else "UNKNOWN"
        now_str = time.strftime("%H:%M:%S", time.localtime())

        print(f"[{now_str}] Orchestrator State: {curr_state} | Current Job: {curr_job} | Completed: {len(completed_jobs)}/{len(jobs)}")

        # 2. Check each job's output
        for jid in jobs:
            if jid in completed_jobs:
                continue

            csv_uri = f"gs://{BUCKET_NAME}/orchestrator/{orch_id}/results/{jid}/{jid}.csv"
            if check_gcs_file_exists(gcloud, csv_uri):
                print(f"\n=======================================================")
                print(f"DOWNLOADING COMPLETED CAMPAIGN: {jid}")
                print(f"Source: {csv_uri}")
                
                local_dir = CAMPAIGNS_DIR / f"cloud_{jid}"
                local_dir.mkdir(parents=True, exist_ok=True)
                local_csv = local_dir / f"{jid}.csv"

                t0 = time.time()
                for attempt in range(5):
                    try:
                        cli.run_command([gcloud, "storage", "cp", csv_uri, str(local_csv)])
                        break
                    except Exception as exc:
                        if attempt < 4:
                            print(f"Download attempt {attempt+1} failed: {exc}. Retrying in 15s...")
                            time.sleep(15)
                        else:
                            raise
                dl_time = time.time() - t0

                # Validate
                csv_size_mb = local_csv.stat().st_size / 1e6
                rows_count = count_csv_rows(local_csv)
                csv_hash = sha256_file(local_csv)

                print(f"Downloaded: {local_csv.name} ({csv_size_mb:.1f} MB in {dl_time:.1f}s)")
                print(f"Rows Count: {rows_count:,} (Expected: {EXPECTED_ROWS:,})")
                print(f"SHA-256:    {csv_hash}")

                if rows_count != EXPECTED_ROWS:
                    print(f"WARNING: Row count mismatch for {jid}: got {rows_count}, expected {EXPECTED_ROWS}")
                else:
                    print(f"SUCCESS: {jid} verified completely!")
                    completed_jobs.add(jid)
                print(f"=======================================================\n")

        # 3. Check if DONE flag is present
        done_uri = f"gs://{BUCKET_NAME}/orchestrator/{orch_id}/DONE"
        if check_gcs_file_exists(gcloud, done_uri) and len(completed_jobs) == len(jobs):
            print(f"Orchestrator {orch_id} marked DONE on GCS. All campaigns retrieved successfully!")
            break

        time.sleep(poll_interval)

    print("\nALL 4 IOWA 70-TREATMENT CAMPAIGNS RETRIEVED AND VERIFIED SUCCESSFULLY!")


if __name__ == "__main__":
    main()
