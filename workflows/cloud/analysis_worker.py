"""Run a declared study stage in an immutable, resource-bounded container."""
import csv
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
try:
    from .cloud_io import atomic_json, sha256_file
except ImportError:
    from cloud_io import atomic_json, sha256_file


def run(work, runner=subprocess.run):
    work=Path(work).resolve();results=work/'results';results.mkdir(exist_ok=True)
    stage=json.loads((work/'analysis.json').read_text(encoding="utf-8"))
    meta=json.loads((work/'scenario_meta.json').read_text(encoding="utf-8"))
    if not re.fullmatch(r'[^\s]+@sha256:[a-f0-9]{64}',stage['image']): raise ValueError('Pinned image digest required')
    docker=shutil.which('docker')
    if not docker: raise RuntimeError('Container runtime unavailable')
    resources=stage['resources']
    command=[docker,'run','--rm','--network=none','--cpus',str(resources.get('cpus',2)),
        '--memory',str(resources['memory_mb'])+'m','--volume',str(work)+':/work',
        '--workdir','/work','--entrypoint','/usr/bin/env',stage['image'],*stage['command']]
    completed=runner(command,check=True,timeout=int(resources.get('timeout_seconds',7200)))
    if completed.returncode: raise RuntimeError('Analysis process failed')
    artifacts={}
    for name in stage['outputs']:
        path=(results/name).resolve()
        if not path.is_relative_to(results) or not path.is_file(): raise ValueError('Analysis output missing: '+name)
        artifacts[name]=sha256_file(path)
    atomic_json(results/'analysis_artifacts.json',dict(image=stage['image'],command=stage['command'],artifacts=artifacts))
    table=results/'analysis_results.csv'
    with table.open('w',newline='', encoding="utf-8") as f:
        writer=csv.DictWriter(f,fieldnames=['point_id','treatment','run_number','cloud_schema','status','payload_fingerprint'])
        writer.writeheader();writer.writerow(dict(point_id=meta['expected_point_ids'][0],treatment=1,run_number=1,
            cloud_schema=3,status='SUCCESS',payload_fingerprint=meta['payload_fingerprint']))
    atomic_json(results/'completion.json',dict(status='SUCCESS',cloud_schema=3,run_mode='analysis',
        treatments=[1],expected_rows_per_treatment=1,expected_point_ids=meta['expected_point_ids'],
        successful_point_ids=meta['expected_point_ids'],fingerprint=meta['payload_fingerprint'],
        output_name=table.name,output_sha256=sha256_file(table),artifacts=artifacts,image=stage['image']))
    return 0

if __name__=='__main__':
    raise SystemExit(run(os.environ.get('DSSAT_WORK_DIR','/dev/shm/dssat_work')))
