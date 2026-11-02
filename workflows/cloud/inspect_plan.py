import json
import tarfile
import subprocess
import os

bundle_name = "orchestrator_bundle.tar.gz"
if not os.path.exists(bundle_name):
    cmd = ["gcloud.cmd", "storage", "cp", "gs://dssat-bioenergy-project-62485079-bc1e-47a8-bc1/orchestrator/subfield_queue_c31e1a8f6837/staging/orchestrator_bundle.tar.gz", bundle_name]
    subprocess.run(cmd, check=True)

with tarfile.open(bundle_name, "r:gz") as tar:
    f = tar.extractfile("orchestrator_plan.json")
    plan = json.load(f)

for job in plan.get("jobs", []):
    print(f"Job: {job['job_id']}")
    for s in job.get("shards", []):
        print(f"  {s['shard_name']}: {len(s['point_ids'])} points")




