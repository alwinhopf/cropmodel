#!/usr/bin/env bash
# Triggered automatically by GCP upon Spot preemption or instance stop
# GCP grants a 30-second window to complete emergency backups before power-off.

METADATA_URL="http://metadata.google.internal/computeMetadata/v1/instance"
HEADER="Metadata-Flavor: Google"

GCS_BUCKET=$(curl -s -H "$HEADER" "$METADATA_URL/attributes/gcs-bucket" || echo "")
RUN_ID=$(curl -s -H "$HEADER" "$METADATA_URL/attributes/run-id" || echo "")
WORK_DIR="/dev/shm/dssat_work"

echo "=== [$(date -u)] PREEMPTION DETECTED: Flushing /dev/shm results to GCS ===" >> /var/log/cropmodel_worker.log

if [ -n "$GCS_BUCKET" ] && [ -n "$RUN_ID" ]; then
    if [ -d "$WORK_DIR/results" ] && [ -n "$(ls -A "$WORK_DIR/results" 2>/dev/null)" ]; then
        echo "Flushing results to ${GCS_BUCKET}/runs/${RUN_ID}/results/" >> /var/log/cropmodel_worker.log
        gcloud storage rsync "$WORK_DIR/results" "${GCS_BUCKET}/runs/${RUN_ID}/results" --quiet || true
    fi

    if [ -f "$WORK_DIR/sweep_execution.log" ]; then
        gcloud storage cp "$WORK_DIR/sweep_execution.log" "${GCS_BUCKET}/runs/${RUN_ID}/logs/preempted_sweep.log" --quiet || true
    fi

    gcloud storage cp /var/log/cropmodel_worker.log "${GCS_BUCKET}/runs/${RUN_ID}/logs/preempted_worker.log" --quiet || true
fi
