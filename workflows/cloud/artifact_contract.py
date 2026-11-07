"""Streaming scientific coverage checks shared by collection, reuse and merging."""
from __future__ import annotations
import csv
import json
from pathlib import Path
try:
    from .cloud_io import sha256_file
except ImportError:
    from cloud_io import sha256_file


def validate_completion(directory, expected_fingerprint=None, expected_points=None):
    directory = Path(directory)
    comp = json.loads((directory / 'completion.json').read_text(encoding='utf-8'))
    if comp.get('status') != 'SUCCESS' or comp.get('cloud_schema') != 3:
        raise ValueError('Output is not a complete current-schema result')
    name = comp.get('output_name', '')
    if not name or Path(name).name != name:
        raise ValueError('Invalid output filename')
    path = directory / name
    if not path.is_file() or sha256_file(path) != comp.get('output_sha256'):
        raise ValueError('Output checksum mismatch')
    fingerprint = comp.get('fingerprint')
    if not fingerprint or (expected_fingerprint is not None and fingerprint != expected_fingerprint):
        raise ValueError('Output fingerprint mismatch or missing')
    expected = comp.get('expected_point_ids', [])
    successful = comp.get('successful_point_ids', [])
    if not expected or len(set(expected)) != len(expected) or sorted(successful) != sorted(expected):
        raise ValueError('Incomplete point coverage')
    if expected_points is not None and sorted(expected_points) != sorted(expected):
        raise ValueError('Output points do not match planned points')
    expected_set=set(expected)
    treatments = comp.get('treatments', [])
    n = comp.get('expected_rows_per_treatment')
    mode = comp.get('run_mode', 'sequence')
    if mode not in ('tasks','analysis') and (not treatments or len(set(treatments)) != len(treatments) or not isinstance(n,int) or n < 1):
        raise ValueError('Invalid treatment coverage declaration')
    seen = set()
    current = None
    keys = set()
    phases = {}
    def finish():
        if current is None: return
        if mode not in ('tasks','analysis'):
            wanted = {(int(t),r) for t in treatments for r in range(1,n+1)}
            if keys != wanted: raise ValueError('Incomplete treatment/run coverage')
            if mode=='sequence':
                start,end=int(comp.get('sequence_start',1)),int(comp.get('sequence_end',6))
                count=end-start+1
                if count<1 or n%count or phases!={(int(t),p):n//count for t in treatments for p in range(start,end+1)}:
                    raise ValueError('Incomplete sequence-phase coverage')
    with path.open(newline='',encoding='utf-8-sig') as stream:
        for row in csv.DictReader(stream):
            pid = row['point_id']
            if pid != current:
                finish()
                if pid in seen: raise ValueError('Non-contiguous or duplicate point blocks')
                if pid not in expected_set: raise ValueError('Unexpected output point')
                seen.add(pid); current=pid; keys=set(); phases={}
            if row.get('status') != 'SUCCESS' or int(row.get('cloud_schema',0)) != 3:
                raise ValueError('Invalid output row status/schema')
            if row.get('payload_fingerprint',fingerprint) not in [fingerprint] + comp.get('shard_fingerprints',[]):
                raise ValueError('Row payload identity mismatch')
            key=(int(row.get('treatment',1)),int(row.get('run_number',1)))
            if key in keys: raise ValueError('Duplicate row key')
            keys.add(key)
            if mode=='sequence':
                phase=int(row.get('sequence_phase') or 0)
                phases[(key[0],phase)]=phases.get((key[0],phase),0)+1
    finish()
    if seen != set(expected): raise ValueError('Missing output point rows')
    for name,sha in comp.get('artifacts',{}).items():
        path=(directory/name).resolve()
        if not path.is_relative_to(directory.resolve()) or not path.is_file() or sha256_file(path)!=sha:
            raise ValueError('Analysis artifact checksum mismatch')
    return comp


def inventory(directory):
    directory=Path(directory)
    return {p.relative_to(directory).as_posix(): sha256_file(p) for p in sorted(directory.rglob('*'))
            if p.is_file() and not p.is_symlink() and not p.name.endswith('.tmp') and p.name!='publication.json'}


def verify_publication(directory, jobs):
    directory=Path(directory)
    doc=json.loads((directory/'publication.json').read_text(encoding='utf-8'))
    if set(doc.get('jobs',{})) != set(jobs): raise ValueError('Publication does not cover all planned jobs')
    for job, rec in doc['jobs'].items():
        root=(directory/rec['directory']).resolve()
        if not root.is_relative_to(directory.resolve()): raise ValueError('Unsafe publication directory')
        for name,digest in rec['files'].items():
            p=(root/name).resolve()
            if not p.is_relative_to(root) or not p.is_file() or sha256_file(p)!=digest:
                raise ValueError('Incomplete or corrupt published artifact: '+name)
        validate_completion(root, rec['fingerprint'])
    return doc
