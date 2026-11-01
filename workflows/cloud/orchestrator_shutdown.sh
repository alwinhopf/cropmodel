#!/usr/bin/env bash
set -u
METADATA=http://metadata.google.internal/computeMetadata/v1
meta() { curl --fail --max-time 5 -s -H 'Metadata-Flavor: Google' "$METADATA/$1"; }
project=$(meta project/project-id)
bucket=$(meta instance/attributes/gcs-bucket)
orch_id=$(meta instance/attributes/orchestrator-id)
orch_short=$(meta instance/attributes/orchestrator-short-id)

if [ -n "$orch_short" ] && [ -n "$project" ]; then
    gcloud compute instances list --project="$project" \
        --filter="name~'^cmw-${orch_short}-'" \
        --format="value(name,zone)" 2>/dev/null | while read -r wname wzone; do
        if [ -n "$wname" ] && [ -n "$wzone" ]; then
            gcloud compute instances delete "$wname" --project="$project" --zone="$wzone" --quiet 2>/dev/null || true
        fi
    done
fi

if [ -n "$bucket" ] && [ -n "$orch_id" ]; then
    gcloud storage rsync /var/lib/cropmodel_orchestrator/work/outputs \
        "$bucket/orchestrator/$orch_id/results" \
        --recursive --exclude='.*[.]tmp$' 2>/dev/null || true
    gcloud storage cp /var/log/cropmodel_orchestrator.log \
        "$bucket/orchestrator/$orch_id/logs/orchestrator.log" 2>/dev/null || true
fi
