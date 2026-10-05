"""Kill the real Python scheduler while APSIM is active, then safely restart."""
import argparse,dataclasses,json,os,shutil,subprocess,sys,time
from pathlib import Path
from cropmodel_runtime import RunSpec,run
from cropmodel_runtime.core import _cache_lock


def validate(config,output):
    out=Path(output).resolve();out.mkdir(parents=True,exist_ok=True)
    cfg=json.loads(Path(config).read_text())['tasks'][0]
    template=out/'template';shutil.copytree(cfg['template_dir'],template,dirs_exist_ok=True)
    tree=json.loads((template/'Wheat.apsimx').read_text())
    sim=next(x for x in tree['Children'] if x['Name']=='Simulation')
    code='''using System;
using System.IO;
using System.Threading;
using Models.Core;
namespace Models {
 [Serializable] public class Script : Model {
  [EventSubscribe("Commencing")]
  private void Pause(object sender, EventArgs args) {
   File.WriteAllText("pause.ready", "running");
   Thread.Sleep(3000);
   File.WriteAllText("pause.finished", "completed");
  }
 }
}'''
    sim['Children'].append({'$type':'Models.Manager, Models','Name':'CrashTestPause','CodeArray':code.splitlines(),'Parameters':[],'Children':[],'Enabled':True,'ReadOnly':False})
    (template/'Wheat.apsimx').write_text(json.dumps(tree,indent=2))
    cfg.update(task_id='scheduler-crash',template_dir=str(template))
    task=out/'task.json';task.write_text(json.dumps(cfg));cache=out/('attempt-'+str(time.time_ns()))
    script='import json,sys; from cropmodel_runtime import RunSpec,run; run(RunSpec(**json.load(open(sys.argv[1]))),sys.argv[2])'
    owner=subprocess.Popen([sys.executable,'-c',script,str(task),str(cache)])
    try:
        deadline=time.monotonic()+30;markers=[]
        while not markers and time.monotonic()<deadline:
            markers=list(cache.glob('*/work*/pause.ready'));time.sleep(.03)
            if owner.poll() is not None:raise AssertionError('Scheduler exited before the pause event')
        assert markers,'Real APSIM did not reach pause event'
        key=markers[0].parents[1].name
        owner.kill();owner.wait(timeout=5)
        if os.name != 'nt':
            try:
                with _cache_lock(cache/(key+'.lck'),.1):
                    raise AssertionError('Lock released while the orphan model was still active')
            except TimeoutError:pass
        result=run(RunSpec(**cfg),cache,lock_timeout=15)
        assert result.status=='success',result.message
        assert len(result.records)==1102
        assert run(RunSpec(**cfg),cache).status=='cached'
        report={'real_APSIM_scheduler_killed':'passed','safe_restart_records':1102,'cached_replay':'passed'}
        if os.name == 'nt':
            assert Path(result.run_dir) != markers[0].parent
            assert not markers[0].with_name('pause.finished').exists(), 'Orphan APSIM survived scheduler death'
            report.update(orphan_terminated_by_windows_job=True, retry_used_distinct_work_folder=True)
        else:
            report['active_orphan_retained_lock']=True
        (out/'crash-validation.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
    finally:
        if owner.poll() is None:owner.kill();owner.wait()

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('grid_config');p.add_argument('output');a=p.parse_args();validate(a.grid_config,a.output)
