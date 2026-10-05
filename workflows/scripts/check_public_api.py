"""Verify inherited public features from packaged inventories, without old repositories."""
import importlib
import importlib.resources
import json

PACKAGES = ('cropmodel_data', 'cropmodel_runtime', 'cropmodel_calibration')

def check_package(package):
    inventory = json.loads(importlib.resources.files(package).joinpath('api_manifest.json').read_text())
    checked, skipped = [], []
    for module, names in inventory.items():
        try:
            loaded = importlib.import_module(module)
        except ModuleNotFoundError as exc:
            if exc.name.startswith(('cropmodel_', 'dssat')):
                raise
            skipped.append((module, exc.name))
            continue
        for name in names:
            value = getattr(loaded, name, None)
            if not callable(value):
                raise AssertionError(f'Missing inherited feature: {module}.{name}')
        checked.append(module)
    return checked, skipped

if __name__ == '__main__':
    for package in PACKAGES:
        checked, skipped = check_package(package)
        print(f'{package}: {len(checked)} modules checked; optional imports skipped: {skipped}')
