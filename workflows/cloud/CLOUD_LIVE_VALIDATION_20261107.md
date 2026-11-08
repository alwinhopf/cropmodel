# Live follow-up — 7 November 2026

The user authorized real cloud runs and subsequently one additional 2-vCPU
validation VM. Existing study jobs, inputs and historical results were preserved.
No commits or pushes were made. Generated evidence is under the ignored
`cropmodel/.cloud-review-live-20261107/` directory.

## Bugs found and fixed

1. Guest startup required `scenario_meta.json` even for the supported generic
   smoke payload. Generic payloads now retain their model startup path; malformed
   supplied metadata still fails.
2. Numerical acceptance could report matching NaN/infinity values as agreement.
   Selected metrics must now be finite, and tolerances finite/nonnegative.
3. Bioenergy's dependent validation attempted source matching on unplanted
   fallow, failing with `Missing matching keys` on real six-phase output. It now
   verifies the entire completed rotation, then matches `BC` for the explicitly
   selected treatment. Missing declared source combinations still fail. The R
   workflow launcher delegates to this same Python implementation.
4. Killing a real Linux worker during a treatment left a directory that caused
   restart to fail with `File exists`. Attempts now use unique scratch directories
   and consume only verified checkpoints. The identical interruption test then
   passed, and recovered scientific output matched uninterrupted Linux output.
5. Direct final-download failure still caused immediate VM deletion. That path
   now neither acknowledges collection nor deletes the guest immediately; the
   remaining bounded collection/lifetime window remains available for recovery.
   Durable retention still requires explicit cloud-result storage opt-in.
6. Subfield's campaign launcher only referenced a historical source checkout
   absent on this machine. It now accepts `--source-dir`, validates it before
   preparing/submitting work, and never silently substitutes another model.
7. Subfield's storage opt-in reached detached orchestration but was ignored for
   connected single/sharded runs. It is now propagated through both paths; tests
   exercise enabled and disabled storage for each.

## Actual model and application execution

Google Cloud Shell ran Ubuntu 24.04.5 and compiled the supplied DSSAT source
snapshot using GNU Fortran 13.3.0 and the production Release flags. The source,
worker and inputs are hashed in the payload manifests. No public source clone
or scientific input substitution was used during execution.

| Workload | Treatments | Rows | Result |
|---|---|---:|---|
| Seasonal | 1 | 1 | Linux and Windows completed |
| Four-phase | 7, 21 | 160 | Linux and Windows completed |
| Six-phase | 2, 4 | 156 | Linux and Windows completed |
| Six-phase, NASA POWER/SSURGO | 2, 4 | 156 | Linux completed; matched with DAYMET |
| Six-phase interrupted with SIGTERM, then restarted | 2, 4 | 156 | Passed after recovery fix |

These are small software acceptance cases at cached DAYMET/SSURGO point
`00024891`, not complete regional campaigns or an Iowa agronomic validation.
The seasonal experiment adapts the fixture's point identifier in a separate
generated template; original templates and fixed-width caches remain unchanged.
All payloads used for these canonical worker runs passed the physical input gate.
Native-summary replays and all expected phase/treatment rows were checked.

Real Linux applications also completed:

- Bioenergy completion/source validation and `compare_model_inputs.py` with
  actual LCA, selecting treatment 4. Both declared regional/point outputs exist.
  A second run compares real DAYMET and NASA POWER results: 13 matched carinata
  seasons per source, 26 accepted observations, and two regional/point rows.
- Subfield completion/calendar/domain validation, aggregation of 160 raw rows,
  and `run_cover_crop_milp.py` using real HiGHS 1.11.0. `analysis.json` reports
  complete and the market comparison table was produced. The small accepted
  domain used the supplied Texas rainfed economic workbook and treatments 7/21.
- The actual Docker analysis worker ran with CPU/memory limits and network
  disabled, using immutable image
  `python@sha256:65bd3d9f1d7fa268dd1909973ba7eb4bdf41f6dcf2cfbe76ba9528b170f3fd79`.
  Output checksums passed; an independent container that omitted its declared
  output was rejected without a completion marker. This container check used a
  standard-library calculation over the real model output. MILP/LCA above ran
  in an isolated Python environment, not inside that container.

Checksummed downloads verified 87 application artifacts, four container
artifacts and six interrupted-recovery artifacts, plus the three model result
sets. Exact analysis dependencies are in
`analysis-cloud-results/environment.txt`; application source hashes are in
`analysis-source-sha256.json`. Cloud Shell initially had incompatible preinstalled
NumPy/system GIS packages. Model tests used the Ubuntu distribution Python
package directory explicitly; analysis used its own environment. Existing
preinstalled packages were not replaced.

## Numerical limits and input findings

The initial local executable was rebuilt from the exact packaged source with
GNU Fortran 16.2.0 on Windows. The rebuilt executable was tested with source-snapshot
support data. Cross-platform rotation differences remained; compiler/platform
effects have not been isolated to a single cause. Do not treat these rotations
as strictly interchangeable or silently widen acceptance tolerances.

| Maximum absolute difference after source-aligned rebuild | Four-phase | Six-phase |
|---|---:|---:|
| Grain, kg/ha | 43 | 71 |
| Nitrate leaching, kg/ha | 8.05542 | 4.7296734 |
| SOC delta, kg C/ha | 9 | 4 |
| Net CO2, kg CO2/ha | 32.3984393 | 14.9817708 |

Planting/harvest dates agreed wherever defined. The seasonal yield, leaching
and dates matched exactly. Seasonal SOC was not accepted as equivalent because
that experiment lacks the needed soil-organic output. Strict comparison uses
`atol=rtol=1e-6`; the long-rotation comparisons fail. The interrupted/restarted
Linux six-phase result matched uninterrupted Linux output exactly on yield,
leaching, SOC, CO2 and harvest dates across all 156 rows.

The existing Iowa and southern-US GRIDMET test points were blocked for zero
solar radiation on 2014-356 and 2014-363. The old seasonal smoke fixture also has an unused late-year
NaN radiation entry and soil formatting rejected by the new strict gate. Those
original data were not repaired or bypassed. Canonical acceptance used other
already accepted cached inputs. The historical local raw smoke test still passes,
which does not establish that all of its full input file meets the new gate.

Windows CMake produced the rebuilt model executable but its install target
failed on the Linux-only `Utilities/run_dssat` file. Validation staged the
source support files separately. The external DSSAT source repository was not
modified to hide this portability issue.

## Regression results and VM lifecycle

| Check | Result |
|---|---|
| Shared cloud suite after fixes | 118 passed |
| Bioenergy full suite after fixes | 235 passed, 1 skipped |
| Subfield final full suite after source/storage fixes | 184 passed, 1 skipped |
| Subfield new source/storage regression tests | 8 passed |
| Real historical local DSSAT smoke | 1 passed |

The separately authorized GCE lifecycle test also passed on
`cropmodel-review-20261107-6c054b1580784be0`, a single `c2d-highcpu-2` Spot worker
in `europe-west1-b`. It executed the corrected six-phase payload, produced all
156 rows, verified direct local collection and returned exit 0. Its yield,
leaching, SOC, CO2 and harvest-date values matched the Cloud Shell Linux results
exactly. Results were not opted into GCS storage. Independent checks confirmed
no remaining validation instance or boot disk, and HTTP 404 for its staged input
object. Evidence: `gce-cleanup.json`, `gce-storage-cleanup.json`,
`gce-cloudshell-comparison.json`, and the `gce-six/` results directory.

Other queues repeatedly filled capacity during staging. Initial admission
attempts failed before VM creation. The successful test process alone used an
allowance for one additional 2-vCPU worker above seven existing 8-vCPU workers
(58 vCPUs/eight instances maximum). Repository defaults remain 28 vCPUs/seven
workers. No existing study VM was stopped or reconfigured.

Detached orchestrator publication and full study-specific pinned-container DAGs
were not deployed in this follow-up. The container check and actual MILP/LCA
application checks are separate evidence. A process SIGTERM is not a provider
Spot-preemption test. Strict Windows/Linux long-rotation equivalence and input
defects listed above remain unresolved; all reported failures retain their
original thresholds and are not counted as passes.

The second-source extension downloaded and verified six NASA model artifacts,
56 application/source artifacts, and four environment/build evidence files.
The isolated Cloud Shell scratch tree was removed only after those verified
downloads. The earlier Cloud Shell session had already expired; its verified
local results were retained and used to restore the DAYMET input to the
two-source comparison. This also demonstrated that the downloaded result
bundles were sufficient for later analysis in a fresh cloud session.
