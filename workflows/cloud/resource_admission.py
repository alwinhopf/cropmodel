"""Project-wide cloud admission serialized with a generation-checked GCS lease.

All controllers use the same project admission bucket, independent of result
storage. The tiny lease contains no inputs/results. Failed inspections deny
admission. VM lifetimes still independently bound abandoned workers.
"""
import json
import os
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
try:
    from . import cloud_runner as cli
except ImportError:
    import cloud_runner as cli

_LOCAL_ADMISSION_LOCK = threading.Lock()


def resolve_quota(max_cpus=None, max_workers=None):
    default_cpus = int(os.environ.get('CROPMODEL_QUOTA_CPUS', '28'))
    default_workers = int(os.environ.get('CROPMODEL_QUOTA_WORKERS', '7'))
    budget_cpus = int(max_cpus) if max_cpus is not None else default_cpus
    budget_workers = int(max_workers) if max_workers is not None else default_workers
    resolved_cpus = min(budget_cpus, int(os.environ.get('CROPMODEL_MAX_CPUS', budget_cpus)))
    resolved_workers = min(budget_workers, int(os.environ.get('CROPMODEL_MAX_WORKERS', budget_workers)))
    return resolved_cpus, resolved_workers


@contextmanager
def admit(gcloud, project, region, cpus, max_cpus=None, max_workers=None, lease_wait_seconds=None,
          provider="gcp", **oci_kwargs):
    if provider == "oci":
        try:
            from .oci_provider import oci_admit
        except ImportError:
            from oci_provider import oci_admit
        with oci_admit(
            gcloud, project, cpus,
            max_cpus=max_cpus, max_workers=max_workers,
            lease_wait_seconds=lease_wait_seconds, **oci_kwargs,
        ):
            yield
        return
    max_cpus, max_workers = resolve_quota(max_cpus=max_cpus, max_workers=max_workers)
    wait_seconds = int(lease_wait_seconds if lease_wait_seconds is not None else os.environ.get('CROPMODEL_LEASE_WAIT_SECONDS', '600'))
    bucket=os.environ.get('CROPMODEL_ADMISSION_BUCKET',f'cropmodel-{project}')
    cli.ensure_gcs_bucket(gcloud,bucket,region,project)
    uri=f'gs://{bucket}/admission/{project}.json'
    token=uuid.uuid4().hex
    generation=None
    with _LOCAL_ADMISSION_LOCK:
        with tempfile.TemporaryDirectory() as tmp:
            lease=Path(tmp)/'lease.json'
            deadline=time.monotonic()+wait_seconds
            while True:
                lease.write_text(json.dumps(dict(token=token,expires=time.time()+1800)), encoding="utf-8")
                expected='0'
                created=cli.run_command([gcloud,'storage','cp',str(lease),uri,'--if-generation-match='+expected],check=False)
                if created.returncode:
                    description=cli.run_command([gcloud,'storage','objects','describe',uri,'--format=json'],check=False)
                    if description.returncode==0 and description.stdout.strip():
                        try:
                            info=json.loads(description.stdout)
                            gen=info.get('generation')
                            if gen is not None:
                                old=cli.run_command([gcloud,'storage','cat',uri+'#'+str(gen)],check=False)
                                if old.returncode==0 and old.stdout.strip():
                                    old_doc=json.loads(old.stdout)
                                    if float(old_doc.get('expires',0))<time.time():
                                        created=cli.run_command([gcloud,'storage','cp',str(lease),uri,
                                            '--if-generation-match='+str(gen)],check=False)
                        except (ValueError,TypeError,KeyError):
                            pass
                if not created.returncode: break
                if time.monotonic()>=deadline: raise RuntimeError('Cloud admission lease busy; retry later')
                time.sleep(2)
            described=cli.run_command([gcloud,'storage','objects','describe',uri,'--format=json'],check=False)
            if described.returncode or not described.stdout.strip():
                raise RuntimeError('Cannot confirm cloud admission lease generation')
            info=json.loads(described.stdout)
            generation=str(info['generation'])
            try:
                response=cli.run_command([gcloud,'compute','instances','list',f'--project={project}',
                    '--format=json(name,status,machineType)'],check=False)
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
                    used += 2 if machine in ('e2-micro','e2-small','e2-medium') else machine_cpus(machine, enforce_budget=False)
                workers=sum(not v['name'].startswith('cropmodel-orch-') for v in active)
                if used+cpus>max_cpus or workers+1>max_workers:
                    raise RuntimeError(f'Project admission denied: {used}+{cpus} vCPUs, {workers}+1 workers')
                yield
            finally:
                if generation:
                    cli.run_command([gcloud,'storage','rm',uri,'--if-generation-match='+generation],check=False)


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


def preflight_vm(gcloud, zone, machine, payload, disk_gb, weather_on_disk=False, results_on_disk=False,
                 provider="gcp", ocpus=None, memory_gb=None):
    if provider == "oci":
        try:
            from .oci_provider import oci_preflight_vm
        except ImportError:
            from oci_provider import oci_preflight_vm
        return oci_preflight_vm(
            machine, payload, disk_gb,
            weather_on_disk=weather_on_disk, results_on_disk=results_on_disk,
            ocpus=ocpus, memory_gb=memory_gb,
        )
    response=cli.run_command([gcloud,'compute','machine-types','describe',machine,f'--zone={zone}','--format=json'])
    if response.returncode: raise RuntimeError('Cannot inspect VM memory capacity')
    capacity=json.loads(response.stdout)
    result=storage_preflight(payload,int(capacity['memoryMb']),disk_gb,weather_on_disk,results_on_disk)
    return result
