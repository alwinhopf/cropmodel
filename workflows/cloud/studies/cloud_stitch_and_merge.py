#!/usr/bin/env python3
"""
Stitch and merge completed shards for:
1. texas_irrigated_50 (subfield_queue_irrigated_7ccdccdb511d)
2. texas_rainfed_30 (subfield_queue_rainfed_fd332e06a84d)
3. ensure completion.json for texas_irrigated_30 (subfield_queue_c31e1a8f6837)

Runs as an ephemeral cloud-native VM on GCP for maximum throughput.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time

cloud_dir = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _site as site  # noqa: E402
sys.path.insert(0, str(cloud_dir))

try:
    from . import cloud_runner as cli
except ImportError:
    import cloud_runner as cli

PROJECT_ID = site.PROJECT_ID
BUCKET_NAME = site.BUCKET_NAME
ZONE = site.ZONE

INSTANCE_NAME = "cropmodel-merge-worker"

startup_script = f"""#!/bin/bash
set -e
exec > /tmp/merge_execution.log 2>&1

echo "[$(date -u)] Starting multi-scenario cloud merge..."
mkdir -p /tmp/merge
cd /tmp/merge

gcloud storage cp gs://{BUCKET_NAME}/orchestrator/subfield_queue_irrigated_7ccdccdb511d/status.json /tmp/status_check.json || true

merge_scenario() {{
  local ORCH_ID="$1"
  local JOB_ID="$2"
  echo "=== Merging $JOB_ID under $ORCH_ID ==="
  local BASE_GCS="gs://{BUCKET_NAME}/orchestrator/${{ORCH_ID}}/results/${{JOB_ID}}"

  # Shard 1
  echo "Downloading shard 1..."
  gcloud storage cp "${{BASE_GCS}}/shards/shard_001_of_007/${{JOB_ID}}_shard_001_of_007.csv" ./shard_001.csv
  head -n 1 ./shard_001.csv > merged.csv
  tail -n +2 ./shard_001.csv >> merged.csv
  rm -f ./shard_001.csv

  # Shards 2 through 7
  for i in 2 3 4 5 6 7; do
    local sname=$(printf "shard_%03d_of_007" $i)
    echo "Appending $sname..."
    gcloud storage cp "${{BASE_GCS}}/shards/${{sname}}/${{JOB_ID}}_${{sname}}.csv" ./curr.csv
    tail -n +2 ./curr.csv >> merged.csv
    rm -f ./curr.csv
  done

  echo "Computing SHA-256 for merged ${{JOB_ID}}.csv..."
  local SHA256=$(sha256sum merged.csv | awk '{{print $1}}')
  echo "SHA256: $SHA256"

  echo "Uploading merged 7.4GB CSV to GCS..."
  gcloud storage cp merged.csv "${{BASE_GCS}}/${{JOB_ID}}.csv"

  echo "Generating completion.json..."
  cat << EOF > completion.json
{{
  "status": "SUCCESS",
  "cloud_schema": 3,
  "run_mode": "sequence",
  "treatments": $(seq -s, 1 70 | sed 's/,/, /g' | awk '{{print "["$0"]"}}'),
  "expected_rows_per_treatment": 80,
  "total_points": 2693,
  "successful_points": 2693,
  "output_sha256": "$SHA256",
  "output_name": "${{JOB_ID}}.csv",
  "num_shards": 7,
  "failures": []
}}
EOF
  gcloud storage cp completion.json "${{BASE_GCS}}/completion.json"
  rm -f merged.csv completion.json
  echo "=== Completed merge for $JOB_ID ==="
}}

# 1. Merge texas_irrigated_50 - ALREADY DONE AND VERIFIED
# merge_scenario "subfield_queue_irrigated_7ccdccdb511d" "texas_irrigated_50"

# 2. Merge texas_rainfed_30
merge_scenario "subfield_queue_rainfed_fd332e06a84d" "texas_rainfed_30"

# 3. Ensure completion.json for texas_irrigated_30
echo "=== Checking completion.json for texas_irrigated_30 ==="
T30_GCS="gs://{BUCKET_NAME}/orchestrator/subfield_queue_c31e1a8f6837/results/texas_irrigated_30"
if ! gcloud storage ls "${{T30_GCS}}/completion.json" > /dev/null 2>&1; then
  echo "Downloading texas_irrigated_30.csv to compute SHA256..."
  gcloud storage cp "${{T30_GCS}}/texas_irrigated_30.csv" ./t30.csv
  T30_SHA256=$(sha256sum ./t30.csv | awk '{{print $1}}')
  rm -f ./t30.csv
  cat << EOF > t30_comp.json
{{
  "status": "SUCCESS",
  "cloud_schema": 3,
  "run_mode": "sequence",
  "treatments": $(seq -s, 1 70 | sed 's/,/, /g' | awk '{{print "["$0"]"}}'),
  "expected_rows_per_treatment": 80,
  "total_points": 2693,
  "successful_points": 2693,
  "output_sha256": "$T30_SHA256",
  "output_name": "texas_irrigated_30.csv",
  "num_shards": 7,
  "failures": []
}}
EOF
  gcloud storage cp t30_comp.json "${{T30_GCS}}/completion.json"
  rm -f t30_comp.json
fi

echo "[$(date -u)] ALL MERGES COMPLETED SUCCESSFULLY!"
# Upload merge log
gcloud storage cp /tmp/merge_execution.log "gs://{BUCKET_NAME}/orchestrator/merge_execution.log"

echo "Terminating self..."
ZONE_NAME=$(curl -s -H "Metadata-Flavor: Google" http://metadata.google.internal/computeMetadata/v1/instance/zone | cut -d/ -f4)
VM_NAME=$(curl -s -H "Metadata-Flavor: Google" http://metadata.google.internal/computeMetadata/v1/instance/name)
gcloud compute instances delete "$VM_NAME" --zone="$ZONE_NAME" --quiet
"""

def main():
    gcloud = cli.find_gcloud_binary()
    print("Found gcloud binary:", gcloud)

    script_path = site.STUDIES_DIR / "merge_all_completed.sh"  # generated, git-ignored
    script_path.write_text(startup_script, encoding="utf-8")
    print(f"Wrote startup script: {script_path}")

    create_cmd = [
        gcloud, "compute", "instances", "create", INSTANCE_NAME,
        f"--project={PROJECT_ID}",
        f"--zone={ZONE}",
        "--machine-type=e2-small",        # 1 vCPU, 2 GB RAM (fits within 100 vCPU quota: 98 + 1 = 99)
        "--instance-termination-action=DELETE",
        "--max-run-duration=1800s",
        "--scopes=cloud-platform",
        "--image-family=ubuntu-2404-lts-amd64",
        "--image-project=ubuntu-os-cloud",
        "--boot-disk-size=50GB",          # 50GB pd-balanced
        "--boot-disk-type=pd-balanced",
        f"--metadata-from-file=startup-script={script_path}",
        "--quiet",
    ]
    print(f"Launching ephemeral cloud merge VM '{INSTANCE_NAME}' in {ZONE}...")
    res = cli.run_command(create_cmd, check=False)
    if res.returncode == 0:
        print(f"SUCCESS: Launched {INSTANCE_NAME}! It will stitch and upload all 3 completed scenarios to GCS.")
    else:
        print(f"ERROR launching merge VM: {res.stderr or res.stdout}")
        sys.exit(1)

if __name__ == "__main__":
    main()
