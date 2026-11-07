#!/usr/bin/env bash
set -euo pipefail
exec > >(tee -a /var/log/cropmodel_orchestrator.log) 2>&1
export DEBIAN_FRONTEND=noninteractive
export HOME=/root

STATE=/var/lib/cropmodel_orchestrator
WORK_DIR="$STATE/work"
mkdir -p "$STATE" "$WORK_DIR/outputs/logs"

METADATA=http://metadata.google.internal/computeMetadata/v1
get_meta() { curl --fail --retry 3 --max-time 15 -s -H 'Metadata-Flavor: Google' "$METADATA/$1"; }

PROJECT=$(get_meta project/project-id)
INSTANCE_NAME=$(get_meta instance/name)
ZONE=$(basename "$(get_meta instance/zone)")
GCS_BUCKET=$(get_meta instance/attributes/gcs-bucket)
ORCH_ID=$(get_meta instance/attributes/orchestrator-id)
ORCH_SHORT=$(get_meta instance/attributes/orchestrator-short-id)
BUNDLE_TARBALL=$(get_meta instance/attributes/bundle-tarball)
BUNDLE_HASH=$(get_meta instance/attributes/bundle-sha256)
TIMEOUT=$(get_meta instance/attributes/timeout-seconds)

SYNC_PID=''

write_local_status() {
    printf '{"orchestrator_id":"%s","instance_name":"%s","status":"%s","exit_code":%s}\n' \
        "$ORCH_ID" "$INSTANCE_NAME" "$1" "$2" > "$STATE/status.json.tmp"
    mv "$STATE/status.json.tmp" "$STATE/status.json"
}

cleanup_child_workers() {
    if [ -n "$ORCH_SHORT" ]; then
        gcloud compute instances list --project="$PROJECT" \
            --filter="name~'^cmw-${ORCH_SHORT}-'" \
            --format="value(name,zone)" 2>/dev/null | while read -r wname wzone; do
            if [ -n "$wname" ] && [ -n "$wzone" ]; then
                gcloud compute instances delete "$wname" --project="$PROJECT" --zone="$wzone" --quiet 2>/dev/null || true
            fi
        done
    fi
}

self_delete() {
    for attempt in 1 2 3; do
        if gcloud compute instances delete "$INSTANCE_NAME" --project="$PROJECT" --zone="$ZONE" --quiet; then return; fi
        sleep 5
    done
    while sleep 30; do
        gcloud compute instances delete "$INSTANCE_NAME" --project="$PROJECT" --zone="$ZONE" --quiet && return
    done
}

finish() {
    code=$?
    trap - EXIT
    set +e
    if [ -n "$SYNC_PID" ]; then kill "$SYNC_PID" 2>/dev/null || true; fi
    cleanup_child_workers
    mkdir -p "$WORK_DIR/outputs/logs"
    cp /var/log/cropmodel_orchestrator.log "$WORK_DIR/outputs/logs/orchestrator.log" 2>/dev/null || true
    gcloud storage rsync "$WORK_DIR/outputs" "$GCS_BUCKET/orchestrator/$ORCH_ID/results" \
        --recursive --exclude='.*[.]tmp$' || code=3
    gcloud storage cp /var/log/cropmodel_orchestrator.log \
        "$GCS_BUCKET/orchestrator/$ORCH_ID/logs/orchestrator.log" || code=3
    status=DONE
    [ "$code" -eq 0 ] || status=ERROR
    if [ ! -f "$STATE/plan_started" ] || [ "$code" -ne 0 ]; then
        write_local_status "$status" "$code"
        gcloud storage cp "$STATE/status.json" "$GCS_BUCKET/orchestrator/$ORCH_ID/status.json" 2>/dev/null || true
    fi
    printf '{"orchestrator_id":"%s","status":"%s","exit_code":%s}\n' "$ORCH_ID" "$status" "$code" > "$STATE/done.json"
    gcloud storage cp "$STATE/done.json" "$GCS_BUCKET/orchestrator/$ORCH_ID/DONE" 2>/dev/null || true
    gcloud storage rm "$GCS_BUCKET/orchestrator/$ORCH_ID/staging/$BUNDLE_TARBALL" 2>/dev/null || true
    self_delete
}
trap finish EXIT

write_local_status BOOTING 0

if ! command -v ssh >/dev/null 2>&1 || ! command -v python3 >/dev/null 2>&1 || ! command -v rsync >/dev/null 2>&1; then
    apt-get update -qq
    apt-get install -y -qq python3 openssh-client rsync curl jq
fi

mkdir -p /root/.ssh
chmod 700 /root/.ssh
if [ ! -f /root/.ssh/google_compute_engine ]; then
    ssh-keygen -t ed25519 -f /root/.ssh/google_compute_engine -N "" -C cropmodel -q
fi
export CROPMODEL_NATIVE_SSH=1
export CROPMODEL_SSH_USER=cropmodel
export CROPMODEL_INTERNAL_IP=1

cd "$WORK_DIR"
gcloud storage cp "$GCS_BUCKET/orchestrator/$ORCH_ID/staging/$BUNDLE_TARBALL" /tmp/cropmodel-orch-bundle.tar.gz
printf '%s  %s\n' "$BUNDLE_HASH" /tmp/cropmodel-orch-bundle.tar.gz | sha256sum --check
tar -xzf /tmp/cropmodel-orch-bundle.tar.gz -C "$WORK_DIR" --no-same-owner
chown -R root:root "$WORK_DIR"
rm -f /tmp/cropmodel-orch-bundle.tar.gz

mkdir -p "$WORK_DIR/outputs"
if gcloud storage ls "$GCS_BUCKET/orchestrator/$ORCH_ID/results" >/dev/null 2>&1; then
    gcloud storage rsync "$GCS_BUCKET/orchestrator/$ORCH_ID/results" "$WORK_DIR/outputs" --recursive 2>/dev/null || true
fi

(
    while sleep 45; do
        gcloud storage rsync "$WORK_DIR/outputs" "$GCS_BUCKET/orchestrator/$ORCH_ID/results" \
            --recursive --exclude='.*[.]tmp$' 2>/dev/null || true
        gcloud storage cp /var/log/cropmodel_orchestrator.log \
            "$GCS_BUCKET/orchestrator/$ORCH_ID/logs/orchestrator.log" 2>/dev/null || true
    done
) &
SYNC_PID=$!

touch "$STATE/plan_started"
/usr/bin/timeout --signal=TERM --kill-after=30 "$TIMEOUT" \
    /usr/bin/python3 "$WORK_DIR/orchestrator.py" _execute-plan "$WORK_DIR/orchestrator_plan.json"
touch "$STATE/plan_completed"
