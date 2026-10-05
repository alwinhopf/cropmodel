"""Real continuous wheat/wheat run: soil carries across years, with explicit cycle IDs."""
import argparse,copy,dataclasses,json
from pathlib import Path
from cropmodel_runtime import RunSpec,run


def validate(engine,output):
    root=Path(__file__).resolve().parents[1];example=root/'examples/apsim_wheat'
    cfg=json.loads((example/'task.json').read_text());cfg['template_dir']=str(example)
    cfg['command']=json.loads((Path(engine)/'command.json').read_text());cfg['task_id']='dalby-wheat-continuous'
    cfg['runtime_files']=[str((Path(engine)/'opt/apsim').resolve())]
    cfg['options']={'continuous':True,'overrides':[{'target':{'node':'Simulations/Simulation/Clock','property':'Start'},'value':'1999-01-01T00:00:00'}]}
    for m in cfg['mappings']:m['cycle_column']='Cycle'
    tree=json.loads((example/'Wheat.apsimx').read_text())
    def walk(n):
        if n.get('Name') in ('Daily','Seasonal'):
            cfg['options']['overrides'].append({'target':{'node':'Simulations/Simulation/Field/'+n['Name'],'property':'VariableNames'},'value':n['VariableNames']+['[Clock].Today.Year as Cycle']})
        for c in n.get('Children',[]):walk(c)
    walk(tree)
    spec=RunSpec(**cfg);out=Path(output);out.mkdir(parents=True,exist_ok=True)
    result=run(spec,out/'cache');assert result.status in ('success','cached'),result.message
    yields=[r for r in result.records if r['kind']=='seasonal' and r['variable']=='yield']
    assert {r['cycle'] for r in yields}=={'1999','2000'} and all(r['value']>0 for r in yields)
    assert len([r for r in result.records if r['kind']=='daily' and r['variable']=='lai'])==731
    assert run(spec,out/'cache').status=='cached'
    report={'test':'Two years continuous wheat; no soil reset between years. Not a mixed-crop rotation validation.','status':'passed','yields':yields,'records':len(result.records)}
    (out/'continuous-validation.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('engine');p.add_argument('output');a=p.parse_args();validate(a.engine,a.output)
