import io
import json
import subprocess
from pathlib import Path
import pytest
import analysis_worker
import orchestrator
from cloud_io import sha256_file
from artifact_contract import validate_completion
from test_reliability_fixes import result


def test_analysis_worker_pins_container_and_verifies_outputs(tmp_path,monkeypatch):
    work=tmp_path;resources=dict(memory_mb=512,cpus=2,timeout_seconds=10)
    spec=dict(image='image@sha256:'+'a'*64,command=['/usr/bin/python3','script.py'],outputs=['answer.csv'],resources=resources)
    (work/'analysis.json').write_text(json.dumps(spec))
    (work/'scenario_meta.json').write_text(json.dumps(dict(expected_point_ids=['analysis'],payload_fingerprint='payload')))
    monkeypatch.setattr(analysis_worker.shutil,'which',lambda name:'/usr/bin/docker')
    calls=[]
    def runner(cmd,**kw):
        calls.append(cmd);(work/'results/answer.csv').write_text('validated output')
        return subprocess.CompletedProcess(cmd,0)
    assert analysis_worker.run(work,runner)==0
    comp=validate_completion(work/'results')
    assert comp['image']==spec['image']
    assert '--network=none' in calls[0] and '--memory' in calls[0]
    (work/'results/answer.csv').write_text('changed')
    with pytest.raises(ValueError,match='artifact'): validate_completion(work/'results')


def test_single_job_failure_to_publish_never_marks_done(tmp_path,monkeypatch):
    work=tmp_path/'work';work.mkdir();payload=tmp_path/'payload';payload.write_bytes(b'archive')
    job=dict(job_id='job',mode='single',payload_gcs='gs://bucket/payload.tar.gz',payload_sha256=sha256_file(payload),
        run_cmd='worker',region='r',zone='r-a',machine_type='c2d-highcpu-2',timeout_seconds=60,store_results_in_cloud=True)
    plan=dict(orchestrator_id='orch_123',orchestrator_short_id='123',instance_name='orch',project_id='p',
        bucket='gs://bucket',bucket_name='bucket',flatten_single_job=True,jobs=[job])
    path=work/'plan.json';path.write_text(json.dumps(plan));statuses=[]
    monkeypatch.setattr(orchestrator.cli,'find_gcloud_binary',lambda:'fake')
    def cloud(cmd,**kw):
        if cmd[1:3]==['storage','cp'] and cmd[3].startswith('gs://'):
            Path(cmd[4]).write_bytes(payload.read_bytes())
        if cmd[1:3]==['storage','cp'] and cmd[4].endswith('status.json'):
            statuses.append(json.loads(Path(cmd[3]).read_text())['status'])
        code=1 if cmd[1:3]==['storage','rsync'] else 0
        return subprocess.CompletedProcess(cmd,code,'','publication failed')
    monkeypatch.setattr(orchestrator.cli,'run_command',cloud)
    def worker(**kw): result(Path(kw['output_dir']));return 0
    monkeypatch.setattr(orchestrator.controller,'submit_job',worker)
    with pytest.raises(RuntimeError,match='publication'): orchestrator.execute_orchestrator_plan(path)
    assert statuses[-1]=='ERROR' and 'DONE' not in statuses


def test_detached_requires_storage_opt_in_before_cloud_calls(monkeypatch):
    calls=[]
    monkeypatch.setattr(orchestrator.cli,'find_gcloud_binary',lambda:(calls.append('cloud') or 'fake'))
    with pytest.raises(ValueError,match='explicit'):
        orchestrator.launch_orchestrator_vm(plan={'jobs':[dict(store_results_in_cloud=False)]})
    assert calls==[]
