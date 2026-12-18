"""Install the monorepo packages into one personal Python environment.

No Git operations or source revisions are imposed. Run again after pulling a
repository or changing dependencies; Python source edits are editable installs.
"""
import argparse
from pathlib import Path
import subprocess
import sys
import venv


def installation_plan(workspace, python, dev=False, upgrade=False, constraints=None):
    workspace = Path(workspace).resolve()
    packages = [('cropmodel_data', 'all,dev' if dev else 'all'),
                ('cropmodel_runtime', 'dev' if dev else ''),
                ('cropmodel_calibration', 'acquire,full,dev' if dev else 'acquire,full')]
    command = [str(python), '-m', 'pip', 'install']
    if upgrade:
        command += ['--upgrade', '--upgrade-strategy', 'eager']
    if constraints:
        command += ['--constraint', str(Path(constraints).resolve())]
    for name, extras in packages:
        path = workspace / "packages" / name
        if not (path / 'pyproject.toml').is_file():
            raise FileNotFoundError(f'Missing monorepo package: {path}')
        command += ['-e', str(path) + (f'[{extras}]' if extras else '')]
    cloud_path = workspace / 'workflows' / 'cloud'
    if (cloud_path / 'pyproject.toml').is_file():
        command += ['-e', str(cloud_path)]
    return command


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--venv', type=Path, help='Defaults to .venv in the monorepo')
    parser.add_argument('--dev', action='store_true', help='Also install test dependencies')
    parser.add_argument('--upgrade', action='store_true', help='Explicitly update eligible third-party packages')
    parser.add_argument('--constraints', type=Path, help='Optional study-specific constraints, never required by default')
    parser.add_argument('--dry-run', action='store_true', help='Print the plan without creating or changing an environment')
    args = parser.parse_args(argv)
    environment = (args.venv or args.workspace / '.venv').resolve()
    python = environment / ('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
    command = installation_plan(args.workspace, python, args.dev, args.upgrade, args.constraints)
    if args.dry_run:
        print(subprocess.list2cmdline(command))
        return
    if not python.is_file():
        if environment.exists() and any(environment.iterdir()):
            raise RuntimeError(f'Existing folder is not a native Python environment: {environment}. Choose a new --venv path.')
        venv.EnvBuilder(with_pip=True).create(environment)
    subprocess.run(command, check=True)
    subprocess.run([str(python), '-m', 'pip', 'check'], check=True)
    print(f'Installed local sources. Use this interpreter in Python/R: {python}')


if __name__ == '__main__':
    main()
