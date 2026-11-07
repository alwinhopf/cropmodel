"""Behavioral failures from the cloud review; no live cloud or Docker calls."""
import csv
import json
import subprocess
import tarfile
import io
from pathlib import Path
from contextlib import contextmanager
import pytest
import artifact_contract as artifacts
import payload_builder as builder
import orchestrator
import resource_admission as admission
import study_workflow as workflow


def result(directory,pid='00000001',trts=(1,),runs=4,group='study',fingerprint='payload',phase_count=4):
    directory.mkdir(parents=True,exist_ok=True);path=directory/'rows.csv'
    rows=[dict(point_id=pid,treatment=t,run_number=r,sequence_phase=(r-1)%phase_count+1,
        cloud_schema=3,status='SUCCESS',payload_fingerprint=fingerprint) for t in trts for r in range(1,runs+1)]
    with path.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    comp=dict(status='SUCCESS',cloud_schema=3,run_mode='sequence',treatments=list(trts),
        expected_rows_per_treatment=runs,sequence_start=1,sequence_end=phase_count,
        fingerprint=fingerprint,study_fingerprint=group,expected_point_ids=[pid],successful_point_ids=[pid],
        output_name='rows.csv',output_sha256=artifacts.sha256_file(path),failures=[])
    (directory/'completion.json').write_text(json.dumps(comp))
    return comp


@pytest.mark.parametrize('damage',['row','phase','fingerprint','checksum','point'])
def test_reject_corrupt_completed_results(tmp_path,damage):
    comp=result(tmp_path)
    path=tmp_path/'rows.csv'
    if damage=='row': path.write_text('\n'.join(path.read_text().splitlines()[:-1])+'\n')
    if damage=='phase': path.write_text(path.read_text().replace(',4,4,3,',',4,1,3,'))
    if damage=='fingerprint': comp['fingerprint']='other'
    if damage=='point': comp['expected_point_ids']=['00000002'];comp['successful_point_ids']=['00000002']
    if damage!='checksum': comp['output_sha256']=artifacts.sha256_file(path)
    else: comp['output_sha256']='wrong'
    (tmp_path/'completion.json').write_text(json.dumps(comp))
    with pytest.raises(ValueError): artifacts.validate_completion(tmp_path)


def test_merge_rejects_mixed_studies_and_preserves_target(tmp_path):
    a,b=tmp_path/'a',tmp_path/'b'
    result(a); result(b,pid='00000002',group='different')
    target=tmp_path/'final.csv';target.write_text('historical')
    with pytest.raises(ValueError,match='Incompatible'): builder.merge_shard_results([a,b],target)
    assert target.read_text()=='historical'
    result(b,pid='00000002',fingerprint='other-shard')
    report=builder.merge_shard_results([a,b],target,expected_point_ids=['00000001','00000002'])
    assert report['status']=='SUCCESS'
    artifacts.validate_completion(tmp_path)


def test_download_failure_never_cleans_cloud(monkeypatch,tmp_path):
    calls=[]
    monkeypatch.setattr(orchestrator.cli,'find_gcloud_binary',lambda:'fake')
    monkeypatch.setattr(orchestrator,'orchestrator_status',lambda *a,**k:dict(status='DONE',jobs={}))
    def fail(cmd,**kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd,1,'','failed transfer')
    monkeypatch.setattr(orchestrator.cli,'run_command',fail)
    with pytest.raises(RuntimeError,match='download failed'):
        orchestrator.collect_orchestrator_results('id',tmp_path,project_id='p',cleanup_cloud=True)
    assert not any('rm' in cmd for cmd in calls)


def test_missing_publication_never_cleans_cloud(monkeypatch,tmp_path):
    calls=[]
    monkeypatch.setattr(orchestrator.cli,'find_gcloud_binary',lambda:'fake')
    monkeypatch.setattr(orchestrator,'orchestrator_status',lambda *a,**k:dict(status='DONE',jobs={'job':dict(status='DONE')}))
    monkeypatch.setattr(orchestrator.cli,'run_command',lambda cmd,**kw:(calls.append(cmd) or subprocess.CompletedProcess(cmd,0,'','')))
    with pytest.raises(FileNotFoundError): orchestrator.collect_orchestrator_results('id',tmp_path,project_id='p',cleanup_cloud=True)
    assert not any('rm' in cmd for cmd in calls)


def test_publication_requires_all_artifacts(tmp_path):
    comp=result(tmp_path)
    extra=tmp_path/'provenance.json';extra.write_text('{}')
    doc=dict(jobs={'job':dict(directory='.',fingerprint=comp['fingerprint'],files=artifacts.inventory(tmp_path))})
    (tmp_path/'publication.json').write_text(json.dumps(doc))
    artifacts.verify_publication(tmp_path,{'job':{}})
    extra.unlink()
    with pytest.raises(ValueError): artifacts.verify_publication(tmp_path,{'job':{}})


@pytest.mark.parametrize('failure',['capacity','inspection','exception','healthy'])
def test_admission_releases_generation_bound_lease(monkeypatch,failure):
    calls=[]
    monkeypatch.setattr(admission.cli,'ensure_gcs_bucket',lambda *a:'gs://shared')
    def fake(cmd,**kw):
        calls.append(cmd)
        out=''
        if 'describe' in cmd: out=json.dumps(dict(generation='7'))
        if cmd[1:4]==['compute','instances','list']:
            if failure=='inspection': return subprocess.CompletedProcess(cmd,1,'','denied')
            out=json.dumps([dict(name='existing',status='RUNNING',machineType='c2d-highcpu-16')])
        return subprocess.CompletedProcess(cmd,0,out,'')
    monkeypatch.setattr(admission.cli,'run_command',fake)
    if failure=='healthy':
        with admission.admit('fake','p','region',4): pass
    else:
        with pytest.raises(RuntimeError):
            with admission.admit('fake','p','region',16 if failure=='capacity' else 4):
                if failure=='exception': raise RuntimeError('launch failed')
    assert any('rm' in cmd and '--if-generation-match=7' in cmd for cmd in calls)


def test_storage_rejects_unbounded_analysis(tmp_path):
    path=tmp_path/'payload.tar.gz'
    data=json.dumps(dict(resources=dict(memory_mb=9000,result_bytes=1024))).encode()
    with tarfile.open(path,'w:gz') as tar:
        m=tarfile.TarInfo('analysis.json');m.size=len(data);tar.addfile(m,io.BytesIO(data))
    with pytest.raises(ValueError,match='RAM exceeds'): admission.storage_preflight(path,2048,30)


def plan(source):
    resource=dict(memory_mb=1024,result_bytes=1024,boot_disk_gb=30,machine_type='c2d-highcpu-2')
    return dict(schema=1,study='bioenergy',stages=[
      dict(id='validate',kind='validation',image='example/image@sha256:'+'a'*64,command=['/usr/bin/python3','app.py'],
           files={'source.txt':source},outputs=['validated.csv'],resources=resource),
      dict(id='compare',kind='analysis',needs=['validate'],image='example/image@sha256:'+'b'*64,
           command=['/usr/bin/python3','compare.py'],outputs=['comparison.csv'],resources=resource)])


def test_workflow_reuse_tracks_inputs_outputs_and_dependencies(tmp_path):
    source=tmp_path/'input';source.write_text('first');spec=plan(source);calls=[]
    def execute(stage,files,directory):
        calls.append(stage['id'])
        content=''.join(p.read_text() for p in files.values())
        for name in stage['outputs']: (directory/name).write_text(content+stage['id'])
    root=tmp_path/'run'
    workflow.run_workflow(spec,root,execute);workflow.run_workflow(spec,root,execute)
    assert calls==['validate','compare']
    source.write_text('changed');workflow.run_workflow(spec,root,execute)
    assert calls==['validate','compare','validate','compare']
    state=json.loads((root/'workflow.json').read_text());(Path(state['stages']['compare']['directory'])/'comparison.csv').write_text('corrupt');workflow.run_workflow(spec,root,execute)
    assert calls[-1]=='compare' and len(calls)==5


def test_workflow_failure_blocks_analysis(tmp_path):
    source=tmp_path/'input';source.write_text('data');calls=[]
    def fail(stage,*args): calls.append(stage['id']);raise RuntimeError('scientific validation failed')
    with pytest.raises(RuntimeError): workflow.run_workflow(plan(source),tmp_path/'run',fail)
    assert calls==['validate']


def test_workflow_rejects_mutable_environment_and_bad_dependencies(tmp_path):
    source=tmp_path/'input';source.write_text('data');spec=plan(source)
    spec['stages'][0]['image']='image:latest'
    with pytest.raises(ValueError,match='immutable'): workflow.validate_workflow(spec)
    spec=plan(source);spec['stages'][0]['needs']=['compare']
    with pytest.raises(ValueError,match='Dependencies'): workflow.validate_workflow(spec)
