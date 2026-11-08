# Cloud workflow implementation and validation — 7 November 2026

Scope: shared cloud reliability and workflow integration, Subfield campaign
handoff/reuse, and Bioenergy comparison staging. Existing user changes and
historical outputs were preserved. No live cloud operations were authorized or
performed; no commits or pushes were made.

Implemented:

- Single-job result selection is scoped to its verified completion; mixed queues
  cannot inherit the previous shard CSV.
- Failed or incomplete collection cannot delete cloud results. A complete
  publication inventory covers all jobs and artifacts before cleanup is allowed.
- Publication failures propagate to ERROR; detached cloud retention is explicitly
  required before staging. Connected local-only execution remains the default.
- Shard acceptance checks identity, point partitions, exact treatment/run counts,
  phase coverage, schemas, row status and checksums before publication.
- Fingerprint/executable bypasses are rejected in builders and ignored by the
  worker. Subfield reuse binds current sources, raw input hashes, configuration,
  management metadata and expected domain. New identities use new directories.
- All canonical physical-input packaging uses the same read-only acceptance
  policy. Legacy custom payloads lacking acceptance receipts fail preflight.
- Project admissions use generation-checked coordination leases, observed active
  CPU counts and configurable lower budgets. Memory/storage preflight uses actual
  machine RAM and declared output needs, with bounded model/controller lifetimes.
- An installable cloud wheel exposes dependency-ordered workflows. Study adapters
  preserve scientific algorithms in consumer applications. Pinned container
  images supply analysis environments; failed scientific validation blocks MILP
  or LCA/comparison. Native R launchers invoke the same operational contract.
- Offline acceptance preparation covers seasonal, four-phase and six-phase
  workloads, sharding, recovery checklists and numerical comparison utilities.

Validation results are recorded below after the final checks. Clean-wheel checks
use a temporary source tree containing only declared core modules and packaged
shell assets, import the installed artifact outside the checkout, and exercise
both R launchers. Wheel hashes are saved locally under the ignored
`.cloud-review-wheels/verification.json` folder. Published consumer Git pins remain
unchanged until an immutable reviewed release exists.

Live Linux/GCE IAM, Spot preemption, the selected container images and scientific
Windows/Linux agreement require separately authorized runs with explicit local
input data and study-approved tolerances. Offline mocks establish software
contracts, not completion of those live acceptance cases.

## Completed local checks

| Check | Result |
|---|---|
| Shared cloud suite | 109 passed |
| Final workflow/analysis regression subset after Path-input normalization | 20 passed |
| Workflows offline gate (including its collected cloud tests) | 190 passed, 5 skipped |
| Runtime offline gate | 115 passed, 2 skipped |
| Gridded offline gate | 47 passed, 14 integration/slow tests deselected |
| Bioenergy full Python/native-integration suite | 233 passed, 1 skipped |
| Subfield full Python/native-integration suite | 179 passed, 1 skipped |
| Native R economics/golden checks | Passed; all 1,400 rows agree |
| Clean cloud wheel + isolated installed CLI + both R launchers | Passed |

The first parallel Subfield suite encountered the unchanged 90-second native R
four-scenario integration timeout under concurrent test load. The exact failing
test passed alone in 51.71 seconds; the full suite then passed in 148.27 seconds
with numerical thread counts bounded to one. The test timeout and assertions
were not weakened. No failures remain in the completed checks above. Skipped
optional/native/live cases are distinct from passed tests.

The shared workflow driver remains connected while its dependent stages execute;
it may run on the workstation or a suitably provisioned controller host. Detached
single/sharded queues remain available with explicit result retention. Automatic
provisioning of a fully detached scientific DAG controller is not claimed here.
The old Subfield analysis launcher now delegates to the declared workflow and
requires explicit execution; its historical SQL startup text remains reference
material rather than an automatically launched, unbounded VM.
