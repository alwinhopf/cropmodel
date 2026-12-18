import argparse
import dataclasses
import json
from pathlib import Path
from .core import RunSpec, run_grid, atomic_json


def main():
    p = argparse.ArgumentParser(description='Run DSSAT/APSIM NG task manifests')
    p.add_argument('config')
    p.add_argument('--output', required=True)
    args = p.parse_args()
    path = Path(args.config).resolve()
    cfg = json.loads(path.read_text(encoding="utf-8"))
    specs = []
    for task in cfg['tasks']:
        task['template_dir'] = str((path.parent / task['template_dir']).resolve())
        task['runtime_files'] = [str((path.parent / f).resolve()) for f in task.get('runtime_files', [])]
        specs.append(RunSpec(**task))
    results = run_grid(specs, (path.parent / cfg.get('cache_dir', 'runs')).resolve(), cfg.get('workers', 1))
    atomic_json(args.output, [dataclasses.asdict(r) for r in results])
    raise SystemExit(1 if any(r.status == 'error' for r in results) else 0)


if __name__ == '__main__':
    main()
