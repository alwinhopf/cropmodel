import importlib.util
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('check_public_api', Path(__file__).resolve().parents[1] / 'scripts/check_public_api.py')
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

@pytest.mark.parametrize('package', checker.PACKAGES)
def test_installed_packages_preserve_inherited_features(package):
    checked, _ = checker.check_package(package)
    assert checked
