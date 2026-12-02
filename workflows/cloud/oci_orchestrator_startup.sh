#!/usr/bin/env bash
set -euo pipefail
exec > >(tee -a /var/log/cropmodel_orchestrator.log) 2>&1
export DEBIAN_FRONTEND=noninteractive
export OCI_CLI_AUTH=instance_principal
export HOME="${HOME:-/root}"
export PATH="$HOME/bin:$HOME/.local/bin:/usr/local/bin:${PATH:-/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin}"

STATE=/var/lib/cropmodel_orchestrator
WORK_DIR="$STATE/work"
mkdir -p "$STATE" "$WORK_DIR/outputs/logs"

METADATA=http://169.254.169.254/opc/v2/instance
get_meta() { curl --fail --retry 3 --max-time 15 -s -H 'Authorization: Bearer Oracle' "$METADATA/$1"; }

INSTANCE_OCID=$(get_meta id)
COMPARTMENT_ID=$(get_meta compartmentId)
OCI_NS=$(get_meta metadata/oci-namespace)
OCI_BUCKET=$(get_meta metadata/oci-bucket)
ORCH_ID=$(get_meta metadata/orchestrator-id)
ORCH_SHORT=$(get_meta metadata/orchestrator-short-id)
BUNDLE_OBJECT=$(get_meta metadata/bundle-object)
BUNDLE_HASH=$(get_meta metadata/bundle-sha256)
TIMEOUT=$(get_meta metadata/timeout-seconds)
[[ "$TIMEOUT" =~ ^[0-9]+$ ]] && [ "$TIMEOUT" -ge 60 ] && [ "$TIMEOUT" -le 604800 ]

SYNC_PID=''
WATCHDOG_PID=''

write_local_status() {
    printf '{"orchestrator_id":"%s","instance_id":"%s","status":"%s","exit_code":%s}\n' \
        "$ORCH_ID" "$INSTANCE_OCID" "$1" "$2" > "$STATE/status.json.tmp"
    mv "$STATE/status.json.tmp" "$STATE/status.json"
}

cleanup_child_workers() {
    if [ -n "$ORCH_SHORT" ] && [ -n "$COMPARTMENT_ID" ]; then
        oci compute instance list --compartment-id "$COMPARTMENT_ID" --all 2>/dev/null | /usr/bin/python3 -c '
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
' "$ORCH_SHORT" || true
    fi
}

self_delete() {
    for attempt in 1 2 3; do
        if oci compute instance terminate --instance-id "$INSTANCE_OCID" --preserve-boot-volume false --force; then return; fi
        sleep 5
    done
    while sleep 30; do
        oci compute instance terminate --instance-id "$INSTANCE_OCID" --preserve-boot-volume false --force && return
    done
}

finish() {
    code=$?
    trap - EXIT
    set +e
    if [ -n "$WATCHDOG_PID" ]; then kill "$WATCHDOG_PID" 2>/dev/null || true; fi
    if [ -n "$SYNC_PID" ]; then kill "$SYNC_PID" 2>/dev/null || true; fi
    cleanup_child_workers
    mkdir -p "$WORK_DIR/outputs/logs"
    cp /var/log/cropmodel_orchestrator.log "$WORK_DIR/outputs/logs/orchestrator.log" 2>/dev/null || true
    oci os object sync --namespace-name "$OCI_NS" --bucket-name "$OCI_BUCKET" \
        --prefix "orchestrator/$ORCH_ID/results/" --src-dir "$WORK_DIR/outputs" --exclude '*.tmp' || code=3
    oci os object put --namespace-name "$OCI_NS" --bucket-name "$OCI_BUCKET" \
        --name "orchestrator/$ORCH_ID/logs/orchestrator.log" --file /var/log/cropmodel_orchestrator.log --force || code=3
    status=DONE
    [ "$code" -eq 0 ] || status=ERROR
    if [ ! -f "$STATE/plan_started" ] || [ "$code" -ne 0 ]; then
        write_local_status "$status" "$code"
        oci os object put --namespace-name "$OCI_NS" --bucket-name "$OCI_BUCKET" \
            --name "orchestrator/$ORCH_ID/status.json" --file "$STATE/status.json" --force 2>/dev/null || true
    fi
    printf '{"orchestrator_id":"%s","status":"%s","exit_code":%s}\n' "$ORCH_ID" "$status" "$code" > "$STATE/done.json"
    oci os object put --namespace-name "$OCI_NS" --bucket-name "$OCI_BUCKET" \
        --name "orchestrator/$ORCH_ID/DONE" --file "$STATE/done.json" --force 2>/dev/null || true
    oci os object delete --namespace-name "$OCI_NS" --bucket-name "$OCI_BUCKET" \
        --name "$BUNDLE_OBJECT" --force 2>/dev/null || true
    self_delete
}
trap finish EXIT
trap 'exit 143' TERM INT

MAX_WALL=$((TIMEOUT + 900))
(
    sleep "$MAX_WALL"
    echo "OCI orchestrator watchdog exceeded (${MAX_WALL}s); self-terminating"
    self_delete
) &
WATCHDOG_PID=$!

write_local_status BOOTING 0

apt-get update -qq
apt-get install -y -qq python3 python3-pip python3-venv openssh-client rsync curl jq
if ! command -v oci >/dev/null 2>&1; then
    python3 -m venv /opt/oci-cli
    /opt/oci-cli/bin/pip install --no-cache-dir -q oci-cli
    ln -sf /opt/oci-cli/bin/oci /usr/local/bin/oci
fi

mkdir -p /root/.ssh
chmod 700 /root/.ssh
if [ ! -f /root/.ssh/id_ed25519 ]; then
    ssh-keygen -t ed25519 -f /root/.ssh/id_ed25519 -N "" -C cropmodel -q
fi
export OCI_SSH_KEY_FILE=/root/.ssh/id_ed25519
export CROPMODEL_SSH_USER=ubuntu
export CROPMODEL_INTERNAL_IP=1

cd "$WORK_DIR"
oci os object get --namespace-name "$OCI_NS" --bucket-name "$OCI_BUCKET" \
    --name "$BUNDLE_OBJECT" --file /tmp/cropmodel-orch-bundle.tar.gz
printf '%s  %s\n' "$BUNDLE_HASH" /tmp/cropmodel-orch-bundle.tar.gz | sha256sum --check
tar -xzf /tmp/cropmodel-orch-bundle.tar.gz -C "$WORK_DIR" --no-same-owner
chown -R root:root "$WORK_DIR"
rm -f /tmp/cropmodel-orch-bundle.tar.gz

mkdir -p "$WORK_DIR/outputs"
oci os object sync --namespace-name "$OCI_NS" --bucket-name "$OCI_BUCKET" \
    --prefix "orchestrator/$ORCH_ID/results/" --dest-dir "$WORK_DIR/outputs" 2>/dev/null || true

(
    while sleep 45; do
        oci os object sync --namespace-name "$OCI_NS" --bucket-name "$OCI_BUCKET" \
            --prefix "orchestrator/$ORCH_ID/results/" --src-dir "$WORK_DIR/outputs" --exclude '*.tmp' 2>/dev/null || true
        oci os object put --namespace-name "$OCI_NS" --bucket-name "$OCI_BUCKET" \
            --name "orchestrator/$ORCH_ID/logs/orchestrator.log" --file /var/log/cropmodel_orchestrator.log --force 2>/dev/null || true
    done
) &
SYNC_PID=$!

touch "$STATE/plan_started"
/usr/bin/timeout --signal=TERM --kill-after=30 "$TIMEOUT" \
    /usr/bin/python3 "$WORK_DIR/orchestrator.py" _execute-plan "$WORK_DIR/orchestrator_plan.json"
touch "$STATE/plan_completed"
