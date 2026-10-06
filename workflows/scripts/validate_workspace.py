"""Run the current local sources' offline gates, independent of remote CI pins.

Each repository has its own process and exact pre-push command. Reports record
the commit and working changes of every checkout; no install, pull or push occurs.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

REPOS = ("packages/cropmodel_data", "packages/cropmodel_runtime", "packages/cropmodel_calibration", "workflows", "workflows/gridded")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    git, bash = shutil.which('git'), shutil.which('bash')
    if not git or not bash:
        raise SystemExit('Git and Bash are required for the workspace gates.')
    env = dict(os.environ, PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ.get('PATH', ''))
    report = []
    for name in REPOS:
        folder = args.workspace / name
        def read(*command):
            return subprocess.run([git, *command], cwd=folder, text=True, capture_output=True).stdout.strip()
        with (args.output / f'{Path(name).name}.log').open('w') as log:
            result = subprocess.run([bash, str((folder / 'scripts/pre-push.sh').resolve())],
                                    cwd=folder, env=env, stdout=log, stderr=subprocess.STDOUT)
        report.append(dict(repository=name, commit=read('rev-parse', '--verify', 'HEAD'),
                           changes=read('status', '--short'), passed=result.returncode == 0))
        (args.output / 'workspace.json').write_text(json.dumps(report, indent=2))
        print(f'{name}: {"PASS" if result.returncode == 0 else "FAIL"}', flush=True)
    raise SystemExit(0 if all(r['passed'] for r in report) else 1)


if __name__ == '__main__':
    main()
