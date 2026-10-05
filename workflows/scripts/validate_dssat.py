"""Compare an installed DSSAT executable directly and through the shared adapter."""
import argparse,dataclasses,json,shutil,subprocess
from pathlib import Path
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
    shutil.copy2(binary,runtime/'dscsm048');(runtime/'dscsm048').chmod(0o755)
    profile=(source/'Data/DSSATPRO.L48.in').read_text().replace('@CMAKE_INSTALL_PREFIX@',str(runtime))
    (runtime/'DSSATPRO.L48').write_text(profile)
    for p in (data/'Maize').glob('UFGA8201.*'):shutil.copy2(p,template/p.name)
    (template/'DSSATPRO.L48').write_text(profile)
    shutil.copy2(runtime/'Genotype/MZCER048.CUL',template/'MZCER048.CUL')
    shutil.copytree(template,native,dirs_exist_ok=True)
    raw=subprocess.run([str(runtime/'dscsm048'),'A','UFGA8201.MZX','1'],cwd=native,capture_output=True,text=True,timeout=120)
    assert raw.returncode==0,raw.stdout+raw.stderr
    spec_json=Path(__file__).with_name('dssat-baseline-task.json')
    cfg=json.loads(spec_json.read_text());cfg['template_dir']=str(template);cfg['command']=[str(runtime/'dscsm048')]
    cfg['runtime_files']=[str(runtime/name) for name in ('Genotype','StandardData','Soil','Weather')]
    spec=RunSpec(**cfg);expected=_records(spec,read_run_directory(native))
    out=Path(output);out.mkdir(parents=True,exist_ok=True)
    result=run(spec,out/'cache');assert result.status in ('success','cached'),result.message
    assert result.records==expected
    assert len(expected)==1566
    assert run(spec,out/'cache').status=='cached'
    report={'native_adapter_exact_equality':True,'records':len(expected),'binary_sha256':digest(binary),
        'yields_kg_ha':[r['value'] for r in expected if r['variable']=='yield'],
        'binary_note':'User workspace DSSAT 4.8.5.017 prerelease executable, used for compatibility testing; not redistributed.'}
    (out/'dssat-validation.json').write_text(json.dumps(report,indent=2))
    (out/'dssat-baseline.json').write_text(json.dumps(expected,indent=2))
    (out/'r-task-config.json').write_text(json.dumps({'tasks':[dataclasses.asdict(spec)],'cache_dir':str((out/'cache').resolve())},indent=2))
    print(json.dumps(report,indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser()
    for key in ('binary','source','data','workspace','output'):p.add_argument(key)
    a=p.parse_args();validate(**vars(a))
