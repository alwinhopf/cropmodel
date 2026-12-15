# Migration to one repository — 5 October 2026

The four former repository contents are consolidated in cropmodel. Python imports,
R package names and public schemas are unchanged. Install all three packages
from packages/ with workflows/scripts/install_local.py or install_local.R.
Package CI files are replaced by the root .github/workflows definitions, each with
one checkout. All private sibling checkout/token handling is removed.

Study files, scientific VERIFY markers, licenses, provider responses and committed
fixtures are retained. Fixed-width file hashes are recorded in SOURCE_INVENTORY.json
and checked after copying. The obsolete four-repository publication helper is not
carried into active tooling. Historical reports are in workflows/docs/history.

The original sibling repositories remain intact. Existing commit histories are
preserved as local Git bundles in .git/source-history, alongside uncommitted diff
snapshots. Current source files, including any uncommitted additions, are copied
into the new layout. No history merge commit was created: AGENTS prohibits commits
without an explicit request. Source commits and paths are in SOURCE_INVENTORY.json.

No commit, push, remote creation, publication or old GitHub archival/deletion was
performed. After publishing cropmodel, consumers can migrate to its packages;
then the former repositories can be archived. External model installations and
caches can be reused by passing their paths, without importing old repository code.
