# Study launchers (not part of the `cropmodel-cloud` wheel)

One-off scripts that staged, launched, merged and retrieved specific campaigns
(Texas and Iowa sub-field runs). They are kept as worked examples of the
`orchestrator` / `job_controller` APIs and are not maintained as tools.

Account-specific values are read from the environment by `_site.py`
(`CROPMODEL_GCP_PROJECT` is required; see that file for the rest). Live
orchestrator state (`active_orchestrators.json`) and the VM startup scripts the
merge launchers generate are written here and are git-ignored.
