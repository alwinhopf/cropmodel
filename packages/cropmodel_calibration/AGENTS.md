# AGENTS.md — cropmodel_calibration

Read ../../AGENTS.md and README.md. The user's explicit independence request
supersedes the former forwarding-only architecture: this package owns its
implementation and must not depend on DSSAT-named packages or repositories.
Preserve native R/Python behavior, scientific assumptions, lazy providers,
fixed-width formats, isolated runs, bounded parameters and held-out validation.
Run scripts/pre-push.sh and the installed native R suite; verify clean wheels
without old packages. Keep generated artifacts out of source. Do not commit,
push or publish unless explicitly requested.
