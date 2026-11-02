# CropModel cloud execution

The Python controller runs explicit DSSAT workloads on bounded Google Cloud Spot
VMs. Windows, macOS and Linux use the same Python CLI. The Bash and PowerShell
wrappers invoke that CLI.

## Result storage defaults

**Cloud storage of results is disabled by default.** The connected workstation
retrieves checksummed, compressed snapshots over `gcloud compute ssh/scp` every
120 seconds and after completion. Results, diagnostics and checkpoints stay in the
local output directory. No result, log, checkpoint or completion marker is
uploaded to Google Cloud Storage unless `--store-results-in-cloud` is supplied.
Input/code payloads use temporary GCS staging; the guest removes each staged
payload after extraction and the controller attempts cleanup on exit. A hard
controller/guest interruption can leave staging objects; no bucket-wide deletion
or lifecycle change is performed automatically.

Direct collection requires Compute SSH/SCP access, a usable SSH client and GCE
firewall/IAM access. Keep the controller connected. `--no-wait` requires explicit
`--store-results-in-cloud`; detached workers upload results before deleting
themselves. Use the printed GCS run URI to retrieve detached outputs. Opted-in
cloud results remain until the user deletes them.

## Commands

```sh
# Package a general DSSAT study payload (sequence or seasonal experiment)
python workflows/cloud/cloud_runner.py build-payload \
  --output /absolute/path/payload.tar.gz \
  --source-dir /absolute/path/dssat-csm-os \
  --weather-dir /absolute/path/weather \
  --soil-path /absolute/path/SOIL.SOL \
  --spatial-meta /absolute/path/spatial_index.csv \
  --template /absolute/path/EXPERIMENT.MZX \
  --run-mode experiment --treatments 1,2,3

# Submit a single-VM cloud job
python workflows/cloud/cloud_runner.py submit-job \
  --payload /absolute/path/payload.tar.gz \
  --run-cmd "/usr/bin/python3 dssat_worker.py" \
  --project PROJECT_ID --output-dir /absolute/path/results

# Submit a multi-VM sharded cloud job and merge shard outputs
python workflows/cloud/cloud_runner.py submit-sharded \
  --shards 4 --machine-type c2d-highcpu-4 \
  --source-dir /absolute/path/dssat-csm-os \
  --weather-dir /absolute/path/weather \
  --soil-path /absolute/path/SOIL.SOL \
  --spatial-meta /absolute/path/spatial_index.csv \
  --template /absolute/path/EXPERIMENT.MZX \
  --run-mode experiment --treatments 1,2 \
  --project PROJECT_ID --output-dir /absolute/path/results

# Optional cloud result retention
python workflows/cloud/cloud_runner.py submit-job \
  --payload /absolute/path/payload.tar.gz \
  --run-cmd "/usr/bin/python3 dssat_worker.py" \
  --project PROJECT_ID --store-results-in-cloud

# Optional Cloud Orchestrator VM (runs polling, Spot retries, and shard/queue
# coordination inside GCP on a lightweight e2-small VM so the workstation can disconnect)
python workflows/cloud/cloud_runner.py submit-job \
  --payload /absolute/path/payload.tar.gz \
  --run-cmd "/usr/bin/python3 dssat_worker.py" \
  --project PROJECT_ID --output-dir /absolute/path/results \
  --orchestrate-in-cloud --orchestrator-machine-type e2-small

python workflows/cloud/cloud_runner.py submit-orchestrator \
  --queue-spec /absolute/path/queue.json \
  --project PROJECT_ID --output-dir /absolute/path/results

python workflows/cloud/cloud_runner.py orchestrator-status \
  --orchestrator-id ORCH_ID --project PROJECT_ID
python workflows/cloud/cloud_runner.py orchestrator-collect \
  --orchestrator-id ORCH_ID --project PROJECT_ID --output-dir /absolute/path/results

python workflows/cloud/cloud_runner.py smoke-test \
  --source-dir /absolute/path/dssat-source --project PROJECT_ID
python workflows/cloud/cloud_runner.py status --project PROJECT_ID
python workflows/cloud/cloud_runner.py teardown INSTANCE_NAME \
  --project PROJECT_ID --zone europe-west1-b
```

Payloads must contain explicit `dssat_source/` sources with `CMakeLists.txt`.
There is no public-upstream clone fallback. Payloads built with `payload_builder.py`
(or Bioenergy's `cloud_pipeline.py`) contain a `payload_manifest.json` inventory of
SHA-256 hashes, source revisions/dirty status, treatments, grid identity, run mode,
and schema. The guest verifies payload and member hashes, records the compiled
executable hash, compiler and installed system-package versions, and uses the
packaged worker. It never downloads a mutable shared worker object.

`dssat_worker.py` and `payload_builder.py` support three execution modes:
- `sequence` (`Q` mode): multi-year rotation/sequence files (`.SQX`) with configurable
  `sequence_start` and `sequence_end` phase ranges (default `1..6`).
- `experiment` (`B` mode): standard seasonal FileX experiments (`.MZX`, `.WHX`, `.SBX`,
  etc.) or per-point FileX files under `filex/{point}.*X`.
- `tasks`: arbitrary `cropmodel_runtime.RunSpec` ensembles (e.g., calibration sweeps,
  mixed crops, or custom run directories) packaged via `build_tasks_payload()`.

Both shared (`SOIL.SOL`) and per-point (`soil/{point}.SOL`) soil inputs are supported,
and `require_cropland=False` allows general gridded or point simulations that provide
only `point_id`, `lat`, and `lon` without cropland area weighting. Static cultivar/ecotype
and auxiliary files are symlinked into each run directory first (with copy fallback) to
minimize inode and RAM pressure on large sweeps.

Commands are passed through file-backed GCE metadata values, preserving commas
in treatment lists. VM/run names contain UUIDs. Supported GCE machine families
(`c2d`, `c3d`, `n2`, `n2d`, `e2`, `c2` across `highcpu`, `standard`, and `highmem`)
are bounded to 28 vCPUs per VM and 28 total vCPUs across multi-VM shards (up to 7 VMs).
These bounds do not reserve account quota or account for separately launched jobs.
Check project quota and existing instances before combining independent submissions.

## Completion and recovery

The guest reserves half its actual RAM for `/dev/shm`, compiles DSSAT, signals
READY and waits for verified local checkpoints to be restored. The shared
Bioenergy worker uses `cropmodel_runtime` batch writing and parsing. It publishes
one atomic compressed checkpoint per completed point, with all requested
treatments and phases. Failed/nonzero DSSAT exits and malformed/truncated outputs
retain diagnostics and fail the scenario; they never become successful zero
measurements. Missing optional metrics remain null, including `-99` sentinels.
Duration is harvest date minus planting date, with invalid dates left null.

Each treatment executes in a separate process/directory, matching the shared
engine: a combined multi-treatment batch can stop after one sequence. Native
fixed-width `Summary.OUT` archives are optional and preserve original bytes from
an isolated ASCII replay. DSSAT supports CSV or ASCII output; requesting both
requires the additional simulation and its runtime cost. Reports count unique
points, not output rows. Complete scenario reuse
requires matching input/source/treatment/schema fingerprints, expected point IDs,
coverage and output checksums; size-based legacy reuse is disabled. A binary-hash
change invalidates point checkpoints during a retry.

The controller retries actual Spot interruptions up to `--spot-retries` (default
2), restoring snapshots already collected locally. Work since the last successful
snapshot can be lost. Capacity failover is limited to the selected region.
Application errors, transfer errors and controller timeouts return failure.
Deletion runs on all connected controller exit paths and is verified through an
instance listing. The guest also retries self-deletion. Every VM has a separate
GCE maximum lifetime with DELETE termination; this bounds failure cases where
neither the controller nor the guest can finish cleanup. Self-deletion alone is
not a zero-leak guarantee.

## Costs and validation limits

`submit_job(..., weather_on_disk=True, results_on_disk=True, boot_disk_gb=60)`
(or `--weather-on-disk`, `--results-on-disk`, `--boot-disk-gb` on the CLI)
bind-mounts weather inputs and/or checkpoints and results on the temporary boot
disk while preserving the expected `/dev/shm/dssat_work/weather` and
`/dev/shm/dssat_work/results` paths. This supports small-memory workers and large
national/continental sweeps without exhausting `/dev/shm`; the default remains
RAM-backed storage with a 30 GB boot disk. Auto-deleted disks still incur charges
for their allocated lifetime.

Large transfers can use `run_command(..., timeout=SECONDS)` instead of the
default 900-second SDK command limit, and payload uploads automatically scale
their timeout with archive size. Native SSH keeps its default 300-second
command and 600-second copy limits; opt in to larger bounded values with
`CROPMODEL_COMMAND_TIMEOUT_SECONDS` (60–3600) and
`CROPMODEL_TRANSFER_TIMEOUT_SECONDS` (60–7200). `submit_job` accepts
`collection_timeout_seconds` (60–7200, default 600), `checkpoint_interval`
(default 120), `resume_dir`, and `bucket_name`; guest collection and the
server-side deletion deadline both include the collection allowance. These
settings do not enable cloud result storage.

No fixed monthly spend or runtime is guaranteed. Spot rates, setup/build time,
boot disks, external IPs, input staging, operations and network transfers all
contribute. Eight-treatment timings must be measured separately from the earlier
single-treatment runs. GCS free regional storage applies only to selected US
regions, not europe-west1; see
[Google's free-tier documentation](https://docs.cloud.google.com/free/docs/free-cloud-features).
GCE maximum lifetimes follow
[Google's runtime-limit documentation](https://docs.cloud.google.com/compute/docs/instances/limit-vm-runtime).

Offline tests mock cloud calls and exercise transfers, failures, lifecycle
bounds, metadata, checkpoints, schema, null values, raw output and coverage:

```sh
python -m pytest workflows/cloud/tests -q
```

Live SSH/IAM, Spot capacity, Linux compilation and full multi-treatment numerical
parity still require an explicitly launched cloud verification run. Passing
offline tests is not evidence that a cloud job has run.

## R/Python parity note

Cloud provisioning and the Bioenergy cloud worker are shared Python operational
tools, callable from R through the same CLI; there is no independent native R
cloud implementation. The existing mirrored R/Python runtime schema and local
sweep drivers are unchanged. Cloud rows reuse the Python runtime parser and
retain its schema/flux-period identifiers, adding named cloud provenance,
spatial and seasonal fields. They are not a claim of newly validated native
R/Python or Windows/Linux numerical equivalence.

## Interactive Google Colab

`colab_runner.py` is an experimental notebook-driven alternative to the GCE
controller. It uses the same explicit, checksummed payload and worker, compiles
DSSAT inside the runtime and exports a checksummed result archive. It does not
provision a runtime, upload data, or write results to cloud storage by default.
Open `colab_example.ipynb` in Colab, transfer the launcher and the payload to the
runtime, and set the configuration values. Choose a CPU runtime in Colab; actual
CPU allocation, memory, session duration and compute-unit cost vary. Monitor the
session, and download the archive before disconnecting. `/content` is temporary.
A Drive-mounted output path persists results only when explicitly selected; that
choice uploads results to Google Drive. Cloud storage and Drive have their own
charges and access controls. The launcher does not mount Drive automatically.

For recovery, pass a previously exported result archive via `--resume` and
enable periodic background exports via `--checkpoint-interval SECONDS` (default
`120`, e.g., to a mounted Google Drive path) so completed point checkpoints are
persisted while the worker is still running. When `--resume` or `--overwrite-work`
is passed, an existing `--work-dir` is cleaned and re-extracted automatically.
Pass `--install-build-deps` to automatically install `gfortran`, `cmake`, or
`build-essential` via `apt-get` if they are missing from the Colab image. The
worker checks payload fingerprint and compiled binary hash before reuse. The
archive is also exported after the worker exits, including ordinary worker
failures. Keep the session open and stop it after downloading results.
Only use trusted payloads: they contain executable source and Python code. The
full archive SHA-256 must come from a trusted local source.

The Colab launcher is a shared Python operational tool callable from R through
its CLI; it does not change the native R/Python scientific API or output schema.
Live Colab and cross-platform scientific parity have not yet been validated.
