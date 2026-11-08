#!/usr/bin/env python3
"""
Stage and Queue Texas 00 Baseline (Irrigated + Rainfed) with 12 Shards.

Runs all 12 shards simultaneously on 12 dedicated c2d-highcpu-8 Spot VMs (96 vCPUs):
- Irrigated 00 (12 shards): ~6 hours
- Rainfed 00 (12 shards):   ~6.5 hours
Total estimated time: ~12.5 hours (saving ~9 hours compared to 7 shards).

Boot disk on Orchestrator VM is configured to 100 GB pd-balanced to ensure
merging and result collection never encounter disk space exhaustion.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import time
import uuid

sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

cloud_dir = Path(__file__).resolve().parent
sys.path.insert(0, str(cloud_dir))

try:
    from . import cloud_runner as cli
except ImportError:
    import cloud_runner as cli
from cloud_io import sha256_file
try:
    from . import orchestrator
except ImportError:
    import orchestrator

PROJECT_ID = "project-62485079-bc1e-47a8-bc1"
BUCKET_NAME = "dssat-bioenergy-project-62485079-bc1e-47a8-bc1"
REGION = "europe-west1"
ZONE = "europe-west1-b"

WORKSPACE_ROOT = Path("C:/Users/alwin/Documents/GitHub")
PATH_IRR_00_SQX = WORKSPACE_ROOT / "DSSAT-SubField-MILP-Analysis" / "cover_crop_project" / "CC000000irrigated.SQX"
PATH_RF_00_SQX = WORKSPACE_ROOT / "DSSAT-SubField-MILP-Analysis" / "cover_crop_project" / "CC000000rainfed.SQX"

SCRATCH_DIR = Path("C:/Users/alwin/.gemini/antigravity/brain/c0ec13e5-940b-44d9-887e-78e894ac708c/scratch")
TEXAS_POOL = SCRATCH_DIR / "texas_pool"


def load_all_soil_profiles() -> tuple[str, dict[str, str]]:
    """Parse all 2,693 unique soil profiles from the 7 original shard tarballs."""
    print("Loading all soil profiles across 7 shards...")
    all_profiles: dict[str, str] = {}
    header = None
    for i in range(1, 8):
        tar_p = SCRATCH_DIR / f"shard_{i:03d}_of_007.tar.gz"
        with tarfile.open(tar_p, "r:gz") as tf:
            f = tf.extractfile("SOIL.SOL")
            content = f.read().decode("latin1")
            lines = content.splitlines(keepends=True)
            current_id = None
            current_lines = []
            for line in lines:
                if line.startswith("*") and len(line) > 1 and not line.startswith("*SOILS") and not line.startswith("*DSSAT"):
                    if current_id:
                        all_profiles[current_id] = "".join(current_lines)
                    current_id = line.strip().split()[0].lstrip("*")
                    current_lines = [line]
                elif current_id is not None:
                    current_lines.append(line)
                else:
                    if header is None:
                        header = line
            if current_id:
                all_profiles[current_id] = "".join(current_lines)
    print(f"Loaded {len(all_profiles)} unique soil profiles (min: {min(all_profiles)}, max: {max(all_profiles)})")
    assert len(all_profiles) == 2693, f"Expected 2693 soil profiles, got {len(all_profiles)}"
    return header or "*SOILS: SSURGO\n", all_profiles


def get_invariant_shared_files(pool_dir: Path, shard_tar: Path) -> tuple[list[tuple[str, Path]], dict[str, str]]:
    """Find all 931 invariant files and compute their SHA-256 digests."""
    print("Collecting invariant shared files from pool...")
    with tarfile.open(shard_tar, "r:gz") as tf:
        names = tf.getnames()
        non_dyn = [
            n for n in names
            if not n.startswith("weather/")
            and n not in ("SOIL.SOL", "CC000000.SQX", "CC700000.SQX", "spatial_meta.json", "scenario_meta.json", "payload_manifest.json")
        ]
    
    shared_files: list[tuple[str, Path]] = []
    shared_digests: dict[str, str] = {}
    for rel in sorted(non_dyn):
        p = pool_dir / rel
        if not p.is_file():
            raise FileNotFoundError(f"Missing required invariant file: {p}")
        shared_files.append((rel, p))
        shared_digests[rel] = sha256_file(p)
    print(f"Collected and hashed {len(shared_files)} invariant shared files")
    return shared_files, shared_digests


def build_and_upload_shard(
    gcloud: str,
    job_id: str,
    shard_idx: int,
    total_shards: int,
    shard_points: list[str],
    shared_files: list[tuple[str, Path]],
    shared_digests: dict[str, str],
    all_profiles: dict[str, str],
    soil_header: str,
    weather_digests: dict[str, str],
    sources: dict[str, Any],
    all_spatial: dict[str, Any],
    sqx_bytes: bytes,
    sqx_sha256: str,
    local_out_dir: Path,
) -> dict[str, Any]:
    sname = f"shard_{shard_idx:03d}_of_{total_shards:03d}"
    out_csv = f"{job_id}_{sname}.csv"
    tar_path = local_out_dir / f"{sname}.tar.gz"
    
    # 1. Soil profiles for this shard
    shard_soil_text = soil_header + "".join(all_profiles[pid] for pid in shard_points)
    shard_soil_bytes = shard_soil_text.encode("latin1")
    soil_sha256 = hashlib.sha256(shard_soil_bytes).hexdigest()
    
    # 2. Spatial subset
    spatial_subset = {pid: all_spatial[pid] for pid in shard_points}
    spatial_bytes = json.dumps(spatial_subset, sort_keys=True, indent=2).encode("utf-8")
    spatial_sha256 = hashlib.sha256(spatial_bytes).hexdigest()
    
    # 3. Scenario meta
    meta = {
        "cloud_schema": 3,
        "excluded_point_ids": [],
        "expected_point_ids": shard_points,
        "expected_rows_per_treatment": 80,
        "output_name": out_csv,
        "prior_fingerprints": [],
        "require_cropland": False,
        "require_placeholders": True,
        "resolution_km": 0.1,
        "run_mode": "sequence",
        "save_raw_summaries": False,
        "sequence_end": 4,
        "sequence_start": 1,
        "soil_source": "SSURGO",
        "template_name": "CC000000.SQX",
        "treatments": list(range(1, 71)),
        "verify_binary_sha256": True,
        "verify_fingerprint": True,
        "weather_source": "GRIDMET",
    }
    
    # 4. Manifest (exact byte digests for every file in archive)
    files_digest = dict(shared_digests)
    files_digest["SOIL.SOL"] = soil_sha256
    files_digest["CC000000.SQX"] = sqx_sha256
    files_digest["spatial_meta.json"] = spatial_sha256
    for pid in shard_points:
        files_digest[f"weather/{pid}.WTH"] = weather_digests[pid]
    
    manifest = {
        "files": files_digest,
        "scenario": meta,
        "sources": sources,
    }
    
    fp = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode("utf-8")).hexdigest()
    meta["payload_fingerprint"] = fp
    
    scenario_bytes = json.dumps(meta, sort_keys=True, indent=2).encode("utf-8")
    manifest_bytes = json.dumps(manifest, sort_keys=True, indent=2).encode("utf-8")
    
    # 5. Write tarball
    t0 = time.time()
    with tarfile.open(tar_path, "w:gz", compresslevel=1, format=tarfile.GNU_FORMAT) as tf:
        # Shared invariant files
        for rel, p in shared_files:
            tf.add(p, arcname=rel, recursive=False)
        
        # Weather files
        for pid in shard_points:
            wp = TEXAS_POOL / "weather" / f"{pid}.WTH"
            tf.add(wp, arcname=f"weather/{pid}.WTH", recursive=False)
        
        # SOIL.SOL
        ti_soil = tarfile.TarInfo("SOIL.SOL")
        ti_soil.size = len(shard_soil_bytes)
        ti_soil.mode = 0o644
        tf.addfile(ti_soil, io.BytesIO(shard_soil_bytes))
        
        # SQX FileX template (CC000000.SQX)
        ti_sqx = tarfile.TarInfo("CC000000.SQX")
        ti_sqx.size = len(sqx_bytes)
        ti_sqx.mode = 0o644
        tf.addfile(ti_sqx, io.BytesIO(sqx_bytes))
        
        # spatial_meta.json
        ti_sm = tarfile.TarInfo("spatial_meta.json")
        ti_sm.size = len(spatial_bytes)
        ti_sm.mode = 0o644
        tf.addfile(ti_sm, io.BytesIO(spatial_bytes))
        
        # scenario_meta.json
        ti_scm = tarfile.TarInfo("scenario_meta.json")
        ti_scm.size = len(scenario_bytes)
        ti_scm.mode = 0o644
        tf.addfile(ti_scm, io.BytesIO(scenario_bytes))
        
        # payload_manifest.json
        ti_pm = tarfile.TarInfo("payload_manifest.json")
        ti_pm.size = len(manifest_bytes)
        ti_pm.mode = 0o644
        tf.addfile(ti_pm, io.BytesIO(manifest_bytes))
        
    tar_sha = sha256_file(tar_path)
    
    # 6. Rigorous In-Memory Verification matching worker_startup.sh
    with tarfile.open(tar_path, "r:gz") as tf:
        members = tf.getmembers()
        m_names = {m.name for m in members}
        assert "dssat_source/CMakeLists.txt" in m_names, f"Missing CMakeLists.txt in {tar_path}"
        assert "SOIL.SOL" in m_names, f"Missing SOIL.SOL in {tar_path}"
        assert "CC000000.SQX" in m_names, f"Missing CC000000.SQX in {tar_path}"
        assert "spatial_meta.json" in m_names, f"Missing spatial_meta.json in {tar_path}"
        assert "scenario_meta.json" in m_names, f"Missing scenario_meta.json in {tar_path}"
        assert "payload_manifest.json" in m_names, f"Missing payload_manifest.json in {tar_path}"
        
        for m in members:
            if m.isfile() and m.name in manifest["files"]:
                act_hash = hashlib.sha256(tf.extractfile(m).read()).hexdigest()
                exp_hash = manifest["files"][m.name]
                if act_hash != exp_hash:
                    raise ValueError(f"Hash mismatch for {m.name} in {tar_path}: expected {exp_hash}, got {act_hash}")
    
    # 7. Upload to GCS
    dst_uri = f"gs://{BUCKET_NAME}/orchestrator/payloads_texas_00_12shards/{job_id}/{sname}.tar.gz"
    cli.run_command([gcloud, "storage", "cp", str(tar_path), dst_uri])
    
    print(f"  [{job_id}] {sname}: {len(shard_points)} points, {tar_path.stat().st_size / 1e6:.2f} MB, {time.time() - t0:.2f}s -> Verified & Uploaded OK")
    
    tar_path.unlink(missing_ok=True)
    
    return {
        "shard_index": shard_idx,
        "shard_name": sname,
        "payload_gcs": dst_uri,
        "payload_sha256": tar_sha,
        "payload_fingerprint": fp,
        "resume_gcs": None,
        "resume_sha256": None,
        "point_ids": shard_points,
        "output_name": out_csv,
    }


def main():
    gcloud = cli.find_gcloud_binary()
    print("Found gcloud:", gcloud)
    
    if not PATH_IRR_00_SQX.is_file():
        raise FileNotFoundError(f"Missing {PATH_IRR_00_SQX}")
    if not PATH_RF_00_SQX.is_file():
        raise FileNotFoundError(f"Missing {PATH_RF_00_SQX}")
        
    irr00_sqx_bytes = PATH_IRR_00_SQX.read_bytes()
    rf00_sqx_bytes = PATH_RF_00_SQX.read_bytes()
    irr00_sha = hashlib.sha256(irr00_sqx_bytes).hexdigest()
    rf00_sha = hashlib.sha256(rf00_sqx_bytes).hexdigest()
    
    # Clean up old waiting orchestrator VMs if any
    for old_vm in ["cropmodel-orch-bb67269e78d4", "cropmodel-orch-2c5df4dbbd31"]:
        cli.run_command([gcloud, "compute", "instances", "delete", old_vm, f"--zone={ZONE}", "--quiet"], check=False)
    
    # 1. Soil profiles
    soil_header, all_profiles = load_all_soil_profiles()
    
    # 2. Invariant shared files
    sample_shard_tar = SCRATCH_DIR / "shard_001_of_007.tar.gz"
    shared_files, shared_digests = get_invariant_shared_files(TEXAS_POOL, sample_shard_tar)
    
    # 3. Sources metadata
    with tarfile.open(sample_shard_tar, "r:gz") as tf:
        pm = json.load(tf.extractfile("payload_manifest.json"))
        sources = pm["sources"]
        
    # 4. Load all 2,693 points and spatial meta
    all_spatial = {}
    for i in range(1, 8):
        sm_file = TEXAS_POOL / f"spatial_meta_{i:03d}.json"
        all_spatial.update(json.loads(sm_file.read_text(encoding="utf-8")))
    all_points = sorted(all_spatial.keys())
    assert len(all_points) == 2693
    print(f"Loaded {len(all_points)} total unique Texas points")
    
    # 5. Precompute weather hashes
    print("Pre-hashing 2,693 weather files...")
    weather_digests: dict[str, str] = {}
    for pid in all_points:
        wp = TEXAS_POOL / "weather" / f"{pid}.WTH"
        weather_digests[pid] = sha256_file(wp)
    print(f"Pre-hashed {len(weather_digests)} weather files")
    
    # 6. Partition into 12 balanced shards
    num_shards = 12
    base, extra = divmod(len(all_points), num_shards)  # 224, 5
    shards_points: list[list[str]] = []
    cursor = 0
    for idx in range(num_shards):
        count = base + (1 if idx < extra else 0)
        shards_points.append(all_points[cursor:cursor + count])
        cursor += count
    print(f"\nPartitioned {len(all_points)} points across {num_shards} shards:")
    for idx, sp in enumerate(shards_points, 1):
        print(f"  Shard {idx:02d}: {len(sp)} points ({sp[0]} -> {sp[-1]})")
        
    local_build_dir = SCRATCH_DIR / "build_12shards"
    local_build_dir.mkdir(parents=True, exist_ok=True)
    
    # 7. Build & Upload 12 shards for texas_irrigated_00
    print("\n--- Building & Staging 12 Shards for texas_irrigated_00 ---")
    irr_records = []
    for idx, sp in enumerate(shards_points, 1):
        rec = build_and_upload_shard(
            gcloud=gcloud,
            job_id="texas_irrigated_00",
            shard_idx=idx,
            total_shards=num_shards,
            shard_points=sp,
            shared_files=shared_files,
            shared_digests=shared_digests,
            all_profiles=all_profiles,
            soil_header=soil_header,
            weather_digests=weather_digests,
            sources=sources,
            all_spatial=all_spatial,
            sqx_bytes=irr00_sqx_bytes,
            sqx_sha256=irr00_sha,
            local_out_dir=local_build_dir,
        )
        irr_records.append(rec)
        
    # 8. Build & Upload 12 shards for texas_rainfed_00
    print("\n--- Building & Staging 12 Shards for texas_rainfed_00 ---")
    rf_records = []
    for idx, sp in enumerate(shards_points, 1):
        rec = build_and_upload_shard(
            gcloud=gcloud,
            job_id="texas_rainfed_00",
            shard_idx=idx,
            total_shards=num_shards,
            shard_points=sp,
            shared_files=shared_files,
            shared_digests=shared_digests,
            all_profiles=all_profiles,
            soil_header=soil_header,
            weather_digests=weather_digests,
            sources=sources,
            all_spatial=all_spatial,
            sqx_bytes=rf00_sqx_bytes,
            sqx_sha256=rf00_sha,
            local_out_dir=local_build_dir,
        )
        rf_records.append(rec)
        
    # 9. Assemble Orchestrator Plan
    token = uuid.uuid4().hex[:12]
    orch_short = token
    orch_id = f"subfield_queue_texas_00_{token}"
    instance_name = f"cropmodel-orch-{token}"
    
    job_irr_00 = {
        "job_id": "texas_irrigated_00",
        "mode": "sharded",
        "region": REGION,
        "zone": ZONE,
        "machine_type": "c2d-highcpu-8",
        "timeout_seconds": 86400,
        "max_concurrent_vms": 12,
        "expected_point_ids": all_points,
        "output_name": "texas_irrigated_00.csv",
        "shards": irr_records,
    }
    
    job_rf_00 = {
        "job_id": "texas_rainfed_00",
        "mode": "sharded",
        "region": REGION,
        "zone": ZONE,
        "machine_type": "c2d-highcpu-8",
        "timeout_seconds": 86400,
        "max_concurrent_vms": 12,
        "expected_point_ids": all_points,
        "output_name": "texas_rainfed_00.csv",
        "shards": rf_records,
    }
    
    plan = {
        "schema": 1,
        "orchestrator_id": orch_id,
        "orchestrator_short_id": orch_short,
        "instance_name": instance_name,
        "flatten_single_job": False,
        "wait_for_instances_pattern": None,  # Cluster is idle; launch immediately!
        "jobs": [job_irr_00, job_rf_00],
    }
    
    print("\n=======================================================")
    print("LAUNCHING 12-SHARD ACCELERATED ORCHESTRATOR VM")
    print(f"Orchestrator ID:        {orch_id}")
    print(f"Orchestrator VM:        {instance_name} (e2-standard-2, 100GB Boot Disk)")
    print("Worker VMs:             12 dedicated c2d-highcpu-8 VMs per scenario (96 vCPUs)")
    print("Scenarios Queued:       1. texas_irrigated_00  (~6.0h)")
    print("                        2. texas_rainfed_00    (~6.5h)")
    print("Total Cluster Cores:    98 vCPUs (96 workers + 2 orch) <= 100 vCPU Quota")
    print("Total External IPs:     13 IPs (12 workers + 1 orch) <= 16 IP Quota")
    print("=======================================================")
    
    result = orchestrator.launch_orchestrator_vm(
        plan=plan,
        project_id=PROJECT_ID,
        region=REGION,
        zone=ZONE,
        orchestrator_machine_type="e2-standard-2",
        orchestrator_boot_disk_gb=100,  # 100 GB eliminates any chance of disk exhaustion!
        orchestrator_timeout_seconds=400000,
        bucket_name=BUCKET_NAME,
        wait_for_orchestrator=False,
    )
    print(f"SUCCESS: Orchestrator VM '{instance_name}' launched!")
    print("Result:", json.dumps(result, indent=2))
    
    # 10. Update tracker
    tracker_path = cloud_dir / "active_orchestrators.json"
    tracker = {}
    if tracker_path.is_file():
        try:
            tracker = json.loads(tracker_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    tracker["texas_00_orch_id"] = orch_id
    tracker["texas_00_instance"] = instance_name
    tracker["texas_00_jobs"] = ["texas_irrigated_00", "texas_rainfed_00"]
    tracker["texas_00_shards"] = 12
    tracker["texas_00_status"] = "RUNNING"
    tracker["texas_00_started_at"] = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
    tracker_path.write_text(json.dumps(tracker, indent=2), encoding="utf-8")
    print(f"Updated {tracker_path.name}")


if __name__ == "__main__":
    main()
