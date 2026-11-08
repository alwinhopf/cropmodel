#!/usr/bin/env python3
"""
Download and verify Texas 00 baseline campaign results from GCS.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

gcloud = shutil.which("gcloud") or shutil.which("gcloud.cmd")
if not gcloud:
    raise RuntimeError("gcloud not found on PATH")

BASE_DIR = Path(r"C:\Users\alwin\Documents\GitHub\DSSAT-SubField-MILP-Analysis\results\campaigns")
BUCKET = "dssat-bioenergy-project-62485079-bc1e-47a8-bc1"
ORCH_ID = "subfield_queue_texas_00_d12cadb7679b"

CAMPAIGNS = [
    {
        "name": "texas_irrigated_00",
        "local_dir": BASE_DIR / "cloud_texas_irrigated_00",
        "csv_name": "texas_irrigated_00.csv",
        "gcs_uri": f"gs://{BUCKET}/orchestrator/{ORCH_ID}/results/texas_irrigated_00/texas_irrigated_00.csv",
    },
    {
        "name": "texas_rainfed_00",
        "local_dir": BASE_DIR / "cloud_texas_rainfed_00",
        "csv_name": "texas_rainfed_00.csv",
        "gcs_uri": f"gs://{BUCKET}/orchestrator/{ORCH_ID}/results/texas_rainfed_00/texas_rainfed_00.csv",
    },
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def main():
    for camp in CAMPAIGNS:
        name = camp["name"]
        local_dir = camp["local_dir"]
        csv_path = local_dir / camp["csv_name"]
        comp_path = local_dir / "completion.json"
        
        comp = json.loads(comp_path.read_text(encoding="utf-8"))
        expected_sha = comp["output_sha256"]
        
        print(f"\n==========================================")
        print(f"Downloading {name}...")
        print(f"Destination: {csv_path}")
        print(f"Expected SHA-256: {expected_sha}")
        print(f"==========================================")
        
        if csv_path.is_file():
            actual_sha = sha256_file(csv_path)
            if actual_sha == expected_sha:
                print(f"{name} already downloaded and verified! SHA-256: {actual_sha}")
                continue
            else:
                print(f"Existing file corrupt or partial (hash {actual_sha}), re-downloading...")
                csv_path.unlink()
        
        t0 = time.time()
        cmd = [gcloud, "storage", "cp", camp["gcs_uri"], str(csv_path)]
        subprocess.run(cmd, check=True)
        dur = time.time() - t0
        size_mb = csv_path.stat().st_size / (1024 * 1024)
        print(f"Downloaded {size_mb:.2f} MB in {dur:.1f}s ({size_mb / dur:.2f} MB/s)")
        
        print(f"Verifying SHA-256 hash for {csv_path.name}...")
        t_hash = time.time()
        actual_sha = sha256_file(csv_path)
        print(f"Computed SHA-256: {actual_sha} in {time.time() - t_hash:.1f}s")
        
        if actual_sha != expected_sha:
            raise ValueError(f"SHA-256 mismatch for {name}! Expected {expected_sha}, got {actual_sha}")
        print(f"SHA-256 MATCH VERIFIED: {actual_sha} == {expected_sha}")
        
        # Verify line count
        print(f"Verifying row count for {csv_path.name}...")
        with open(csv_path, "rb") as f:
            lines = sum(1 for _ in f)
        print(f"Total lines: {lines} (header + {lines - 1} data rows)")
        
    print("\nALL CAMPAIGNS SUCCESSFULLY DOWNLOADED AND VERIFIED 100% BIT-FOR-BIT!")


if __name__ == "__main__":
    main()
