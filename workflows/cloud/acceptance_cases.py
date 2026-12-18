"""Offline preparation and numerical verification for Linux cloud acceptance.

No submission occurs here. Input data and model sources must be explicitly
provided; acceptance artifacts are written into a fresh directory.
"""
import argparse
import json
from pathlib import Path
try:
    from .payload_builder import build_payload, write_payload, build_sharded_payloads
    from .cloud_io import atomic_json, sha256_file
    from .artifact_contract import validate_completion
except ImportError:
    from payload_builder import build_payload, write_payload, build_sharded_payloads
    from cloud_io import atomic_json, sha256_file
    from artifact_contract import validate_completion


def prepare(cases, output):
    output=Path(output);output.mkdir(parents=True,exist_ok=False)
    expected={'seasonal':('experiment',1),'subfield_four_phase':('sequence',4),'bioenergy_six_phase':('sequence',6)}
    if set(cases)!=set(expected): raise ValueError('Provide seasonal, four-phase and six-phase acceptance cases')
    records={}
    for name,(mode,phases) in expected.items():
        kwargs=dict(cases[name]); points=kwargs.get('point_ids',[])
        if not 1<=len(points)<=3: raise ValueError('Acceptance cases require 1–3 explicit point IDs')
        if kwargs.get('run_mode')!=mode or (mode=='sequence' and (kwargs.get('sequence_start')!=1 or kwargs.get('sequence_end')!=phases)):
            raise ValueError('Wrong acceptance run mode or phase range')
        directory=output/name;directory.mkdir()
        mapping,manifest,meta=build_payload(**kwargs)
        payload=directory/'baseline.tar.gz';write_payload(payload,mapping,manifest,meta)
        shards=build_sharded_payloads(directory/'shards',min(2,len(points)),**kwargs)
        records[name]=dict(payload=str(payload.resolve()),sha256=sha256_file(payload),
            fingerprint=meta['payload_fingerprint'],expected_point_ids=points,shards=shards,
            checks=['linux_build','all_treatments_phases','forced_interruption_checkpoint_restore',
                    'shard_merge','local_cloud_numerical_comparison','verified_collection','bounded_cleanup'])
    atomic_json(output/'acceptance_plan.json',dict(schema=1,status='prepared_not_executed',cases=records))
    return records


def compare(local_csv, cloud_directory, metrics, atol=1e-6, rtol=1e-6):
    import numpy as np
    import pandas as pd
    if not metrics or len(set(metrics)) != len(metrics):
        raise ValueError('Provide distinct scientific acceptance metrics')
    if not np.isfinite([atol, rtol]).all() or atol < 0 or rtol < 0:
        raise ValueError('Acceptance tolerances must be finite and nonnegative')
    completion=validate_completion(cloud_directory)
    local=pd.read_csv(local_csv,dtype={'point_id':str})
    cloud=pd.read_csv(Path(cloud_directory)/completion['output_name'],dtype={'point_id':str})
    keys=['point_id','treatment','run_number','crop_code']
    for frame in [local,cloud]:
        if not set(keys+metrics)<=set(frame): raise ValueError('Missing acceptance metrics or scientific keys')
        if frame.duplicated(keys).any(): raise ValueError('Duplicate acceptance keys')
    paired=local.merge(cloud,on=keys,how='outer',suffixes=('_local','_cloud'),indicator=True,validate='one_to_one')
    if not paired._merge.eq('both').all(): raise ValueError('Local/cloud domains differ')
    differences={}
    for col in metrics:
        a=pd.to_numeric(paired[col+'_local'],errors='raise').to_numpy(float)
        b=pd.to_numeric(paired[col+'_cloud'],errors='raise').to_numpy(float)
        if not np.isfinite(a).all() or not np.isfinite(b).all():
            raise ValueError('Missing or nonfinite acceptance metric: '+col)
        if not np.isclose(a,b,atol=atol,rtol=rtol).all(): raise ValueError('Numerical acceptance failed: '+col)
        finite=np.isfinite(a)&np.isfinite(b)
        differences[col]=float(np.max(np.abs(a[finite]-b[finite]))) if finite.any() else None
    return dict(status='passed',rows=len(paired),max_absolute_difference=differences,atol=atol,rtol=rtol)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--cases',required=True,type=Path);p.add_argument('--output-dir',required=True,type=Path)
    a=p.parse_args();print(json.dumps(prepare(json.loads(a.cases.read_text(encoding="utf-8")),a.output_dir),indent=2))

if __name__=='__main__': main()
