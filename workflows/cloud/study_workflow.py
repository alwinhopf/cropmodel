"""Versioned workflow contract for gridded simulation and dependent study analysis.

Planning is offline. Execution is explicit; each stage runs on a bounded worker.
Analysis uses a digest-pinned container and declared code/input artifacts. R uses
this same operational CLI. Scientific algorithms remain in study repositories.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
try:
    from .cloud_io import atomic_json, sha256_file
except ImportError:
    from cloud_io import atomic_json, sha256_file
try:
    from .artifact_contract import validate_completion, inventory
except ImportError:
    from artifact_contract import validate_completion, inventory


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()


def validate_workflow(spec):
    if spec.get('schema')!=1 or spec.get('study') not in ('gridded','subfield','bioenergy'):
        raise ValueError('Unsupported workflow schema/study')
    known=set()
    for stage in spec.get('stages',[]):
        sid=stage.get('id','')
        if not re.fullmatch('[a-z][a-z0-9_]{0,60}',sid) or sid in known: raise ValueError('Invalid or duplicate stage id')
        if not set(stage.get('needs',[]))<=known: raise ValueError('Dependencies must precede their stage')
        if stage.get('kind') not in ('simulation','validation','analysis'): raise ValueError('Unknown workflow stage')
        for name in stage.get('outputs',[]):
            if Path(name).is_absolute() or '..' in Path(name).parts: raise ValueError('Unsafe output path')
        resources=stage.get('resources',{})
        cloud_cfg=stage.get('cloud',{})
        stage_provider=cloud_cfg.get('provider','gcp')
        try:
            from .job_controller import validate_resources
            from .oci_provider import OCI_DEFAULT_SHARDED_MACHINE
        except ImportError:
            from job_controller import validate_resources
            from oci_provider import OCI_DEFAULT_SHARDED_MACHINE
        default_machine=OCI_DEFAULT_SHARDED_MACHINE if stage_provider=='oci' else 'c2d-highcpu-4'
        validate_resources(
            resources.get('machine_type',default_machine),
            int(resources.get('max_concurrent_vms',1)),
            max_cpus=cloud_cfg.get('max_cpus'),
            max_workers=cloud_cfg.get('max_workers'),
            provider=stage_provider,
            ocpus=cloud_cfg.get('ocpus'),
            memory_gb=cloud_cfg.get('memory_gb'),
        )
        for key in ('memory_mb','result_bytes','boot_disk_gb'):
            if not isinstance(resources.get(key),int) or resources[key]<=0: raise ValueError('Declare positive '+key)
        if stage['kind']!='simulation':
            if not re.fullmatch(r'[^\s]+@sha256:[a-f0-9]{64}',stage.get('image','')):
                raise ValueError('Analysis/validation requires an immutable container image digest')
            if not stage.get('command') or not all(isinstance(x,str) for x in stage['command']): raise ValueError('Command must be an argument vector')
            if not stage.get('outputs'): raise ValueError('Declare analysis output artifacts')
        known.add(sid)
    if not known: raise ValueError('Workflow has no stages')
    return spec


def build_analysis_payload(stage, files, output):
    try:
        from .payload_builder import write_payload
    except ImportError:
        from payload_builder import write_payload
    mapping={}
    for name,path in files.items():
        if Path(name).is_absolute() or '..' in Path(name).parts: raise ValueError('Unsafe analysis artifact path')
        path=Path(path)
        if not path.is_file() or path.is_symlink(): raise ValueError('Missing or linked analysis artifact: '+str(path))
        mapping[name]=path
    spec={k:stage[k] for k in ('image','command','outputs','resources')}
    mapping['analysis.json']=json.dumps(spec,sort_keys=True).encode()
    mapping['analysis_worker.py']=Path(__file__).with_name('analysis_worker.py')
    mapping['cloud_io.py']=Path(__file__).with_name('cloud_io.py')
    manifest={'files':{k:sha256_file(v) if isinstance(v,Path) else hashlib.sha256(v).hexdigest() for k,v in mapping.items()},
              'scenario':{'run_mode':'analysis','stage':spec}}
    fingerprint=digest(manifest)
    meta=dict(run_mode='analysis',expected_point_ids=[stage['id']],treatments=[1],
        expected_rows_per_treatment=1,output_name='analysis_results.csv',cloud_schema=3,
        payload_fingerprint=fingerprint,workers=1)
    write_payload(output,mapping,manifest,meta)
    return meta


def run_workflow(spec, output, executor=None):
    """Run a dependency-ordered plan; reuse requires every declared input and output hash."""
    spec=validate_workflow(json.loads(json.dumps(spec,default=str)))
    root=Path(output).resolve();root.mkdir(parents=True,exist_ok=True)
    outputs={};state={'schema':1,'study':spec['study'],'stages':{}}
    for stage in spec['stages']:
        sid=stage['id'];directory=root/sid;directory.mkdir(exist_ok=True)
        files={k:Path(v).resolve() for k,v in stage.get('files',{}).items()}
        for dep in stage.get('needs',[]):
            for name,path in outputs[dep].items(): files['inputs/'+dep+'/'+name]=path
        simulation_fingerprint=None
        if stage['kind']=='simulation':
            try:
                from .payload_builder import build_payload
            except ImportError:
                from payload_builder import build_payload
            _,_,probe=build_payload(**{**stage['build'],'slice_inputs':False,'resource_requirements':stage['resources']})
            simulation_fingerprint=probe['payload_fingerprint']
        identity=digest({'stage':stage,'inputs':{k:sha256_file(v) for k,v in files.items()},
                         'simulation_fingerprint':simulation_fingerprint})
        directory=root/sid/'runs'/identity
        directory.mkdir(parents=True,exist_ok=True)
        record=directory/'stage.json'
        reused=False
        if record.exists():
            previous=json.loads(record.read_text(encoding="utf-8"))
            reused=previous.get('identity')==identity and previous.get('status')=='complete'
            if reused:
                reused=all((directory/name).is_file() and sha256_file(directory/name)==sha for name,sha in previous['outputs'].items())
        if not reused:
            atomic_json(record,dict(status='running',identity=identity))
            try:
                if executor is not None:
                    executor(stage,files,directory)
                else:
                    execute_stage(stage,files,directory)
                if stage['kind']=='simulation':
                    comp=validate_completion(directory)
                    names=[comp['output_name'],'completion.json']
                else: names=stage['outputs']
                for name in names:
                    path=(directory/name).resolve()
                    if not path.is_relative_to(directory) or path.is_symlink(): raise ValueError('Unsafe stage output')
                hashes={name:sha256_file(directory/name) for name in names}
                atomic_json(record,dict(status='complete',identity=identity,outputs=hashes,stage=stage,input_sha256={k:sha256_file(v) for k,v in files.items()}))
            except Exception as exc:
                atomic_json(record,dict(status='failed',identity=identity,error=str(exc)))
                raise
        saved=json.loads(record.read_text(encoding="utf-8"))
        outputs[sid]={name:directory/name for name in saved['outputs']}
        state['stages'][sid]={'status':'complete','identity':identity,'reused':reused,'directory':str(directory)}
        atomic_json(root/'workflow.json',state)
    return state


def execute_stage(stage,files,directory):
    try:
        from .job_controller import submit_job
    except ImportError:
        from job_controller import submit_job
    try:
        from .payload_builder import submit_sharded_job
        from .oci_provider import OCI_DEFAULT_SHARDED_MACHINE
    except ImportError:
        from payload_builder import submit_sharded_job
        from oci_provider import OCI_DEFAULT_SHARDED_MACHINE
    resources=stage['resources']
    cloud=dict(stage.get('cloud',{}))
    default_machine=OCI_DEFAULT_SHARDED_MACHINE if cloud.get('provider','gcp')=='oci' else 'c2d-highcpu-4'
    cloud.update(machine_type=resources.get('machine_type',default_machine),
        boot_disk_gb=resources['boot_disk_gb'],weather_on_disk=True,results_on_disk=True)
    if stage['kind']=='simulation':
        report=submit_sharded_job(output_dir=directory,num_shards=resources.get('shards',1),
            max_concurrent_vms=resources.get('max_concurrent_vms',1),**cloud,**{**stage['build'],'resource_requirements':resources})
        if report['status']!='SUCCESS': raise RuntimeError('Simulation stage incomplete')
    else:
        payload=directory/'analysis_payload.tar.gz'
        build_analysis_payload(stage,files,payload)
        code=submit_job(payload_path=payload,run_cmd='/usr/bin/python3 analysis_worker.py',
            output_dir=directory,resume_dir=directory,poll=True,**cloud)
        if code: raise RuntimeError('Analysis worker failed')
        validate_completion(directory)


def make_study_workflow(study, build, files, image, resources, validation_command,
                        analysis_command, analysis_outputs, cloud=None):
    simulation=dict(id='simulation',kind='simulation',build=build,resources=resources,cloud=cloud or {})
    validation=dict(id='validation',kind='validation',needs=['simulation'],image=image,files=files,
        resources=resources,cloud=cloud or {},command=validation_command,outputs=['validated.csv'])
    analysis=dict(id='analysis',kind='analysis',needs=['simulation','validation'],image=image,files=files,
        resources=resources,cloud=cloud or {},command=analysis_command,outputs=analysis_outputs)
    return validate_workflow(dict(schema=1,study=study,stages=[simulation,validation,analysis]))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--spec',required=True,type=Path)
    p.add_argument('--output-dir',required=True,type=Path)
    p.add_argument('--execute',action='store_true',help='Launch paid cloud workers; omitted means offline validation only')
    a=p.parse_args();spec=json.loads(a.spec.read_text(encoding="utf-8"));validate_workflow(spec)
    if a.execute: print(json.dumps(run_workflow(spec,a.output_dir),indent=2))
    else: print(json.dumps({'status':'validated_plan','study':spec['study'],'stages':[s['id'] for s in spec['stages']]},indent=2))

if __name__=='__main__': main()
