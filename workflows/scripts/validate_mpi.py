"""Local multi-process MPI/DSSAT checks; does not validate multi-node networking.

Supply a validated one-point run folder, such as one made by validate_gridded.py.
Only input/support files are copied; original study folders remain untouched.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pandas as pd
from cropmodel_data.discovery import find_dssat, find_mpi_runner


def validate(point_template, binary, output, mpiexec=None):
    runner = Path(__file__).resolve().parents[1] / 'gridded/hpc/dssat_mpi_runner.py'
    mpi, executable = find_mpi_runner(mpiexec), find_dssat(binary)
    if not mpi or not executable:
        raise RuntimeError('MPI launcher and DSSAT executable are required')
    point_template = Path(point_template).resolve()
    if not point_template.is_dir():
        raise FileNotFoundError(point_template)
    out = Path(output).resolve()
    out.mkdir(parents=True, exist_ok=False)
    base = out / 'points'
    for i in range(1, 5):
        target = base / f'{i:08d}'
        target.mkdir(parents=True)
        for source in Path(point_template).iterdir():
            if source.is_file() and source.suffix.upper() in {
                '.MZX', '.WHX', '.SBX', '.BCX', '.SQX', '.WTH', '.SOL',
                '.CUL', '.ECO', '.SPE', '.SDA', '.WDA', '.V48', '.L48',
            } and source.name != 'DSSBatch.V48':
                shutil.copyfile(source, target / source.name)
    empty = out / 'empty_inputs'
    empty.mkdir()
    reports, baseline = [], None
    cases = [('serial', 1, 'concat'), ('parallel', 3, 'concat'),
             ('parts', 3, 'none'), ('stale', 3, 'concat'),
             ('failure', 3, 'concat'), ('empty', 3, 'concat'),
             ('timeout', 3, 'concat'), ('cleanup', 3, 'concat')]
    for name, ranks, merge in cases:
        inputs = empty if name == 'empty' else base
        summary = out / name
        summary.mkdir()
        scratch = out / 'scratch' / name
        if name == 'stale':
            staged = summary / inputs.name
            staged.mkdir()
            (staged / 'temp_results_rank_99.csv').write_text('point_id,final_grain_kg_ha\n99999999,-12345\n')
            local = scratch / inputs.name / 'parts'
            local.mkdir(parents=True)
            (local / 'temp_results_rank_0.csv').write_text('point_id,final_grain_kg_ha\n99999998,-12345\n')
        bad = base / '00000005'
        if name == 'failure':
            bad.mkdir()
            (bad / 'results_00000005.csv').write_text('stale previous result\n')
        elif bad.exists():
            shutil.rmtree(bad)
        cmd = [mpi, '-n', str(ranks), sys.executable, str(runner),
               '--base_dir', str(inputs), '--summary_dir', str(summary),
               '--exe_path', executable, '--run_mode', 'experiment',
               '--trt_start', '1', '--trt_end', '1',
               '--cleanup_mode', 'success' if name == 'cleanup' else 'never',
               '--scratch_dir', str(scratch), '--merge_mode', merge]
        if name == 'timeout':
            sleeper = out / 'slow-model'
            sleeper.write_text('#!' + sys.executable + '\nimport time\ntime.sleep(5)\n')
            sleeper.chmod(0o755)
            cmd[cmd.index('--exe_path') + 1] = str(sleeper)
            cmd += ['--timeout', '.1']
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        (out / (name + '.log')).write_text(result.stdout + '\n' + result.stderr)
        failed = name in ('failure', 'timeout')
        assert (result.returncode != 0) == failed, (name, result.returncode, result.stderr)
        status = json.loads((summary / f'run_status_{inputs.name}.json').read_text())
        assert status['passed'] == (not failed), status
        paths = ([summary / f'results_{inputs.name}.csv'] if merge == 'concat'
                 else sorted((summary / inputs.name).glob('temp_results_rank_*.csv')))
        tables = [pd.read_csv(path) for path in paths]
        rows = pd.concat(tables, ignore_index=True).sort_values(['point_id', 'treatment']).reset_index(drop=True)
        expected = 0 if name in ('empty', 'timeout') else 4
        assert len(rows) == expected == status['rows'], (name, status)
        if expected:
            assert rows.point_id.tolist() == [1, 2, 3, 4]
            if baseline is None:
                baseline = rows
            else:
                pd.testing.assert_frame_equal(rows, baseline, check_dtype=False)
        if name == 'parts':
            assert len(paths) == 2
        if name == 'failure':
            assert len(status['failures']) == 1
            assert status['failures'][0]['point_id'] == '00000005'
            assert not (bad / 'results_00000005.csv').exists()
        if name == 'timeout':
            assert len(status['failures']) == 4
            assert all('timed out' in failure['error'] for failure in status['failures'])
        if name == 'cleanup':
            assert not list(base.glob('*/summary.csv'))
            assert all((base / f'{i:08d}' / f'results_{i:08d}.csv').exists() for i in range(1, 5))
        reports.append(dict(case=name, ranks=ranks, rows=len(rows), expected_failure=failed, passed=True))
        print(name + ': PASS', flush=True)
    from mpi4py import MPI
    report = {'passed': True, 'scope': 'Local MPI processes on one host, real DSSAT except timeout fixture',
              'mpi': MPI.Get_library_version(), 'checks': reports}
    (out / 'mpi-validation.json').write_text(json.dumps(report, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('point_template')
    parser.add_argument('binary')
    parser.add_argument('output', help='New short output path')
    parser.add_argument('--mpiexec')
    args = parser.parse_args()
    validate(args.point_template, args.binary, args.output, args.mpiexec)
