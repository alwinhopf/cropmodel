#!/usr/bin/env bash
set -u
METADATA=http://metadata.google.internal/computeMetadata/v1/instance/attributes
meta() { curl --fail --max-time 5 -s -H 'Metadata-Flavor: Google' "$METADATA/$1"; }
# No cloud result/log upload without explicit opt-in, even on preemption.
if [ "$(meta store-results-in-cloud)" = true ]; then
    bucket=$(meta gcs-bucket)
    run=$(meta run-id)
    gcloud storage rsync /dev/shm/dssat_work/results "$bucket/runs/$run/results" \
        --recursive --exclude='.*[.]tmp$' || true
fi
