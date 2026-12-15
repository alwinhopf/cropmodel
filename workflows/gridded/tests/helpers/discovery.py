"""Centralized executable discovery utilities for test suites.

Enforces AGENTS.md §5:
"Never invoke external tools by bare names: Centralize discovery for Rscript,
DSSAT (dscsm048), MPI (mpirun/mpiexec). When launching subprocesses, always
pass the resolved absolute Path or string, never bare 'Rscript' or 'dscsm048'."
"""
import os
import shutil
import sys
from pathlib import Path
from typing import Optional


def find_rscript() -> Optional[str]:
    """Resolve the absolute path to the Rscript executable.

    Checks:
    1. RSCRIPT and RSCRIPT_PATH environment variables.
    2. PATH lookup via shutil.which for 'Rscript' and 'Rscript.exe'.
    3. Common platform-specific installation locations (Windows, macOS, Linux).

    Returns:
        Absolute path to the executable as a string, or None if not found.
    """
    for env_var in ("RSCRIPT", "RSCRIPT_PATH"):
        env_rscript = os.environ.get(env_var)
        if env_rscript:
            candidate = Path(env_rscript).resolve()
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)

    # Standard PATH search (handles case and extensions on Windows)
    for name in ("Rscript", "Rscript.exe", "rscript"):
        found = shutil.which(name)
        if found:
            resolved = Path(found).resolve()
            if resolved.is_file() and os.access(resolved, os.X_OK):
                return str(resolved)

    # Platform-specific standard installation locations
    candidates: list[Path] = []
    if sys.platform == "win32":
        for root_var in ("ProgramFiles", "ProgramFiles(x86)"):
            pf = os.environ.get(root_var, r"C:\Program Files")
            r_base = Path(pf) / "R"
            if r_base.is_dir():
                for r_dir in sorted(r_base.glob("R-*"), reverse=True):
                    candidates.append(r_dir / "bin" / "Rscript.exe")
                    candidates.append(r_dir / "bin" / "x64" / "Rscript.exe")
    elif sys.platform == "darwin":
        candidates.extend([
            Path("/usr/local/bin/Rscript"),
            Path("/opt/homebrew/bin/Rscript"),
            Path("/Library/Frameworks/R.framework/Resources/bin/Rscript"),
            Path("/usr/bin/Rscript"),
        ])
    else:  # Linux / Unix
        candidates.extend([
            Path("/usr/bin/Rscript"),
            Path("/usr/local/bin/Rscript"),
        ])

    import subprocess
    valid_candidates: list[Path] = []
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            try:
                probe = subprocess.run(
                    [str(candidate), "--vanilla", "-e", "quit(status=if(requireNamespace('yaml',quietly=TRUE))0 else 1)"],
                    capture_output=True, text=True, timeout=5,
                )
                if probe.returncode == 0:
                    return str(candidate.resolve())
            except Exception:
                pass
            valid_candidates.append(candidate)

    if valid_candidates:
        return str(valid_candidates[0].resolve())

    return None


def require_r_packages(rscript: str, packages) -> None:
    """Skip (or fail under CROPMODEL_REQUIRE_R_PARITY=1) unless every R package loads.

    Hosted runners can ship an Rscript without the geospatial stack (the
    windows-latest image has R but not ``sf``), so finding Rscript alone does
    not mean an R-language test can run.
    """
    import os
    import subprocess

    import pytest

    names = ", ".join(f"'{p}'" for p in packages)
    probe = (
        f"p <- c({names}); m <- p[!vapply(p, requireNamespace, logical(1), quietly=TRUE)]; "
        "if (length(m)) { cat(paste(m, collapse=', ')); quit(status=42L) }"
    )
    res = subprocess.run([rscript, "--vanilla", "-e", probe], capture_output=True, text=True, timeout=60)
    if res.returncode == 42:
        message = f"R packages unavailable: {res.stdout.strip()}"
        if os.environ.get("CROPMODEL_REQUIRE_R_PARITY") == "1":
            pytest.fail(message)
        pytest.skip(message)
    assert res.returncode == 0, res.stdout + res.stderr
