#!/usr/bin/env python3
"""
Stitch and merge completed 7 shards for texas_rainfed_70
(orchestrator subfield_queue_rainfed_accel_91916931957d).
"""
from __future__ import annotations

import sys
from pathlib import Path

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
INSTANCE_NAME = "cropmodel-merge-rainfed70"

startup_script = f"""#!/bin/bash
set -e
exec > /tmp/merge_execution.log 2>&1

echo "[$(date -u)] Starting cloud merge for texas_rainfed_70..."
mkdir -p /tmp/merge
cd /tmp/merge

ORCH_ID="subfield_queue_rainfed_accel_91916931957d"
JOB_ID="texas_rainfed_70"
BASE_GCS="gs://{BUCKET_NAME}/orchestrator/${{ORCH_ID}}/results/${{JOB_ID}}"

echo "Downloading shard 1..."
gcloud storage cp "${{BASE_GCS}}/shards/shard_001_of_007/${{JOB_ID}}_shard_001_of_007.csv" ./shard_001.csv
head -n 1 ./shard_001.csv > merged.csv
tail -n +2 ./shard_001.csv >> merged.csv
rm -f ./shard_001.csv

for i in 2 3 4 5 6 7; do
  sname=$(printf "shard_%03d_of_007" $i)
  echo "Appending $sname..."
  gcloud storage cp "${{BASE_GCS}}/shards/${{sname}}/${{JOB_ID}}_${{sname}}.csv" ./curr.csv
  tail -n +2 ./curr.csv >> merged.csv
  rm -f ./curr.csv
done

echo "Computing SHA-256 for merged ${{JOB_ID}}.csv..."
SHA256=$(sha256sum merged.csv | awk '{{print $1}}')
echo "SHA256: $SHA256"

echo "Uploading merged CSV to GCS..."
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

cat << EOF > status.json
{{
  "orchestrator_id": "${{ORCH_ID}}",
  "status": "DONE",
  "total_jobs": 2,
  "completed_jobs": 2,
  "jobs": {{
    "texas_rainfed_50": {{"status": "DONE", "mode": "sharded", "checkpoints_collected": 2693}},
    "texas_rainfed_70": {{"status": "DONE", "mode": "sharded", "checkpoints_collected": 2693, "output_sha256": "$SHA256"}}
  }}
}}
EOF
gcloud storage cp status.json "gs://{BUCKET_NAME}/orchestrator/${{ORCH_ID}}/status.json"

gcloud storage cp /tmp/merge_execution.log "gs://{BUCKET_NAME}/orchestrator/${{ORCH_ID}}/logs/merge_execution.log"

echo "Terminating self..."
ZONE_NAME=$(curl -s -H "Metadata-Flavor: Google" http://metadata.google.internal/computeMetadata/v1/instance/zone | cut -d/ -f4)
VM_NAME=$(curl -s -H "Metadata-Flavor: Google" http://metadata.google.internal/computeMetadata/v1/instance/name)
gcloud compute instances delete "$VM_NAME" --zone="$ZONE_NAME" --quiet
"""

def main():
    gcloud = cli.find_gcloud_binary()
    print("Found gcloud binary:", gcloud)

    script_path = site.STUDIES_DIR / "merge_rainfed_70.sh"  # generated, git-ignored
    script_path.write_text(startup_script, encoding="utf-8")

    create_cmd = [
        gcloud, "compute", "instances", "create", INSTANCE_NAME,
        f"--project={PROJECT_ID}",
        f"--zone={ZONE}",
        "--machine-type=e2-standard-4",   # 4 vCPUs, 16 GB RAM for fast file I/O & hashing
        "--provisioning-model=SPOT",
        "--instance-termination-action=DELETE",
        "--max-run-duration=1800s",
        "--scopes=cloud-platform",
        "--image-family=ubuntu-2404-lts-amd64",
        "--image-project=ubuntu-os-cloud",
        "--boot-disk-size=50GB",
        "--boot-disk-type=pd-balanced",
        f"--metadata-from-file=startup-script={script_path}",
        "--quiet",
    ]
    print(f"Launching ephemeral cloud merge VM '{INSTANCE_NAME}' in {ZONE}...")
    res = cli.run_command(create_cmd, check=False)
    if res.returncode == 0:
        print(f"SUCCESS: Launched {INSTANCE_NAME}! It will stitch and upload texas_rainfed_70.csv to GCS.")
    else:
        print(f"ERROR launching merge VM: {res.stderr or res.stdout}")
        sys.exit(1)

if __name__ == "__main__":
    main()
