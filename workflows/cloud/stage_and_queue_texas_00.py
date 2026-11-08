#!/usr/bin/env python3
"""
Stage and Queue Texas 00 Stover Removal Baseline Simulations.

Builds sharded payloads and schedules Cloud Orchestrator for:
1. texas_irrigated_00 (7 shards, 2693 points, 0% stover removal, auto-irrigation)
2. texas_rainfed_00   (7 shards, 2693 points, 0% stover removal, rainfed)

Queued to start immediately after active texas_rainfed_70 workers terminate:
wait_for_instances_pattern = "^cmw-91916931957d-"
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
import tempfile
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

ACTIVE_RAINFED_WORKER_PREFIX = "^cmw-91916931957d-"

SOURCE_IRR_PAYLOAD_DIR = f"gs://{BUCKET_NAME}/orchestrator/subfield_queue_c31e1a8f6837/payloads/texas_irrigated_70"
SOURCE_RF_PAYLOAD_DIR = f"gs://{BUCKET_NAME}/orchestrator/subfield_queue_c31e1a8f6837/payloads/texas_rainfed_70"

PATH_IRR_00_SQX = Path(r"C:\Users\alwin\Documents\GitHub\DSSAT-SubField-MILP-Analysis\cover_crop_project\CC000000irrigated.SQX")
PATH_RF_00_SQX = Path(r"C:\Users\alwin\Documents\GitHub\DSSAT-SubField-MILP-Analysis\cover_crop_project\CC000000rainfed.SQX")


def build_and_upload_shard(
    gcloud: str,
    src_uri: str,
    dst_uri: str,
    sqx_bytes: bytes,
    fingerprint: str,
    job_id: str,
    shard_name: str,
    scratch: Path,
) -> tuple[str, str]:
    """Download source shard tarball, replace template with CC000000.SQX, upload to dst_uri. Return (dst_uri, sha256)."""
    in_tar = scratch / f"{job_id}_{shard_name}_in.tar.gz"
    out_tar = scratch / f"{job_id}_{shard_name}_out.tar.gz"

    cli.run_command([gcloud, "storage", "cp", src_uri, str(in_tar)])

    with tarfile.open(in_tar, "r:gz") as tin, tarfile.open(out_tar, "w:gz") as tout:
        for member in tin.getmembers():
            if member.name.upper() in {"CC700000.SQX", "CC000000.SQX"}:
                continue
            elif member.name == "scenario_meta.json":
                meta = json.load(tin.extractfile(member))
                meta["template_name"] = "CC000000.SQX"
                meta["output_name"] = f"{job_id}_{shard_name}.csv"
                meta["payload_fingerprint"] = fingerprint
                raw = json.dumps(meta, sort_keys=True).encode("utf-8")
                ti = tarfile.TarInfo(name="scenario_meta.json")
                ti.size = len(raw)
                ti.mtime = member.mtime
                ti.mode = member.mode
                tout.addfile(ti, io.BytesIO(raw))
            else:
                fobj = tin.extractfile(member)
                tout.addfile(member, fobj)

        ti_sqx = tarfile.TarInfo(name="CC000000.SQX")
        ti_sqx.size = len(sqx_bytes)
        ti_sqx.mode = 0o644
        ti_sqx.mtime = int(time.time())
        tout.addfile(ti_sqx, io.BytesIO(sqx_bytes))

    sha = sha256_file(out_tar)
    cli.run_command([gcloud, "storage", "cp", str(out_tar), dst_uri])

    # Clean up local temp files
    in_tar.unlink(missing_ok=True)
    out_tar.unlink(missing_ok=True)
    return dst_uri, sha


def main():
    gcloud = cli.find_gcloud_binary()
    print("Found gcloud:", gcloud)

    if not PATH_IRR_00_SQX.is_file():
        raise FileNotFoundError(f"Missing {PATH_IRR_00_SQX}")
    if not PATH_RF_00_SQX.is_file():
        raise FileNotFoundError(f"Missing {PATH_RF_00_SQX}")

    irr00_sqx_bytes = PATH_IRR_00_SQX.read_bytes()
    rf00_sqx_bytes = PATH_RF_00_SQX.read_bytes()
    irr00_fp = hashlib.sha256(irr00_sqx_bytes).hexdigest()
    rf00_fp = hashlib.sha256(rf00_sqx_bytes).hexdigest()

    # Load base plan from master bundle
    bundle_local = Path(__file__).resolve().parent.parent.parent.parent / "orchestrator_bundle.tar.gz"
    if not bundle_local.is_file():
        bundle_local = Path("orchestrator_bundle.tar.gz")
    if not bundle_local.is_file():
        raise FileNotFoundError(f"Missing {bundle_local}")

    print(f"Loading base plan from {bundle_local}...")
    with tarfile.open(bundle_local, "r:gz") as tf:
        base_plan = json.load(tf.extractfile("orchestrator_plan.json"))

    base_job_irr = [j for j in base_plan["jobs"] if j["job_id"] == "texas_irrigated_70"][0]
    base_job_rf = [j for j in base_plan["jobs"] if j["job_id"] == "texas_rainfed_70"][0]

    token = uuid.uuid4().hex[:12]
    orch_short = token
    orch_id = f"subfield_queue_texas_00_{token}"
    instance_name = f"cropmodel-orch-{token}"

    print(f"\n=======================================================")
    print("TEXAS 00 BASELINE ORCHESTRATOR PREPARATION")
    print(f"Orchestrator ID:      {orch_id}")
    print(f"Orchestrator VM:      {instance_name} (e2-small)")
    print(f"Wait Condition:       wait_for_instances_pattern = '{ACTIVE_RAINFED_WORKER_PREFIX}'")
    print(f"Target Scenarios:     texas_irrigated_00, texas_rainfed_00")
    print(f"Worker Concurrency:   7 dedicated VMs per scenario (56 vCPUs)")
    print(f"=======================================================\n")

    with tempfile.TemporaryDirectory() as scratch_dir:
        scratch = Path(scratch_dir)

        # 1. Build and stage payloads for texas_irrigated_00
        print("--- Staging Shard Payloads for texas_irrigated_00 ---")
        job_irr_00 = dict(base_job_irr)
        job_irr_00["job_id"] = "texas_irrigated_00"
        job_irr_00["output_name"] = "texas_irrigated_00.csv"
        job_irr_00["max_concurrent_vms"] = 7
        shards_irr = []
        for s in base_job_irr["shards"]:
            sname = s["shard_name"]
            src_uri = f"{SOURCE_IRR_PAYLOAD_DIR}/{sname}.tar.gz"
            dst_uri = f"gs://{BUCKET_NAME}/orchestrator/payloads_texas_00/texas_irrigated_00/{sname}.tar.gz"
            print(f"  Packaging & uploading {sname} for texas_irrigated_00...")
            gcs_path, sha = build_and_upload_shard(
                gcloud=gcloud,
                src_uri=src_uri,
                dst_uri=dst_uri,
                sqx_bytes=irr00_sqx_bytes,
                fingerprint=irr00_fp,
                job_id="texas_irrigated_00",
                shard_name=sname,
                scratch=scratch,
            )
            s_rec = dict(s)
            s_rec["payload_gcs"] = gcs_path
            s_rec["payload_sha256"] = sha
            s_rec["payload_fingerprint"] = irr00_fp
            s_rec["output_name"] = f"texas_irrigated_00_{sname}.csv"
            shards_irr.append(s_rec)
        job_irr_00["shards"] = shards_irr

        # 2. Build and stage payloads for texas_rainfed_00
        print("\n--- Staging Shard Payloads for texas_rainfed_00 ---")
        job_rf_00 = dict(base_job_rf)
        job_rf_00["job_id"] = "texas_rainfed_00"
        job_rf_00["output_name"] = "texas_rainfed_00.csv"
        job_rf_00["max_concurrent_vms"] = 7
        shards_rf = []
        for s in base_job_rf["shards"]:
            sname = s["shard_name"]
            src_uri = f"{SOURCE_RF_PAYLOAD_DIR}/{sname}.tar.gz"
            dst_uri = f"gs://{BUCKET_NAME}/orchestrator/payloads_texas_00/texas_rainfed_00/{sname}.tar.gz"
            print(f"  Packaging & uploading {sname} for texas_rainfed_00...")
            gcs_path, sha = build_and_upload_shard(
                gcloud=gcloud,
                src_uri=src_uri,
                dst_uri=dst_uri,
                sqx_bytes=rf00_sqx_bytes,
                fingerprint=rf00_fp,
                job_id="texas_rainfed_00",
                shard_name=sname,
                scratch=scratch,
            )
            s_rec = dict(s)
            s_rec["payload_gcs"] = gcs_path
            s_rec["payload_sha256"] = sha
            s_rec["payload_fingerprint"] = rf00_fp
            s_rec["output_name"] = f"texas_rainfed_00_{sname}.csv"
            shards_rf.append(s_rec)
        job_rf_00["shards"] = shards_rf

        # 3. Assemble Orchestrator Plan
        plan = {
            "schema": 1,
            "orchestrator_id": orch_id,
            "orchestrator_short_id": orch_short,
            "instance_name": instance_name,
            "flatten_single_job": False,
            "wait_for_instances_pattern": ACTIVE_RAINFED_WORKER_PREFIX,
            "jobs": [job_irr_00, job_rf_00],
        }

        print("\n=======================================================")
        print("LAUNCHING ORCHESTRATOR VM WITH INSTANCE WAITING PATTERN")
        print("=======================================================")
        result = orchestrator.launch_orchestrator_vm(
            plan=plan,
            project_id=PROJECT_ID,
            region=REGION,
            zone=ZONE,
            orchestrator_machine_type="e2-small",
            orchestrator_timeout_seconds=400000,
            bucket_name=BUCKET_NAME,
            wait_for_orchestrator=False,
        )
        print(f"SUCCESS: Orchestrator VM '{instance_name}' launched!")
        print("Result:", json.dumps(result, indent=2))

        # 4. Update active orchestrators metadata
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
        tracker["texas_00_status"] = "QUEUED_WAITING_FOR_RAINFED_70"
        tracker_path.write_text(json.dumps(tracker, indent=2), encoding="utf-8")
        print(f"Updated {tracker_path.name}")


if __name__ == "__main__":
    main()
