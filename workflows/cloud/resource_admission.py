"""Project-wide cloud admission serialized with a generation-checked GCS lease.

All controllers use the same project admission bucket, independent of result
storage. The tiny lease contains no inputs/results. Failed inspections deny
admission. VM lifetimes still independently bound abandoned workers.
"""
import json
import os
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
try:
    from . import cloud_runner as cli
except ImportError:
    import cloud_runner as cli


@contextmanager
def admit(gcloud, project, region, cpus, max_cpus=28, max_workers=7):
    max_cpus=min(max_cpus,int(os.environ.get('CROPMODEL_MAX_CPUS',max_cpus)))
    max_workers=min(max_workers,int(os.environ.get('CROPMODEL_MAX_WORKERS',max_workers)))
    bucket=os.environ.get('CROPMODEL_ADMISSION_BUCKET',f'dssat-bioenergy-{project}')
    cli.ensure_gcs_bucket(gcloud,bucket,region,project)
    uri=f'gs://{bucket}/admission/{project}.json'
    token=uuid.uuid4().hex
    generation=None
    with tempfile.TemporaryDirectory() as tmp:
        lease=Path(tmp)/'lease.json'
        deadline=time.monotonic()+120
        while True:
            lease.write_text(json.dumps(dict(token=token,expires=time.time()+1800)))
            expected='0'
            created=cli.run_command([gcloud,'storage','cp',str(lease),uri,'--if-generation-match='+expected],check=False)
            if created.returncode:
                description=cli.run_command([gcloud,'storage','objects','describe',uri,'--format=json'])
                info=json.loads(description.stdout)
                old=cli.run_command([gcloud,'storage','cat',uri+'#'+str(info['generation'])])
                if json.loads(old.stdout)['expires']<time.time():
                    created=cli.run_command([gcloud,'storage','cp',str(lease),uri,
                        '--if-generation-match='+str(info['generation'])],check=False)
            if not created.returncode: break
            if time.monotonic()>=deadline: raise RuntimeError('Cloud admission lease busy; retry later')
            time.sleep(2)
        info=json.loads(cli.run_command([gcloud,'storage','objects','describe',uri,'--format=json']).stdout)
        generation=str(info['generation'])
        try:
            response=cli.run_command([gcloud,'compute','instances','list',f'--project={project}',
                '--format=json(name,status,machineType)'])
            if response.returncode: raise RuntimeError('Cannot inspect project capacity')
            instances=json.loads(response.stdout)
            try:
                from .job_controller import machine_cpus
            except ImportError:
                from job_controller import machine_cpus
            active=[v for v in instances if v.get('status') not in ('TERMINATED','SUSPENDED')]
            used=0
            for vm in active:
                machine=vm['machineType'].rsplit('/',1)[-1]
                # Account for lightweight coordinator VMs too.
                used += 2 if machine in ('e2-micro','e2-small','e2-medium') else machine_cpus(machine)
            workers=sum(not v['name'].startswith('cropmodel-orch-') for v in active)
            if used+cpus>max_cpus or workers+1>max_workers:
                raise RuntimeError(f'Project admission denied: {used}+{cpus} vCPUs, {workers}+1 workers')
            yield
        finally:
            if generation:
                cli.run_command([gcloud,'storage','rm',uri,'--if-generation-match='+generation])


def storage_preflight(payload, memory_mb, disk_gb, weather_on_disk=False, results_on_disk=False):
    """Conservative archive expansion preflight; callers declare output/RAM needs."""
    import tarfile
    if memory_mb<=0 or disk_gb<=0: raise ValueError('Positive RAM and disk capacities required')
    declared={}
    with tarfile.open(payload) as tar:
        try:
            if 'analysis.json' in tar.getnames(): declared=json.load(tar.extractfile('analysis.json')).get('resources',{})
            elif 'scenario_meta.json' in tar.getnames():
                meta=json.load(tar.extractfile('scenario_meta.json'))
                if meta.get('run_mode','sequence') in ('sequence','experiment'):
                    manifest=json.load(tar.extractfile('payload_manifest.json'))
                    if not manifest.get('input_quality',{}).get('files'):
                        raise ValueError('Payload lacks shared physical input acceptance; rebuild with the canonical builder')
                declared=meta.get('resource_requirements') or {}
                declared.setdefault('result_bytes',len(meta.get('expected_point_ids',[]))*len(meta.get('treatments',[]))*int(meta.get('expected_rows_per_treatment',1))*6144)
        except (ValueError,KeyError): raise ValueError('Invalid workload resource declaration')
        ram=0;disk=0
        for m in tar.getmembers():
            on_disk=(weather_on_disk and m.name.startswith('weather/'))
            if on_disk: disk+=m.size
            else: ram+=m.size
    result_bytes=int(declared.get('result_bytes',0))
    if declared.get('memory_mb',0)>memory_mb: raise ValueError('Analysis RAM exceeds VM capacity')
    if results_on_disk: disk+=result_bytes
    else: ram+=result_bytes
    if ram>memory_mb*1024**2/2: raise ValueError('Payload exceeds half-RAM working storage; use disk-backed inputs or a larger VM')
    if disk+Path(payload).stat().st_size+5*1024**3>disk_gb*1024**3*.7: raise ValueError('Payload exceeds disk headroom')
    return dict(payload_ram_bytes=ram,payload_disk_bytes=disk,results_on_disk=results_on_disk)


def preflight_vm(gcloud, zone, machine, payload, disk_gb, weather_on_disk=False, results_on_disk=False):
    response=cli.run_command([gcloud,'compute','machine-types','describe',machine,f'--zone={zone}','--format=json'])
    if response.returncode: raise RuntimeError('Cannot inspect VM memory capacity')
    capacity=json.loads(response.stdout)
    result=storage_preflight(payload,int(capacity['memoryMb']),disk_gb,weather_on_disk,results_on_disk)
    return result
