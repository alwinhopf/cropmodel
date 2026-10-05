# Private sibling checkout failures — 5 October 2026

All twelve jobs in the three reported runs stopped during checkout. No package
installation or test suite ran. Their concrete error was:

```
Retrieving the default branch name
Not Found - https://docs.github.com/rest/repos/repos#get-a-repository
```

| Run | Failed checkout |
| --- | --- |
| [cropmodel_workflows #2](https://github.com/alwinhopf/cropmodel_workflows/actions/runs/37290724900) | alwinhopf/cropmodel_data |
| [cropmodel_runtime #2](https://github.com/alwinhopf/cropmodel_runtime/actions/runs/37290714902) | alwinhopf/cropmodel_data |
| [cropmodel_data #2](https://github.com/alwinhopf/cropmodel_data/actions/runs/37290698042) | alwinhopf/cropmodel_runtime, after successfully checking out itself |

Authenticated connector reads confirm that these three repositories exist and
are private. Each workflow previously used `CROPMODEL_READ_TOKEN || github.token`
for sibling checkouts. A missing or insufficient read token causes GitHub to
hide the private repository with 404. Increasing the workflow's `contents`
permission cannot expand GITHUB_TOKEN to other repositories, as explained in
[the official checkout documentation](https://github.com/actions/checkout#checkout-multiple-repos-private).
The logs do not reveal whether the custom secret is absent or incorrectly scoped.

## Local fixes

- Data package jobs now check out/install only data; no sibling token is needed.
- Runtime package jobs now check out/install runtime and data; calibration and
  workflows are removed from the package gates.
- Combined workflows retain the full stack and integration checks.
- Runtime and combined workflows check out themselves first with their own
  default token. They require the named private read secret before siblings,
  rather than silently using a token that cannot read a private sibling.
- Reusable workflows explicitly declare their read secret and revision-map input.
- Sibling checkout credentials are not persisted.
- Native R package lanes retain their own suites; combined bridge validation
  remains in cropmodel_workflows.

## GitHub setup still required

Create a fine-grained personal access token owned by alwinhopf, with the selected
private cropmodel repositories and repository Contents: read permission. Metadata
read is automatic. Save the token as an Actions repository secret named
`CROPMODEL_READ_TOKEN`; do not paste it into chat or commit it.

- [Runtime Actions secrets](https://github.com/alwinhopf/cropmodel_runtime/settings/secrets/actions): token must read cropmodel_data.
- [Workflows Actions secrets](https://github.com/alwinhopf/cropmodel_workflows/settings/secrets/actions): token must read cropmodel_data, cropmodel_runtime and cropmodel_calibration.

Data's revised package workflow does not need the secret. Reusable callers must
pass the named secret or use `secrets: inherit` where supported.

The connected GitHub account also returned 404 for
`alwinhopf/cropmodel_calibration`. Its complete local checkout has no commits or
remote yet. Confirm it has been published under that exact name and is selected
for the read token. A missing repository cannot be fixed by changing a branch ref.

The available GitHub connector cannot create Actions secrets. No commits, pushes,
remote repository changes or CI reruns were performed for this fix. After the
local changes are published and access is configured, run the revised workflows;
rerunning the old commit will repeat its old checkout behavior.

## Verification of these local fixes

The baseline package gates passed before editing. After editing:

- Python: data 157 passed (1 skipped, 3 deselected); runtime 71 passed;
  workflows 78 passed, including guard execution with empty/present secret values.
- Data's gate passed with imports of runtime, calibration and retired packages
  blocked. Runtime's gate passed with calibration and retired packages blocked.
- Native R: data 374 assertions passed (1 live-provider skip); runtime 171 passed.
  Neither suite loaded calibration or retired workspace packages.
- Workflow YAML parsed; each job checks out exactly its intended package scope;
  test artifact uploads still run on failures. Diff whitespace checks passed.

Remote checkout with the configured secret and hosted Linux/Windows execution
remain unverified. These local checks cannot create or validate an Actions secret.
