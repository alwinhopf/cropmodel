"""Site settings for the one-off study launchers in this folder.

These scripts drove specific campaigns (Texas/Iowa sub-field runs). They are
kept as worked examples and are not part of the ``cropmodel-cloud`` wheel.
Account-specific values come from the environment instead of source code:

    CROPMODEL_GCP_PROJECT   GCP project id (required)
    CROPMODEL_GCP_BUCKET    bucket (default: dssat-bioenergy-<project>, as orchestrator.py)
    CROPMODEL_GCP_REGION    default europe-west1
    CROPMODEL_GCP_ZONE      default europe-west1-b
    CROPMODEL_WORKSPACE     folder holding sibling study repositories
                            (e.g. DSSAT-SubField-MILP-Analysis); default ~/Documents/GitHub
    CROPMODEL_SCRATCH       local scratch folder; default ~/.cache/cropmodel/scratch
    CROPMODEL_ORCH_TRACKER  orchestrator tracker JSON; default studies/active_orchestrators.json
                            (git-ignored: it records live infrastructure)
"""
from __future__ import annotations

import os
from pathlib import Path

STUDIES_DIR = Path(__file__).resolve().parent
CLOUD_DIR = STUDIES_DIR.parent


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"Set {name} before running this study script (see studies/_site.py).")
    return value


PROJECT_ID = _required("CROPMODEL_GCP_PROJECT")
BUCKET_NAME = os.environ.get("CROPMODEL_GCP_BUCKET", "").strip() or f"dssat-bioenergy-{PROJECT_ID}"
REGION = os.environ.get("CROPMODEL_GCP_REGION", "europe-west1")
ZONE = os.environ.get("CROPMODEL_GCP_ZONE", "europe-west1-b")
WORKSPACE_ROOT = Path(os.environ.get("CROPMODEL_WORKSPACE", Path.home() / "Documents" / "GitHub")).expanduser()
SCRATCH_DIR = Path(os.environ.get("CROPMODEL_SCRATCH", Path.home() / ".cache" / "cropmodel" / "scratch")).expanduser()
TRACKER_PATH = Path(os.environ.get("CROPMODEL_ORCH_TRACKER", STUDIES_DIR / "active_orchestrators.json")).expanduser()
