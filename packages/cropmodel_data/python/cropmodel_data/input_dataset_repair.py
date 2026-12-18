"""Manifest-driven, local-only recovery operations for repeatable input repair."""
from pathlib import Path
import hashlib
import io
import json
import os
import re
import tempfile


def _digest(path):
 return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _publish(target, content, evidence, dry_run):
 target=Path(target); digest=hashlib.sha256(content).hexdigest()
 old=target.read_bytes() if target.exists() else None
 report=dict(target=str(target),sha256=digest,changed=old!=content,evidence=evidence,published=False)
 if dry_run or old==content:return report
 target.parent.mkdir(parents=True,exist_ok=True)
 if old is not None:
  h=hashlib.sha256(old).hexdigest();backup=target.with_name(target.name+'.original-'+h)
  if not backup.exists():
   with backup.open('xb') as fh:fh.write(old)
  report['backup']=str(backup)
 log=target.with_name(target.name+'.recovery-'+digest+'.json')
 log.write_text(json.dumps(report,indent=2),encoding='utf-8')
 fd,tmp=tempfile.mkstemp(dir=target.parent);os.close(fd)
 try:
  Path(tmp).write_bytes(content)
  if (target.read_bytes() if target.exists() else None)!=old:raise ValueError('Destination changed during recovery')
  os.replace(tmp,target);report['published']=True
  log.write_text(json.dumps(report,indent=2),encoding='utf-8')
 finally:
  if Path(tmp).exists():Path(tmp).unlink()
 return report


def _profiles(path):
 lines=Path(path).read_text(encoding='utf-8').splitlines(keepends=True)
 starts=[i for i,line in enumerate(lines) if line.startswith('*') and not line.upper().startswith('*SOILS')]
 out={}
 for j,i in enumerate(starts):
  pid=lines[i].split()[0][1:]
  if pid in out:raise ValueError('Duplicate soil ID: '+pid)
  out[pid]=''.join(lines[i:starts[j+1] if j+1<len(starts) else len(lines)])
 return out


def repair_input_dataset(manifest, dry_run=True):
 """Run explicit local operations, returning per-operation errors without hiding failures.

 Manifest is a list of dictionaries; paths and intended IDs are explicit. No glob
 expansion, provider requests or automatic source substitution occurs here.
 """
 from .input_quality import repair_input_quality, audit_input_quality, _layers
 from .soil_validation import _soil_lines_issue
 import pandas as pd
 if isinstance(manifest,(str,Path)):manifest=json.loads(Path(manifest).read_text(encoding="utf-8"))
 if not isinstance(manifest,list):raise ValueError('Manifest must be a list')
 reports=[]
 for task in manifest:
  try:
   op=task['operation']
   if op=='repair':
    report=repair_input_quality(task['path'],task['kind'],policy=task['policy'],in_place=True,dry_run=dry_run)
   elif op=='weather_copy_or_overlay':
    from .weather_repair import _parse_wth,_write_wth
    source=Path(task['source']);evidence={'source':str(source),'source_sha256':_digest(source)}
    with tempfile.TemporaryDirectory() as td:
     stage=Path(td)/source.name
     r=repair_input_quality(source,'weather',stage,policy=task.get('policy',{}))
     if not r['after']['valid']:raise ValueError('Donor weather fails QA')
     evidence['repairs']=r['changes']
     if task.get('rain_source') or task.get('rain_csv'):
      rain=Path(task.get('rain_source') or task['rain_csv']);lines,h,_,data,status=_parse_wth(stage)
      if task.get('rain_csv'):
       donor=pd.read_csv(rain,dtype={'DATE':str});ds='ok'
      else:
       _,_,_,donor,ds=_parse_wth(rain)
      if status!='ok' or ds!='ok' or donor.DATE.duplicated().any():raise ValueError('Invalid rainfall donor dates')
      values=donor.set_index('DATE').RAIN.reindex(data.DATE)
      if values.isna().any() or (values<0).any() or (values>1000).any():raise ValueError('Incomplete or invalid rainfall donor')
      data['RAIN']=values.to_numpy();_write_wth(stage,lines,h,data)
      evidence.update(rain_source=str(rain),rain_sha256=_digest(rain),rain_method='exact_date_overlay')
     if not audit_input_quality(stage,'weather')['valid']:raise ValueError('Merged weather fails QA')
     report=_publish(task['target'],stage.read_bytes(),evidence,dry_run)
   elif op=='extract_local_chirps':
    from .weather_nasapower_chirps import _extract_chirps_rain
    import numpy as np
    paths=[Path(p) for p in task['sources']]
    if not paths or any(not p.is_file() for p in paths):raise ValueError('Missing local CHIRPS cache')
    points=task['points'];ids=[str(p['id']) for p in points]
    if len(ids)!=len(set(ids)):raise ValueError('Duplicate CHIRPS point IDs')
    values=_extract_chirps_rain(paths,ids,np.array([p['latitude'] for p in points]),np.array([p['longitude'] for p in points]))
    evidence={'sources':{str(p):_digest(p) for p in paths},'method':'local_CHIRPS_nearest_pixel'}
    outputs=[]
    for point in points:
     series=values[str(point['id'])].sort_index()
     if series.empty or (series<0).any() or (series>1000).any():raise ValueError('Invalid cached rainfall')
     frame=series.rename('RAIN').rename_axis('DATE').reset_index()
     outputs.append(_publish(point['target'],frame.to_csv(index=False).encode(),dict(evidence,point=point),dry_run))
    report={'outputs':outputs}
   elif op=='soil_transfer':
    source=Path(task['source']);target=Path(task['target'])
    donor=_profiles(source);current=_profiles(target) if target.exists() else {}
    ids=task['ids'];evidence={'source':str(source),'source_sha256':_digest(source),'ids':ids,'method':'explicit_cross_source_transfer'}
    for pid in ids:
     if pid not in donor:raise ValueError('Missing donor profile '+pid)
     block=donor[pid]
     if _soil_lines_issue(block.splitlines()):raise ValueError('Invalid donor profile '+pid)
     if pid not in current:current[pid]=block
     elif current[pid]!=block and not task.get('replace',False):
      raise ValueError('Existing different profile; explicit replace required: '+pid)
     else:current[pid]=block
    content=('*SOILS: Combined\n'+''.join(current.values())).encode()
    with tempfile.TemporaryDirectory() as td:
     stage=Path(td)/'check.SOL';stage.write_bytes(content)
     if not audit_input_quality(stage,'soil')['valid']:raise ValueError('Combined soil fails QA')
    report=_publish(target,content,evidence,dry_run)
   elif op=='soil_summary':
    sources=[Path(p) for p in task['sources']];expected=set(map(str,task['ids']))
    rows=[];seen=set();rejected=[]
    with tempfile.TemporaryDirectory() as td:
     stage=Path(td)/'profile.SOL'
     for source in sources:
      for pid,block in _profiles(source).items():
       if pid not in expected:continue
       if pid in seen:raise ValueError('Duplicate summary profile '+pid)
       stage.write_text(block,encoding='utf-8')
       if not audit_input_quality(stage,'soil')['valid']:
        rejected.append(pid);continue
       seen.add(pid)
       if task.get('schema','mapping')=='mapping':rows.append(dict(ID=pid,SOIL_ID=pid));continue
       lat=lon=-99.
       bl=block.splitlines()
       for i,line in enumerate(bl):
        if line.startswith('@SITE'):
         lat=float(bl[i+1][25:33]);lon=float(bl[i+1][34:42])
       previous=0
       for _,_,layer,_ in _layers(stage):
        depth=layer['SLB']
        rows.append(dict(ID=pid,SOIL_ID=pid,latitude=lat,longitude=lon,depth_bottom=depth,
         depth_range=f'{previous:g}-{depth:g}cm',bulk_density=layer['SBDM'],om_pct=layer['SLOC']*1.724,
         clay_pct=layer['SLCL'],silt_pct=layer['SLSI'],sand_pct=100-layer['SLCL']-layer['SLSI'],
         SLLL=layer['SLLL'],SDUL=layer['SDUL'],SSAT=layer['SSAT'],SSKS=layer['SSKS'],**{k:v for k,v in layer.items() if k not in ('SLLL','SDUL','SSAT','SSKS')}))
        previous=depth
    if not rows:raise ValueError('No validated profiles; refusing empty summary replacement')
    report=_publish(task['target'],pd.DataFrame(rows).to_csv(index=False).encode(),
     dict(sources=[str(p) for p in sources],source_hashes={str(p):_digest(p) for p in sources},rejected=rejected,missing=sorted(expected-seen)),dry_run)
   else:raise ValueError('Unknown manifest operation '+str(op))
   reports.append(dict(operation=task,report=report))
  except Exception as exc:
   reports.append(dict(operation=task,error=str(exc)))
 return dict(schema=1,dry_run=dry_run,results=reports,valid=all('error' not in r and r.get('report',{}).get('after',{}).get('valid',True) for r in reports))
