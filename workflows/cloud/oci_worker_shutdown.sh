#!/usr/bin/env bash
set -u
export OCI_CLI_AUTH=instance_principal
METADATA=http://169.254.169.254/opc/v2/instance/metadata
meta() { curl --fail --max-time 5 -s -H 'Authorization: Bearer Oracle' "$METADATA/$1"; }
# No cloud result/log upload without explicit opt-in, even on preemption.
if [ "$(meta store-results-in-cloud)" = true ]; then
    ns=$(meta oci-namespace)
    bucket=$(meta oci-bucket)
    run=$(meta run-id)
    oci os object sync --namespace-name "$ns" --bucket-name "$bucket" \
        --prefix "runs/$run/results/" --src-dir /dev/shm/dssat_work/results --exclude '*.tmp' || true
fi
