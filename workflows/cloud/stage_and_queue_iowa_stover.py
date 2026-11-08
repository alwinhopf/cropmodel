#!/usr/bin/env python3
"""
Stage and Queue Iowa Stover Removal Campaigns (30%, 50%, 70%) on Google Cloud.

Iowa field characteristics:
- 432 points from cover_crop_field_iowa_100m.shp
- SSURGO soil profiles (432 unique profiles)
- GRIDMET weather stations (432 stations, 1984-2023, 40 years)
- Pinned study treatments: [7, 21, 35, 49, 63] (Fallow, Wheat Single, Wheat Double, Faba Single, Faba Double)
- Sequence rotation: 4 phases (S1 Maize, W1 Winter, S2 Soybean, W2 Winter), NYERS=40/39, 80 rows per treatment
- Total rows per campaign: 432 points * 5 treatments * 80 runs = 172,800 rows

Sharding:
- 2 balanced shards per campaign (216 points each)
- Max concurrent VMs: 2 Spot c2d-highcpu-8 VMs per campaign (16 vCPUs total)
- Orchestrator executes jobs sequentially:
  1. iowa_rainfed_30 (~2.5 minutes)
  2. iowa_rainfed_50 (~2.5 minutes)
  3. iowa_rainfed_70 (~2.5 minutes)
Total cluster runtime: ~8-10 minutes.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tarfile
import time
from typing import Any
import uuid

import geopandas as gpd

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
IOWA_BASE = WORKSPACE_ROOT / "DSSAT-SubField-MILP-Analysis" / "results" / "scientific_validation_20261018" / "pinned_campaign" / "inputs"
IOWA_SHP = IOWA_BASE / "cover_crop_field_iowa_100m.shp"
IOWA_SOIL = IOWA_BASE / "soil" / "cover_crop_field_iowa_100m_100m_SSURGO.SOL"
IOWA_WEATHER_DIR = IOWA_BASE / "weather" / "cover_crop_field_iowa_100m_100m_GRIDMET"
IOWA_BASE_SQX = IOWA_BASE / "templates" / "CC000000.SQX"

SCRATCH_DIR = Path("C:/Users/alwin/.gemini/antigravity/brain/c0ec13e5-940b-44d9-887e-78e894ac708c/scratch")
TEXAS_POOL = SCRATCH_DIR / "texas_pool"


def load_all_soil_profiles(soil_path: Path) -> tuple[str, dict[str, str]]:
    """Parse all 432 soil profiles from Iowa SSURGO SOL file."""
    print(f"Loading Iowa soil profiles from {soil_path.name}...")
    content = soil_path.read_text(encoding="latin1")
    lines = content.splitlines(keepends=True)
    header_lines = []
    all_profiles: dict[str, str] = {}
    current_id = None
    current_lines = []
    for line in lines:
        if line.startswith("*") and len(line) > 1 and not line.startswith("*SOILS") and not line.startswith("*DSSAT"):
            if current_id:
                all_profiles[current_id] = "".join(current_lines)
            current_id = line.strip().split()[0].lstrip("*")
            current_lines = [line]
        elif current_id:
            current_lines.append(line)
        else:
            header_lines.append(line)
    if current_id:
        all_profiles[current_id] = "".join(current_lines)
    header = "".join(header_lines)
    print(f"Parsed header + {len(all_profiles)} soil profiles")
    return header, all_profiles


def get_invariant_shared_files(pool_dir: Path, shard_tar: Path) -> tuple[list[tuple[str, Path]], dict[str, str]]:
    """Collect invariant files and compute their SHA-256 digests."""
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

    # Ensure required root cultivars MZCER048.CUL, FBGRO048.CUL, FBGRO048.SPE are present
    for extra in ["MZCER048.CUL", "FBGRO048.CUL", "FBGRO048.SPE"]:
        ep = pool_dir / extra
        if ep.is_file() and extra not in shared_digests:
            shared_files.append((extra, ep))
            shared_digests[extra] = sha256_file(ep)

    print(f"Collected and hashed {len(shared_files)} invariant shared files")
    return shared_files, shared_digests


def make_stover_sqx(text: str, pct: int) -> str:
    """Generate Iowa FileX template with specified stover removal percentage."""
    # 1. Update treatments description
    # Fixed-width FileX columns: the name grows by one char, so consume one following space.
    text = re.sub(r"0% rem (\d+N [CN]T)( +)", lambda m: f"{pct}% rem {m.group(1)}" + m.group(2)[1:], text)
    # 2. Update HARVEST DETAILS line 1 HBPC
    def replace_hd(m):
        prefix = m.group(1)
        suffix = m.group(2)
        return f"{prefix}{pct:>6}{suffix}"
    text = re.sub(r"( 1 84269 GS000   -99   -99   100)\s+0( S1 - harvest 5 days before next crop)", replace_hd, text)
    # 3. Update SIMULATION CONTROLS line 1 HA HPCNR
    text = re.sub(r"( 1 HA\s+0 84275\s+100)\s+0", f"\\g<1>{pct:>6}", text)
    return text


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
        "treatments": [7, 21, 35, 49, 63],
        "verify_binary_sha256": True,
        "verify_fingerprint": True,
        "weather_source": "GRIDMET",
    }
    
    # 4. Manifest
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
        for rel, p in shared_files:
            tf.add(p, arcname=rel, recursive=False)
        for pid in shard_points:
            wp = IOWA_WEATHER_DIR / f"{pid}.WTH"
            tf.add(wp, arcname=f"weather/{pid}.WTH", recursive=False)
        
        ti_soil = tarfile.TarInfo("SOIL.SOL")
        ti_soil.size = len(shard_soil_bytes)
        ti_soil.mode = 0o644
        tf.addfile(ti_soil, io.BytesIO(shard_soil_bytes))
        
        ti_sqx = tarfile.TarInfo("CC000000.SQX")
        ti_sqx.size = len(sqx_bytes)
        ti_sqx.mode = 0o644
        tf.addfile(ti_sqx, io.BytesIO(sqx_bytes))
        
        ti_sm = tarfile.TarInfo("spatial_meta.json")
        ti_sm.size = len(spatial_bytes)
        ti_sm.mode = 0o644
        tf.addfile(ti_sm, io.BytesIO(spatial_bytes))
        
        ti_scm = tarfile.TarInfo("scenario_meta.json")
        ti_scm.size = len(scenario_bytes)
        ti_scm.mode = 0o644
        tf.addfile(ti_scm, io.BytesIO(scenario_bytes))
        
        ti_pm = tarfile.TarInfo("payload_manifest.json")
        ti_pm.size = len(manifest_bytes)
        ti_pm.mode = 0o644
        tf.addfile(ti_pm, io.BytesIO(manifest_bytes))
        
    tar_sha = sha256_file(tar_path)
    
    # 6. Verification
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
                    raise ValueError(f"Hash mismatch for {m.name} in {tar_path}")
    
    # 7. Upload to GCS
    dst_uri = f"gs://{BUCKET_NAME}/orchestrator/payloads_iowa/{job_id}/{sname}.tar.gz"
    cli.run_command([gcloud, "storage", "cp", str(tar_path), dst_uri])
    
    print(f"  [{job_id}] {sname}: {len(shard_points)} points, {tar_path.stat().st_size / 1e6:.2f} MB, {time.time() - t0:.2f}s -> Uploaded & Verified")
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
    print("Found gcloud binary:", gcloud)
    
    if not IOWA_SHP.is_file():
        raise FileNotFoundError(f"Missing {IOWA_SHP}")
    if not IOWA_SOIL.is_file():
        raise FileNotFoundError(f"Missing {IOWA_SOIL}")
    if not IOWA_BASE_SQX.is_file():
        raise FileNotFoundError(f"Missing {IOWA_BASE_SQX}")
        
    base_sqx_text = IOWA_BASE_SQX.read_text(encoding="latin1")
    sqx_versions = {
        30: make_stover_sqx(base_sqx_text, 30).encode("latin1"),
        50: make_stover_sqx(base_sqx_text, 50).encode("latin1"),
        70: make_stover_sqx(base_sqx_text, 70).encode("latin1"),
    }
    sqx_shas = {pct: hashlib.sha256(b).hexdigest() for pct, b in sqx_versions.items()}
    
    # 1. Soil profiles
    soil_header, all_profiles = load_all_soil_profiles(IOWA_SOIL)
    
    # 2. Invariant shared files
    sample_shard_tar = SCRATCH_DIR / "shard_001_of_007.tar.gz"
    shared_files, shared_digests = get_invariant_shared_files(TEXAS_POOL, sample_shard_tar)
    
    # 3. Sources metadata
    with tarfile.open(sample_shard_tar, "r:gz") as tf:
        pm = json.load(tf.extractfile("payload_manifest.json"))
        sources = pm["sources"]
        
    # 4. Load spatial points from shapefile
    gdf = gpd.read_file(IOWA_SHP)
    all_spatial = {}
    for _, row in gdf.iterrows():
        pid = str(row["ID"]).zfill(8)
        all_spatial[pid] = {
            "latitude": float(row["LAT"]),
            "longitude": float(row["LONG"]),
        }
    all_points = sorted(all_spatial.keys())
    assert len(all_points) == 432, f"Expected 432 Iowa points, found {len(all_points)}"
    print(f"Loaded {len(all_points)} unique Iowa points ({all_points[0]} -> {all_points[-1]})")
    
    # 5. Precompute weather hashes
    print("Pre-hashing 432 Iowa weather files...")
    weather_digests: dict[str, str] = {}
    for pid in all_points:
        wp = IOWA_WEATHER_DIR / f"{pid}.WTH"
        if not wp.is_file():
            raise FileNotFoundError(f"Missing weather file: {wp}")
        weather_digests[pid] = sha256_file(wp)
    print(f"Pre-hashed {len(weather_digests)} weather files")
    
    # 6. Partition into 2 balanced shards (216 points each)
    num_shards = 2
    base, extra = divmod(len(all_points), num_shards)
    shards_points: list[list[str]] = []
    cursor = 0
    for idx in range(num_shards):
        count = base + (1 if idx < extra else 0)
        shards_points.append(all_points[cursor:cursor + count])
        cursor += count
    print(f"\nPartitioned {len(all_points)} points across {num_shards} shards:")
    for idx, sp in enumerate(shards_points, 1):
        print(f"  Shard {idx:02d}: {len(sp)} points ({sp[0]} -> {sp[-1]})")
        
    local_build_dir = SCRATCH_DIR / "build_iowa"
    local_build_dir.mkdir(parents=True, exist_ok=True)
    
    # 7. Build & Upload Shards for each stover level
    jobs_records = {}
    for pct in [30, 50, 70]:
        job_id = f"iowa_rainfed_{pct}"
        print(f"\n--- Building & Staging {num_shards} Shards for {job_id} ---")
        recs = []
        for idx, sp in enumerate(shards_points, 1):
            rec = build_and_upload_shard(
                gcloud=gcloud,
                job_id=job_id,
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
                sqx_bytes=sqx_versions[pct],
                sqx_sha256=sqx_shas[pct],
                local_out_dir=local_build_dir,
            )
            recs.append(rec)
        jobs_records[job_id] = recs
        
    # 8. Assemble Orchestrator Plan
    token = uuid.uuid4().hex[:12]
    orch_short = token
    orch_id = f"subfield_queue_iowa_{token}"
    instance_name = f"cropmodel-orch-{token}"
    
    plan_jobs = []
    for pct in [30, 50, 70]:
        job_id = f"iowa_rainfed_{pct}"
        plan_jobs.append({
            "job_id": job_id,
            "mode": "sharded",
            "region": REGION,
            "zone": ZONE,
            "machine_type": "c2d-highcpu-8",
            "timeout_seconds": 14400,
            "max_concurrent_vms": num_shards,
            "expected_point_ids": all_points,
            "output_name": f"{job_id}.csv",
            "shards": jobs_records[job_id],
        })
    
    plan = {
        "schema": 1,
        "orchestrator_id": orch_id,
        "orchestrator_short_id": orch_short,
        "instance_name": instance_name,
        "flatten_single_job": False,
        "wait_for_instances_pattern": None,
        "jobs": plan_jobs,
    }
    
    print("\n=======================================================")
    print("LAUNCHING IOWA STOVER CLOUD ORCHESTRATOR")
    print(f"Orchestrator ID:        {orch_id}")
    print(f"Orchestrator VM:        {instance_name} (e2-standard-2, 100GB Boot Disk)")
    print("Worker VMs:             2 dedicated c2d-highcpu-8 VMs per campaign (16 vCPUs)")
    print("Campaigns Queued:       1. iowa_rainfed_30 (~2.5 min)")
    print("                        2. iowa_rainfed_50 (~2.5 min)")
    print("                        3. iowa_rainfed_70 (~2.5 min)")
    print("Total Cluster Cores:    18 vCPUs (16 workers + 2 orch) <= 100 vCPU Quota")
    print("Total External IPs:     3 IPs (2 workers + 1 orch) <= 16 IP Quota")
    print("=======================================================")
    
    result = orchestrator.launch_orchestrator_vm(
        plan=plan,
        project_id=PROJECT_ID,
        region=REGION,
        zone=ZONE,
        orchestrator_machine_type="e2-standard-2",
        orchestrator_boot_disk_gb=100,
        orchestrator_timeout_seconds=86400,
        bucket_name=BUCKET_NAME,
        wait_for_orchestrator=False,
    )
    print(f"SUCCESS: Orchestrator VM '{instance_name}' launched!")
    print("Result:", json.dumps(result, indent=2))
    
    # 9. Update tracker
    tracker_path = cloud_dir / "active_orchestrators.json"
    tracker = {}
    if tracker_path.is_file():
        try:
            tracker = json.loads(tracker_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    tracker["iowa_orch_id"] = orch_id
    tracker["iowa_instance"] = instance_name
    tracker["iowa_jobs"] = [f"iowa_rainfed_{p}" for p in [30, 50, 70]]
    tracker["iowa_shards"] = num_shards
    tracker["iowa_status"] = "RUNNING"
    tracker["iowa_started_at"] = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
    tracker_path.write_text(json.dumps(tracker, indent=2), encoding="utf-8")
    print(f"Updated {tracker_path.name}")


if __name__ == "__main__":
    main()
