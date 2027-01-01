"""Build outside checkouts and verify wheel namespace ownership and public APIs."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

PACKAGES = ("cropmodel_data", "cropmodel_runtime", "cropmodel_calibration")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='cropmodel-wheels-') as tmp:
        root = Path(tmp)
        sources = []
        for repo in PACKAGES:
            source, target = args.workspace / "packages" / repo, root / 'sources' / repo
            target.mkdir(parents=True)
            shutil.copytree(source / 'python', target / 'python',
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '*.egg-info', '.DS_Store'))
            for pattern in ('pyproject.toml', 'setup.cfg', 'setup.py', 'MANIFEST.in', 'README*', 'LICENSE*'):
                for p in source.glob(pattern):
                    if p.is_file():
                        shutil.copy2(p, target / p.name)
            sources.append(str(target))
        # Consumer applications import this namespace from an installed wheel.
        # Building outside the checkout prevents source-path fallbacks from
        # concealing missing modules or worker scripts.
        cloud_source = args.workspace / 'workflows' / 'cloud'
        cloud_target = root / 'sources' / 'cloud'
        cloud_target.mkdir(parents=True)
        for pattern in ('*.py', 'pyproject.toml', '*.sh', 'acceptance_cases.example.json'):
            for path in cloud_source.glob(pattern):
                shutil.copy2(path, cloud_target / path.name)
        sources.append(str(cloud_target))
        wheels = root / 'wheels'
        subprocess.run([sys.executable, '-m', 'pip', 'wheel', '--no-deps', '--no-build-isolation',
                        '--wheel-dir', str(wheels), *sources], check=True)
        installed = root / 'installed'
        subprocess.run([sys.executable, '-m', 'pip', 'install', '--no-deps', '--target', str(installed),
                        *map(str, wheels.glob('*.whl'))], check=True)
        env = dict(os.environ, PYTHONPATH=str(installed))
        checker = str(Path(__file__).with_name('check_public_api.py').resolve())
        code = f"""
import importlib, importlib.abc, pathlib, sys
root = pathlib.Path({str(installed)!r})
blocked = ('dssatutils', 'dssatengine', 'dssatcalibrator', 'cropmodelcalibrator')
class RejectLegacy(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in blocked:
            raise AssertionError('Forbidden legacy import: ' + fullname)
sys.meta_path.insert(0, RejectLegacy())
assert all(pathlib.Path(importlib.import_module(n).__file__).is_relative_to(root) for n in {PACKAGES!r})
assert (root / "cropmodel_runtime" / "templates" / "UFGA8201.MZX").is_file()
assert (root / "cropmodel_data" / "soil_euptf_runner.R").is_file()
for module in ('study_workflow', 'cloud_io', 'job_controller', 'payload_builder', 'artifact_contract', 'oci_provider'):
    loaded = importlib.import_module('cropmodel_cloud.' + module)
    assert pathlib.Path(loaded.__file__).is_relative_to(root)
for name in (
    'build_rust.sh', 'worker_startup.sh', 'worker_shutdown.sh', 'orchestrator_startup.sh', 'orchestrator_shutdown.sh',
    'oci_worker_startup.sh', 'oci_worker_shutdown.sh', 'oci_orchestrator_startup.sh', 'oci_orchestrator_shutdown.sh',
):
    assert (root / 'cropmodel_cloud' / name).is_file(), name
exec(open({checker!r}).read())
assert not any(n.split('.')[0] in blocked for n in sys.modules)
"""
        subprocess.run([sys.executable, '-c', code], cwd=root, env=env, check=True)
        subprocess.run([sys.executable, str(Path(__file__).with_name('check_public_api.py'))],
                       cwd=root, env=env, check=True)
        print('PASS: four clean wheels expose the scientific and cloud namespaces and required resources.')


if __name__ == '__main__':
    main()
