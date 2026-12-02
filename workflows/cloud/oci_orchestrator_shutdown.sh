#!/usr/bin/env bash
set -u
export OCI_CLI_AUTH=instance_principal
METADATA=http://169.254.169.254/opc/v2/instance
meta() { curl --fail --max-time 5 -s -H 'Authorization: Bearer Oracle' "$METADATA/$1"; }
comp=$(meta compartmentId)
ns=$(meta metadata/oci-namespace)
bucket=$(meta metadata/oci-bucket)
orch_id=$(meta metadata/orchestrator-id)
orch_short=$(meta metadata/orchestrator-short-id)

if [ -n "$orch_short" ] && [ -n "$comp" ]; then
    oci compute instance list --compartment-id "$comp" --all 2>/dev/null | /usr/bin/python3 -c '
import json, subprocess, sys
prefix = "cmw-" + sys.argv[1] + "-"
try:
    doc = json.load(sys.stdin)
except Exception:
    sys.exit(0)
for inst in doc.get("data", []):
    name = str(inst.get("display-name") or "")
    state = str(inst.get("lifecycle-state") or "").upper()
    ocid = inst.get("id")
    if ocid and name.startswith(prefix) and state not in ("TERMINATED", "TERMINATING"):
        subprocess.run(["oci", "compute", "instance", "terminate", "--instance-id", ocid, "--preserve-boot-volume", "false", "--force"], check=False)
' "$orch_short" || true
fi

if [ -n "$ns" ] && [ -n "$bucket" ] && [ -n "$orch_id" ]; then
    oci os object sync --namespace-name "$ns" --bucket-name "$bucket" \
        --prefix "orchestrator/$orch_id/results/" --src-dir /var/lib/cropmodel_orchestrator/work/outputs --exclude '*.tmp' 2>/dev/null || true
    oci os object put --namespace-name "$ns" --bucket-name "$bucket" \
        --name "orchestrator/$orch_id/logs/orchestrator.log" --file /var/log/cropmodel_orchestrator.log --force 2>/dev/null || true
fi
