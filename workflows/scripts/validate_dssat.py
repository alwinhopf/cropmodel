"""Compare an installed DSSAT executable directly and through the shared adapter."""
import argparse,dataclasses,json,os,shutil,subprocess
from pathlib import Path
from cropmodel_data.discovery import dssat_path_issue
from cropmodel_runtime import RunSpec,run
from cropmodel_runtime.adapters import _records
from cropmodel_runtime.core import digest
from cropmodel_runtime.output_parser import read_run_directory


def validate(binary,source,data,workspace,output):
    source=Path(source).resolve();data=Path(data).resolve();workspace=Path(workspace).resolve()
    runtime=workspace/'dssat';template=workspace/'template';native=workspace/'native'
    for d in (runtime,template,native):d.mkdir(parents=True,exist_ok=True)
    for name in ('Genotype','StandardData'):shutil.copytree(source/'Data'/name,runtime/name,dirs_exist_ok=True)
    for name in ('Soil','Weather'):shutil.copytree(data/name,runtime/name,dirs_exist_ok=True)
    for p in (source/'Data').iterdir():
        if p.suffix in ('.CDE','.ERR','.CTR'):shutil.copy2(p,runtime/p.name)
    exe_name='dscsm048.exe' if os.name=='nt' else 'dscsm048'
    shutil.copy2(binary,runtime/exe_name)
    if os.name!='nt':(runtime/exe_name).chmod(0o755)
    pro_name='DSSATPRO.V48' if os.name=='nt' else 'DSSATPRO.L48'
    pro_in=source/'Data'/f'{pro_name}.in'
    if not pro_in.is_file():
        pro_in=source/'Data/DSSATPRO.L48.in'
    if pro_in.is_file():
        profile=pro_in.read_text(encoding='utf-8').replace('@CMAKE_INSTALL_PREFIX@',str(runtime))
    else:
        profile=(source/pro_name).read_text(encoding='utf-8')
    (runtime/pro_name).write_text(profile,encoding='utf-8')
    for p in (data/'Maize').glob('UFGA8201.*'):shutil.copy2(p,template/p.name)
    (template/pro_name).write_text(profile,encoding='utf-8')
    shutil.copy2(runtime/'Genotype/MZCER048.CUL',template/'MZCER048.CUL')
    shutil.copytree(template,native,dirs_exist_ok=True)
    raw=subprocess.run([str(runtime/exe_name),'A','UFGA8201.MZX','1'],cwd=native,capture_output=True,text=True,timeout=120)
    assert raw.returncode==0,raw.stdout+raw.stderr+(dssat_path_issue(runtime/exe_name) or '')
    spec_json=Path(__file__).with_name('dssat-baseline-task.json')
    cfg=json.loads(spec_json.read_text(encoding='utf-8'));cfg['template_dir']=str(template);cfg['command']=[str(runtime/exe_name)]
    cfg['runtime_files']=[str(runtime/name) for name in ('Genotype','StandardData','Soil','Weather')]
    spec=RunSpec(**cfg);expected=_records(spec,read_run_directory(native))
    out=Path(output);out.mkdir(parents=True,exist_ok=True)
    result=run(spec,out/'cache');assert result.status in ('success','cached'),result.message
    assert result.records==expected
    assert len(expected)==1566
    assert run(spec,out/'cache').status=='cached'
    report={'native_adapter_exact_equality':True,'records':len(expected),'binary_sha256':digest(binary),
        'yields_kg_ha':[r['value'] for r in expected if r['variable']=='yield'],
        'binary_note':'Compatibility check of the supplied executable; not redistributed.'}
    (out/'dssat-validation.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    (out/'dssat-baseline.json').write_text(json.dumps(expected,indent=2),encoding='utf-8')
    (out/'r-task-config.json').write_text(json.dumps({'tasks':[dataclasses.asdict(spec)],'cache_dir':str((out/'cache').resolve())},indent=2),encoding='utf-8')
    print(json.dumps(report,indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser()
    for key in ('binary','source','data','workspace','output'):p.add_argument(key)
    a=p.parse_args();validate(**vars(a))
