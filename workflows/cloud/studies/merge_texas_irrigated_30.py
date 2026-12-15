#!/usr/bin/env python3
"""
Merge the 7 completed shards of texas_irrigated_30 and upload final results to GCS.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

cloud_dir = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _site as site  # noqa: E402
sys.path.insert(0, str(cloud_dir))
sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

try:
    from . import cloud_runner as cli
except ImportError:
    import cloud_runner as cli
from payload_builder import merge_shard_results

PROJECT_ID = site.PROJECT_ID
BUCKET_NAME = site.BUCKET_NAME
ORCH_ID = "subfield_queue_c31e1a8f6837"
JOB_ID = "texas_irrigated_30"

gcloud = cli.find_gcloud_binary()

with tempfile.TemporaryDirectory() as tmp_str:
    tmp = Path(tmp_str)
    job_dir = tmp / JOB_ID
    shards_dir = job_dir / "shards"
    shards_dir.mkdir(parents=True)

    print(f"Downloading 7 completed shard artifacts for {JOB_ID} from GCS...")
    for i in range(1, 8):
        sname = f"shard_{i:03d}_of_007"
        sdir = shards_dir / sname
        sdir.mkdir(parents=True)
        gcs_shard = f"gs://{BUCKET_NAME}/orchestrator/{ORCH_ID}/results/{JOB_ID}/shards/{sname}"
        csv_file = f"{JOB_ID}_{sname}.csv"
        print(f"  Fetching {sname}...")
        cli.run_command([gcloud, "storage", "cp", f"{gcs_shard}/{csv_file}", str(sdir / csv_file)])
        cli.run_command([gcloud, "storage", "cp", f"{gcs_shard}/completion.json", str(sdir / "completion.json")])

    # Load expected points from inspect_plan
    try:
        from . import inspect_plan
    except ImportError:
        import inspect_plan
    plan = inspect_plan.get_plan() if hasattr(inspect_plan, "get_plan") else None
    if not plan:
        import tarfile
        with tarfile.open("orchestrator_bundle.tar.gz", "r:gz") as tf:
            plan = json.load(tf.extractfile("orchestrator_plan.json"))

    job = next(j for j in plan["jobs"] if j["job_id"] == JOB_ID)
    expected_point_ids = job["expected_point_ids"]

    ordered_dirs = [shards_dir / f"shard_{i:03d}_of_007" for i in range(1, 8)]
    final_csv = job_dir / f"{JOB_ID}.csv"
    comp_json = job_dir / "completion.json"

    print("Merging shards...")
    res = merge_shard_results(ordered_dirs, final_csv, comp_json, expected_point_ids=expected_point_ids)
    print("Merge result status:", res.get("status"))
    print(f"Total points: {res.get('total_points')}, successful points: {res.get('successful_points')}")

    if res.get("status") == "SUCCESS":
        print(f"Uploading merged {JOB_ID}.csv and completion.json to GCS...")
        gcs_dest = f"gs://{BUCKET_NAME}/orchestrator/{ORCH_ID}/results/{JOB_ID}/"
        cli.run_command([gcloud, "storage", "cp", str(final_csv), f"{gcs_dest}{JOB_ID}.csv"])
        cli.run_command([gcloud, "storage", "cp", str(comp_json), f"{gcs_dest}completion.json"])
        print(f"SUCCESS: {JOB_ID} is 100% complete and published to GCS!")
    else:
        print("ERROR: Merge incomplete:", res)
        sys.exit(1)
