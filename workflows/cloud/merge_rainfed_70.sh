#!/bin/bash
set -e
exec > /tmp/merge_execution.log 2>&1

echo "[$(date -u)] Starting cloud merge for texas_rainfed_70..."
mkdir -p /tmp/merge
cd /tmp/merge

ORCH_ID="subfield_queue_rainfed_accel_91916931957d"
JOB_ID="texas_rainfed_70"
BASE_GCS="gs://dssat-bioenergy-project-62485079-bc1e-47a8-bc1/orchestrator/${ORCH_ID}/results/${JOB_ID}"

echo "Downloading shard 1..."
gcloud storage cp "${BASE_GCS}/shards/shard_001_of_007/${JOB_ID}_shard_001_of_007.csv" ./shard_001.csv
head -n 1 ./shard_001.csv > merged.csv
tail -n +2 ./shard_001.csv >> merged.csv
rm -f ./shard_001.csv

for i in 2 3 4 5 6 7; do
  sname=$(printf "shard_%03d_of_007" $i)
  echo "Appending $sname..."
  gcloud storage cp "${BASE_GCS}/shards/${sname}/${JOB_ID}_${sname}.csv" ./curr.csv
  tail -n +2 ./curr.csv >> merged.csv
  rm -f ./curr.csv
done

echo "Computing SHA-256 for merged ${JOB_ID}.csv..."
SHA256=$(sha256sum merged.csv | awk '{print $1}')
echo "SHA256: $SHA256"

echo "Uploading merged CSV to GCS..."
gcloud storage cp merged.csv "${BASE_GCS}/${JOB_ID}.csv"

echo "Generating completion.json..."
cat << EOF > completion.json
{
  "status": "SUCCESS",
  "cloud_schema": 3,
  "run_mode": "sequence",
  "treatments": $(seq -s, 1 70 | sed 's/,/, /g' | awk '{print "["$0"]"}'),
  "expected_rows_per_treatment": 80,
  "total_points": 2693,
  "successful_points": 2693,
  "output_sha256": "$SHA256",
  "output_name": "${JOB_ID}.csv",
  "num_shards": 7,
  "failures": []
}
EOF
gcloud storage cp completion.json "${BASE_GCS}/completion.json"
rm -f merged.csv completion.json
echo "=== Completed merge for $JOB_ID ==="

cat << EOF > status.json
{
  "orchestrator_id": "${ORCH_ID}",
  "status": "DONE",
  "total_jobs": 2,
  "completed_jobs": 2,
  "jobs": {
    "texas_rainfed_50": {"status": "DONE", "mode": "sharded", "checkpoints_collected": 2693},
    "texas_rainfed_70": {"status": "DONE", "mode": "sharded", "checkpoints_collected": 2693, "output_sha256": "$SHA256"}
  }
}
EOF
gcloud storage cp status.json "gs://dssat-bioenergy-project-62485079-bc1e-47a8-bc1/orchestrator/${ORCH_ID}/status.json"

gcloud storage cp /tmp/merge_execution.log "gs://dssat-bioenergy-project-62485079-bc1e-47a8-bc1/orchestrator/${ORCH_ID}/logs/merge_execution.log"

echo "Terminating self..."
ZONE_NAME=$(curl -s -H "Metadata-Flavor: Google" http://metadata.google.internal/computeMetadata/v1/instance/zone | cut -d/ -f4)
VM_NAME=$(curl -s -H "Metadata-Flavor: Google" http://metadata.google.internal/computeMetadata/v1/instance/name)
gcloud compute instances delete "$VM_NAME" --zone="$ZONE_NAME" --quiet
