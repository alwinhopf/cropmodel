#!/usr/bin/env bash
set -euo pipefail
exec > >(tee -a /var/log/cropmodel_worker.log) 2>&1
export DEBIAN_FRONTEND=noninteractive
STATE=/var/lib/cropmodel
WORK_DIR=/dev/shm/dssat_work
mkdir -p "$STATE"
sed -i 's/#\?RemoveIPC=.*/RemoveIPC=no/' /etc/systemd/logind.conf 2>/dev/null || true
systemctl reload systemd-logind 2>/dev/null || true
METADATA=http://metadata.google.internal/computeMetadata/v1
get_meta() { curl --fail --retry 3 --max-time 15 -s -H 'Metadata-Flavor: Google' "$METADATA/$1"; }
PROJECT=$(get_meta project/project-id)
INSTANCE_NAME=$(get_meta instance/name)
ZONE=$(basename "$(get_meta instance/zone)")
GCS_BUCKET=$(get_meta instance/attributes/gcs-bucket)
RUN_ID=$(get_meta instance/attributes/run-id)
STORE_RESULTS=$(get_meta instance/attributes/store-results-in-cloud)
WAIT_CONTROLLER=$(get_meta instance/attributes/wait-for-controller)
COLLECTION_TIMEOUT=$(get_meta instance/attributes/collection-timeout-seconds || echo 600)
[[ "$COLLECTION_TIMEOUT" =~ ^[0-9]+$ ]] && [ "$COLLECTION_TIMEOUT" -ge 60 ] && [ "$COLLECTION_TIMEOUT" -le 7200 ]
TIMEOUT=$(get_meta instance/attributes/timeout-seconds)
INPUT_TARBALL=$(get_meta instance/attributes/input-tarball)
PAYLOAD_HASH=$(get_meta instance/attributes/payload-sha256)
RUN_CMD=$(get_meta instance/attributes/run-cmd)
SYNC_PID=''
write_status() {
    printf '{"status":"%s","exit_code":%s}\n' "$1" "$2" > "$STATE/status.json.tmp"
    mv "$STATE/status.json.tmp" "$STATE/status.json"
}
self_delete() {
    for attempt in 1 2 3; do
        if gcloud compute instances delete "$INSTANCE_NAME" --project="$PROJECT" --zone="$ZONE" --quiet; then return; fi
        sleep 5
    done
    # Do not stop the guest: stopping can clear the GCE termination timestamp
    # and leave its disk allocated. Stay running until server-side DELETE while
    # continuing to retry deletion (the deadline independently bounds this loop).
    while sleep 30; do
        gcloud compute instances delete "$INSTANCE_NAME" --project="$PROJECT" --zone="$ZONE" --quiet && return
    done
}
finish() {
    code=$?
    trap - EXIT
    set +e
    if [ -n "$SYNC_PID" ]; then kill "$SYNC_PID" 2>/dev/null || true; fi
    mkdir -p "$WORK_DIR/results/logs"
    cp /var/log/cropmodel_worker.log "$WORK_DIR/results/logs/worker.log" || true
    if [ "$STORE_RESULTS" = true ]; then
        if ! gcloud storage rsync "$WORK_DIR/results" "$GCS_BUCKET/runs/$RUN_ID/results" --recursive; then
            code=3
        fi
    fi
    if [ "$STORE_RESULTS" = true ]; then
        status=DONE
        [ "$code" -eq 0 ] || status=ERROR
        printf '{"status":"%s","exit_code":%s}\n' "$status" "$code" > "$STATE/cloud-done.json"
        gcloud storage cp "$STATE/cloud-done.json" "$GCS_BUCKET/runs/$RUN_ID/DONE" || code=3
    fi
    if [ "$code" -eq 0 ]; then write_status DONE 0; else write_status ERROR "$code"; fi
    if [ "$WAIT_CONTROLLER" = true ]; then
        # Give the controller time to collect even failed-job diagnostics.
        for ((i=0; i<COLLECTION_TIMEOUT; i+=5)); do [ -f "$STATE/COLLECTED" ] && break; sleep 5; done
    fi
    gcloud storage rm "$GCS_BUCKET/staging/$INPUT_TARBALL" 2>/dev/null || true
    self_delete
}
trap finish EXIT
write_status BOOTING 0
# tmpfs capacity follows physical RAM; reserve half for parser/process memory.
RAM_KB=$(awk '/MemTotal/{print $2}' /proc/meminfo)
SHM_MB=$((RAM_KB / 1024 / 2))
mount -o "remount,size=${SHM_MB}M" /dev/shm
mkdir -p "$WORK_DIR/results"
WEATHER_ON_DISK=$(get_meta instance/attributes/weather-on-disk || echo false)
if [ "$WEATHER_ON_DISK" = true ]; then
    # Large point-weather collections need not occupy half of a small VM's RAM.
    mkdir -p "$STATE/weather" "$WORK_DIR/weather"
    mount --bind "$STATE/weather" "$WORK_DIR/weather"
elif [ "$WEATHER_ON_DISK" != false ]; then
    exit 2
fi
RESULTS_ON_DISK=$(get_meta instance/attributes/results-on-disk || echo false)
if [ "$RESULTS_ON_DISK" = true ]; then
    # Keep large checkpoint and consolidated CSV outputs on boot disk rather than tmpfs.
    mkdir -p "$STATE/results" "$WORK_DIR/results"
    mount --bind "$STATE/results" "$WORK_DIR/results"
elif [ "$RESULTS_ON_DISK" != false ]; then
    exit 2
fi
get_meta instance/attributes/cloud-io > "$WORK_DIR/cloud_io.py"
cp "$WORK_DIR/cloud_io.py" "$STATE/cloud_io.py"
chmod 755 "$WORK_DIR/cloud_io.py" "$STATE/cloud_io.py"
apt-get update -qq
apt-get install -y -qq build-essential gfortran cmake rsync curl jq \
    python3 python3-pandas python3-numpy python3-geopandas python3-shapely python3-yaml
cd "$WORK_DIR"
gcloud storage cp "$GCS_BUCKET/staging/$INPUT_TARBALL" /tmp/cropmodel-payload.tar.gz
printf '%s  %s\n' "$PAYLOAD_HASH" /tmp/cropmodel-payload.tar.gz | sha256sum --check
# No mutable shared worker download or unpinned upstream source fallback.
tar -xzf /tmp/cropmodel-payload.tar.gz -C "$WORK_DIR" --no-same-owner
chown -R root:root "$WORK_DIR"
rm /tmp/cropmodel-payload.tar.gz
gcloud storage rm "$GCS_BUCKET/staging/$INPUT_TARBALL"
if [ -f "$WORK_DIR/payload_manifest.json" ]; then
    /usr/bin/python3 - <<'VERIFY'
import json
from pathlib import Path
from cloud_io import sha256_file
manifest = json.loads(Path('payload_manifest.json').read_text())
for name, digest in manifest['files'].items():
    if sha256_file(name) != digest:
        raise SystemExit('Payload fingerprint mismatch: ' + name)
VERIFY
fi
MODE=$(/usr/bin/python3 -c 'from cloud_io import workload_mode; print(workload_mode("."))')
if [ "$MODE" = analysis ]; then
    apt-get install -y -qq docker.io
    IMAGE=$(/usr/bin/python3 -c 'import json;print(json.load(open("analysis.json"))["image"])')
    docker pull "$IMAGE"
else
    [ -f "$WORK_DIR/dssat_source/CMakeLists.txt" ]
mv "$WORK_DIR/dssat_source" /tmp/dssat_source
cmake -S /tmp/dssat_source -B /tmp/cropmodel-build \
    -DCMAKE_INSTALL_PREFIX=/opt/dssat -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=OFF \
    -DCMAKE_Fortran_FLAGS_RELEASE="-O3 -funroll-loops -finline-functions"
cmake --build /tmp/cropmodel-build --parallel "$(nproc)" --target install
rm -rf /tmp/dssat_source /tmp/cropmodel-build
DSSAT_CSM=$(find /opt/dssat -name 'dscsm*' -type f -executable | head -n 1)
[ -n "$DSSAT_CSM" ]
if [ -f "$WORK_DIR/rust_source/Cargo.toml" ]; then
    # Run the Rust version instead, with the data files of the DSSAT source built above.
    mv "$WORK_DIR/rust_source" /tmp/rust_source
    DSSAT_CSM=$(bash "$WORK_DIR/build_rust.sh" /tmp/rust_source /opt/dssat-rust)
    export DSSAT_ROOT=/opt/dssat
    rm -rf /tmp/rust_source
fi
export DSSAT_CSM
for file in /opt/dssat/DSSATPRO.*48; do [ ! -f "$file" ] || cp "$file" "$WORK_DIR/"; done
if [ -d /opt/dssat/Genotype ]; then
    cp -n /opt/dssat/Genotype/* "$WORK_DIR/" 2>/dev/null || true
fi
if [ -d /opt/dssat/StandardData ]; then
    cp -n /opt/dssat/StandardData/* "$WORK_DIR/" 2>/dev/null || true
fi
dpkg-query -W > "$WORK_DIR/results/system_packages.txt"
gfortran --version > "$WORK_DIR/results/compiler.txt"
[ ! -f /opt/dssat-rust/rustc.txt ] || cat /opt/dssat-rust/rustc.txt >> "$WORK_DIR/results/compiler.txt"
sha256sum "$DSSAT_CSM" > "$WORK_DIR/results/binary.sha256"
fi
if [ "$WAIT_CONTROLLER" = true ]; then
    write_status READY 0
    # Restoring a large checkpoint archive can exceed the old ten-minute wait.
    # Use the same bounded transfer allowance as final collection.
    for ((i=0; i<COLLECTION_TIMEOUT; i+=5)); do [ -f "$STATE/START" ] && break; sleep 5; done
    [ -f "$STATE/START" ]
fi
# Cloud checkpointing is strictly opt-in, including shutdown/error paths.
if [ "$STORE_RESULTS" = true ]; then
    (
        while sleep 120; do
            gcloud storage rsync "$WORK_DIR/results" "$GCS_BUCKET/runs/$RUN_ID/results" \
                --recursive --exclude='.*[.]tmp$' || true
        done
    ) &
    SYNC_PID=$!
fi
write_status RUNNING 0
if [ "$RUN_CMD" = smoke-test ]; then
    "$DSSAT_CSM" B DSSBatch.V48
    [ -s Summary.OUT ] || [ -s summary.csv ]
    cp Summary.OUT "$WORK_DIR/results/" 2>/dev/null || true
    cp summary.csv "$WORK_DIR/results/" 2>/dev/null || true
else
    # Trusted explicit run command; timeout and server lifetime also bound hangs.
    /usr/bin/timeout --signal=TERM --kill-after=30 "$TIMEOUT" /bin/bash -c "$RUN_CMD"
fi
