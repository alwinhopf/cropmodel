import importlib.util
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def test_local_install_plan_supplies_monorepo_packages_and_extras(tmp_path):
    path = ROOT / 'scripts/install_local.py'
    spec = importlib.util.spec_from_file_location('install_local', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    workspace = tmp_path / 'workspace with spaces'
    for name in ('cropmodel_data', 'cropmodel_runtime', 'cropmodel_calibration'):
        (workspace / "packages" / name).mkdir(parents=True)
        (workspace / 'packages' / name / 'pyproject.toml').touch()
    plan = module.installation_plan(workspace, 'python', dev=True)
    assert sum(arg == '-e' for arg in plan) == 3
    assert str(workspace / 'packages/cropmodel_data') + '[all,dev]' in plan
    assert str(workspace / 'packages/cropmodel_calibration') + '[acquire,full,dev]' in plan
    assert not any('git+' in arg or '--constraint' == arg for arg in plan)
    locked = module.installation_plan(workspace, 'python', constraints=tmp_path / 'study.txt')
    assert locked[locked.index('--constraint') + 1] == str(tmp_path / 'study.txt')
    upgraded = module.installation_plan(workspace, 'python', upgrade=True)
    assert upgraded[upgraded.index('--upgrade-strategy') + 1] == 'eager'


def test_r_bridge_uses_installed_packages():
    for name in ('validate_r_bridge.R', 'validate_r_grid.R'):
        text = (ROOT / 'scripts' / name).read_text()
        assert 'library(cropmodelruntime)' in text
        assert 'library(cropmodelcalibration)' in text
        assert 'source(' not in text



def test_ci_checks_out_only_this_repository_without_cross_repository_tokens():
    import yaml
    for file in (ROOT.parent / '.github/workflows').glob('*.yml'):
        document = yaml.load(file.read_text(), Loader=yaml.BaseLoader)
        assert 'CROPMODEL_READ_TOKEN' not in file.read_text()
        for job in document['jobs'].values():
            steps = job['steps']
            checkouts = [s for s in steps if s.get('uses', '').startswith('actions/checkout@')]
            assert len(checkouts) == 1
            assert 'repository' not in checkouts[0].get('with', {})
            assert 'token' not in checkouts[0].get('with', {})
            assert any(s.get('if') == 'always()' for s in steps if s.get('uses','').startswith('actions/upload-artifact@'))
    checks = yaml.load((ROOT.parent / '.github/workflows/validate.yml').read_text(), Loader=yaml.BaseLoader)
    assert checks['jobs']['platform-compat']['strategy']['matrix']['os'] == ['macos-latest', 'windows-latest']
    assert any(s.get('run') == 'bash scripts/pre-push.sh' for s in checks['jobs']['fast-unit']['steps'])
