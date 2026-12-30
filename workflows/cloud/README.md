# CropModel cloud execution

The November 7 live follow-up is recorded in
[CLOUD_LIVE_VALIDATION_20261107.md](CLOUD_LIVE_VALIDATION_20261107.md), including
real Ubuntu cloud simulations, MILP/LCA execution, interrupted-worker recovery,
and the outstanding strict Windows/Linux rotation-parity differences.

Each point attempt now uses fresh scratch space. Verified checkpoints are reused;
partial treatment folders left by terminated processes are not. Abandoned scratch
folders remain available for diagnosis and disappear with the ephemeral worker.
Long-lived local workers can remove those folders after confirming no attempt is
running and preserving any needed diagnostics.

If final collection fails verification, the controller does not acknowledge
collection or immediately delete the VM. It reports the instance and local
destination for recovery during the remaining guest collection/server-lifetime
window. Those deadlines still apply: this is not durable retention. Explicit
cloud-result storage is needed for results to survive the worker lifetime.

Generic and smoke-test payloads do not require scenario metadata; malformed
metadata, when present, still fails startup. Numerical acceptance requires
explicit metrics and finite, nonnegative tolerances, and rejects missing or
infinite values in the selected metrics. Select metrics appropriate to the
workload: for example, fallow has no planting date and a seasonal run without
soil-organic output cannot establish SOC agreement.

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

## VM identity and permissions

Orchestrator and job VMs get only the `storage-rw,compute-rw` scopes, because
the controller calls only the Compute and Storage APIs. They previously got
`cloud-platform`, which on the default compute service account (often Editor)
gave any code on the VM project-wide access. For least privilege, create a
dedicated service account (Storage Object Admin on the results bucket, Compute
Instance Admin, Service Account User on itself) and set
`CROPMODEL_VM_SERVICE_ACCOUNT=<name>@<project>.iam.gserviceaccount.com` before
launching. `CROPMODEL_VM_SCOPES` overrides the scopes when a workflow needs
another API.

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
There is no public-upstream clone fallback. `--rust-source-dir /absolute/path/dssat_rewrite_accelerated`
(`smoke-test`, `build-payload` and `submit-sharded`) adds the source of the Rust version of DSSAT.
Workers and Colab then build it with `build_rust.sh`, which downloads a pinned Rust toolchain and
checks its installer, and run it with the data of the Fortran build. It follows DSSAT 4.8.6.7 unless
the run command sets another release, for example `--run-cmd "DSSAT_RELEASE=4.8.6.4 /usr/bin/python3
dssat_worker.py"`; provenance records the value, and checkpoints made with another one are not reused.
Compare both versions on a small run before a large one on a new machine type, such as ARM.
Payloads built with `payload_builder.py`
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

## Oracle Cloud Infrastructure (OCI)

All worker, sharded, orchestrator, workflow, and teardown commands also support
Oracle Cloud Infrastructure via `--provider oci` (`oci_provider.py` and the
`oci_*.sh` guest scripts). When `--provider oci` is selected:

- **Defaults & shape accounting:** Workers default to
  `VM.Standard.E5.Flex:8ocpu-32gb` (sharded default
  `VM.Standard.E5.Flex:2ocpu-16gb`) and orchestrators default to
  `VM.Standard.E5.Flex:1ocpu-8gb` (<= 4 vCPUs coordinator cap). On Flex shapes
  (`E3.Flex`, `E4.Flex`, `E5.Flex`, `VM.Standard3.Flex`, `VM.Optimized3.Flex`,
  `A2.Flex`), `1 OCPU = 2 vCPUs`; on `VM.Standard.A1.Flex`, `1 OCPU = 1 vCPU`.
  All shapes are subject to the shared vCPU/worker quota (`resolve_quota`: 28
  vCPUs / 7 worker VMs by default) and the ETag-checked admission lease
  (`admission/<compartment_hash>.json` in OCI Object Storage via
  `--no-overwrite` / `--if-match --force`).
- **Minimum boot volume:** OCI Linux platform images require at least **50 GB**
  boot volumes (`--boot-disk-gb 50`, default `50` when `--provider oci`).
- **Local SSH transport & result storage:** Result collection uses OpenSSH
  (`ssh` / `scp -O` with `HostKeyAlias=oci.<instance_ocid>`) to `/var/lib/cropmodel`
  as user `ubuntu` (override with `CROPMODEL_SSH_USER`). Like GCP, cloud result
  storage in OCI Object Storage is **off by default** and enabled only with
  `--store-results-in-cloud`. Preemptible instances use
  `--preemptible-instance-config` unless `--on-demand` is passed, and guest
  watchdogs + `--preserve-boot-volume false` self-terminate after completion or
  timeout.

### OCI Prerequisites

1. **Install & configure OCI CLI:** Install `oci` (`oci setup config`) so
   `~/.oci/config` has `user`, `fingerprint`, `tenancy`, `region`, and `key_file`
   (override via `--oci-config` / `--oci-profile` or `OCI_CLI_CONFIG_FILE`).
   Root tenancy OCID is used as the default compartment when `--compartment-id` /
   `--project` / `OCI_COMPARTMENT_ID` are omitted.
2. **SSH keypair:** Ensure a keypair exists at `~/.ssh/id_ed25519` (and `.pub`),
   or pass `--ssh-key-file` / `OCI_SSH_KEY_FILE`.
3. **VCN public subnet:** Create an OCI VCN with an Internet Gateway, route table
   (`0.0.0.0/0` -> IGW), security list allowing inbound TCP 22 (SSH), and a public
   subnet (`--subnet-id` or `OCI_SUBNET_ID`, auto-selected if unambiguous in the
   compartment).
4. **Instance Principal IAM (for self-delete and `--orchestrate-in-cloud`):**
   Create a Dynamic Group matching your compartment instances
   (`Any {instance.compartment.id = 'ocid1.compartment.oc1..YOUR_COMPARTMENT'}`)
   and an IAM Policy granting it `manage instance-family` and
   `manage objects` in that compartment so guests authenticate with
   `OCI_CLI_AUTH=instance_principal`.

```sh
# Check active instances in OCI compartment/tenancy
python workflows/cloud/cloud_runner.py status --provider oci \
  --compartment-id ocid1.tenancy.oc1..YOUR_TENANCY

# Submit a single OCI preemptible worker job (direct SSH/SCP collection by default)
python workflows/cloud/cloud_runner.py submit-job --provider oci \
  --compartment-id ocid1.tenancy.oc1..YOUR_TENANCY \
  --subnet-id ocid1.subnet.oc1..YOUR_SUBNET \
  --machine-type VM.Standard.E5.Flex --ocpus 8 --memory-gb 32 \
  --payload /absolute/path/payload.tar.gz \
  --run-cmd "/usr/bin/python3 dssat_worker.py" \
  --output-dir /absolute/path/results

# Submit a multi-VM sharded job via a detached OCI Cloud Orchestrator VM
python workflows/cloud/cloud_runner.py submit-sharded --provider oci \
  --shards 4 --max-concurrent-vms 4 \
  --machine-type VM.Standard.E5.Flex --ocpus 2 --memory-gb 16 \
  --orchestrate-in-cloud --store-results-in-cloud \
  --source-dir /absolute/path/dssat-csm-os \
  --weather-dir /absolute/path/weather \
  --soil-path /absolute/path/SOIL.SOL \
  --spatial-meta /absolute/path/spatial_index.csv \
  --template /absolute/path/EXPERIMENT.MZX \
  --run-mode experiment --treatments 1,2 \
  --output-dir /absolute/path/results
```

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

## Failed-run diagnostics retention
Scenario metadata `keep_failed_outputs` defaults to true independently of
`save_raw_summaries` and successful-run cleanup. Failure JSON is always retained.
When enabled, failures/<point-or-task>.tar.gz includes the remaining failed run
folder, execution logs, partial outputs and dereferenced inputs; its SHA256 is
recorded in the failure JSON. Successful treatment folders still follow existing
cleanup behavior. The controller retrieves the results tree, including failures,
before VM deletion. Inspect archive_error if diagnostic packaging itself fails.
Bioenergy's multi-cohort submitter exposes --keep-failed-outputs and
--no-keep-failed-outputs. Changing the setting changes payload identity; existing
running jobs keep their original settings. Abrupt VM loss before a result snapshot
cannot guarantee preservation of in-memory diagnostics.

## Shared workflow contract and review fixes (7 November 2026)

`cropmodel-cloud` is an optional installable operational package built from this
folder. The source CLIs and installed entry points use the same implementation:

```sh
python -m pip install ./workflows/cloud
cropmodel-cloud workflow --spec study.json --output-dir /work/new-study
# Explicit execution provisions paid workers:
cropmodel-cloud workflow --spec study.json --output-dir /work/new-study --execute
```

A schema-1 workflow declares `study` (`gridded`, `subfield`, `bioenergy`) and
ordered `stages`. Every stage declares an ID, dependencies, explicit code/input
files and resources (`machine_type`, `memory_mb`, `result_bytes`, `boot_disk_gb`).
Simulation stages use the existing `build_payload` arguments under `build`.
Validation/analysis stages declare an argument-vector `command`, output paths
relative to the results directory, and a container `image` pinned by SHA256.
The image must already contain all required native R/Python packages, solvers,
LCA code dependencies and system libraries. No package installation occurs
inside an analysis container: network access is disabled during execution.
Container images are pulled before work starts, and CPUs, RAM and duration are
bounded. Keep the image's lockfiles and build recipe with the study artifacts.
The orchestration worker does not invent an image or infer an environment.

`study_workflow.make_study_workflow` is the common study adapter interface.
Bioenergy's `cloud_workflow.py` can expand multiple weather/soil/resolution
simulations, then require joint source/season validation before LCA comparison.
Subfield's adapter requires a four-phase rotation, invokes the existing validated
rotation aggregation, then runs the existing MILP. Nonzero validation exits stop
analysis. Nonzero solver/analysis exits stop the workflow. The R study launchers
use this same Python CLI; no separate native R provisioning layer is claimed.
Callers explicitly package application scripts, configuration, management/cost
workbooks and LCA sources under their declared `files` mapping; only these files
and verified dependency artifacts are transferred into the analysis payload.

Stages have content identities derived from declared configuration, code/input
hashes and upstream artifacts. Simulation identity is rebuilt from current source
and input contents, including read-only physical QA, before reuse. Stage records
and output checksums are revalidated. Versioned output directories preserve
previous inputs/results when configuration or code changes. The complete workflow
is marked complete only after all stages pass; worker completion alone is not
scientific-analysis completion.

All new gridded/sequence payloads use `input_acceptance.accept_inputs`, backed by
`cropmodel_data.audit_input_quality`. It never repairs or mutates input files.
The worker admission preflight rejects legacy payloads without acceptance
receipts. Rebuild historical payloads with the canonical builder; do not patch
fingerprints or disable verification. Checkpoint fingerprints and executable
hash checks are mandatory, including Subfield campaign launchers. Shard merges
require a common study identity, identical treatment/phase contracts, disjoint
point partitions and complete row/phase coverage; checksums alone are insufficient.

Detached orchestration requires explicit `store_results_in_cloud=True` for every
job. This is checked before staging/submission. Connected execution continues to
save results locally by default. There is no silent promotion from local-only
to retained cloud results. A completed detached plan publishes an inventory of
all job outputs, checkpoints and provenance before reporting DONE. Collection
must transfer successfully and verify the complete publication inventory before
`cleanup_cloud` can delete cloud objects. Missing, stale or corrupt artifacts
leave cloud results intact. Abrupt VM loss can still lose work since the most
recent durable snapshot; this is not a guarantee against infrastructure loss.

Project-wide admissions are serialized by a generation-checked GCS lease in
`gs://dssat-bioenergy-PROJECT/admission/PROJECT.json`, independently of result
storage. The lease is temporary coordination metadata, not scientific results.
Every cooperating controller inspects active project VMs while holding the lease
through worker creation. Default bounds are 28 total vCPUs (including
coordinators) and seven worker VMs. `CROPMODEL_MAX_CPUS` and
`CROPMODEL_MAX_WORKERS` can lower those bounds. If overriding
`CROPMODEL_ADMISSION_BUCKET`, all controllers for the project must use the same
bucket. Unknown machine profiles or failed inspections deny admission. Expired
leases can be replaced using generation preconditions; no controller deletes
another controller's live lease. Controllers or manual tools that bypass this
protocol cannot be governed by it; provider quota remains an independent gate.

Before worker creation, actual machine RAM is queried and archive expansion plus
result-storage headroom are checked. Simulations default to a conservative
6 KiB per output row allowance across CSV/checkpoint representations; workloads
with larger outputs must explicitly raise `resource_requirements.result_bytes`.
Disk preflight reserves 5 GiB for build/system overhead and additional free-space
headroom. These checks prevent obvious capacity mismatches; measured peak model
RAM and output volume still determine production sizing.

## Release and Linux acceptance boundary

Consumer installations require `cropmodel-cloud` from `workflows/cloud` together
with data/runtime packages from the same published immutable revision. Update
consumer requirements, CI and native install instructions together. CI installs
the cloud package and checks its wheel outside the source tree, including the
modules imported by consumers and all four worker/orchestrator scripts. Preserve
wheel SHA256 values, source manifests and the pinned analysis-image digest for
deployments. Never replace an immutable dependency pin with `main`.

`acceptance_cases.py` prepares fresh, checksummed small payloads for seasonal,
four-phase and six-phase cases without contacting GCP. Copy
`acceptance_cases.example.json` and provide explicit source/data/template paths
and 1–3 point IDs, then run:

```sh
python workflows/cloud/acceptance_cases.py --cases cases.json --output-dir /work/new-acceptance
```

Each case includes baseline and sharded payloads and a checklist. In a separately
authorized Linux/GCE run: execute a baseline, interrupt a sharded worker after a
completed checkpoint is collected, resume without changing scientific identity,
verify the merged completion and publication inventory, and call
`acceptance_cases.compare` with the local CSV, cloud result directory, explicit
metrics and study-approved numerical tolerances. Include yields, biomass,
leaching, SOC, N2O and planting/harvest identities as appropriate. No live cloud,
Docker-image execution or Linux scientific-parity claim follows from offline
mock tests. The local validation report records exactly what was run.
