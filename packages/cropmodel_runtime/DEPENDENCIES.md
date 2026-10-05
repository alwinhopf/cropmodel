# Runtime dependencies

cropmodel-runtime depends on cropmodel-data and third-party libraries declared in
pyproject.toml. The native R package cropmodelruntime uses cropmodeldata and its
third-party DESCRIPTION dependencies. Neither requires DSSAT-named workspace
packages. Model executables, templates and study data are explicit external inputs.

Install the three cropmodel packages together with the installer in
cropmodel_workflows. See ../../workflows/VERSION_POLICY.md for optional
study constraints and provenance requirements.
