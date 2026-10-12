"""Execute a prepared DayCent manifest on shared storage using MPI.

python daycent_mpi_runner.py MANIFEST --workers 1
Use the cluster's normal MPI launcher with this absolute Python interpreter.
"""
import argparse
import json
from pathlib import Path
from cropmodel_runtime import RunSpec, run_grid
from cropmodel_runtime.daycent_study import _publish


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('manifest')
    parser.add_argument('--workers', type=int, default=1)
    args = parser.parse_args()
    from mpi4py import MPI
    comm = MPI.COMM_WORLD
    manifest, error = None, None
    if comm.rank == 0:
        try: manifest = json.loads(Path(args.manifest).read_text())
        except Exception as exc: error = str(exc)
    error = comm.bcast(error, root=0)
    if error:
        if comm.rank == 0: print(json.dumps({'error':error}))
        return 1
    manifest = comm.bcast(manifest, root=0)
    results, error = [], None
    try:
        specs = [RunSpec(**s) for i, s in enumerate(manifest['specs']) if i % comm.size == comm.rank]
        results = run_grid(specs, manifest['cache_dir'], args.workers)
    except Exception as exc: error = str(exc)
    errors = comm.gather(error, root=0)
    gathered = comm.gather(results, root=0)
    failed = None
    if comm.rank == 0:
        try:
            if any(errors): raise RuntimeError(str(errors))
            result = _publish(manifest, [r for rank in gathered for r in rank])
        except Exception as exc:
            result = {'failed':1, 'error':str(exc)}
        print(json.dumps(result, indent=2))
        failed = result['failed'] > 0
    failed = comm.bcast(failed, root=0)
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
