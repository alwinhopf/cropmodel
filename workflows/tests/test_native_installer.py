"""Offline safety checks for the native SDK/source installer."""
import importlib.util
import io
from pathlib import Path
import sys
import tarfile

import pytest

path = Path(__file__).resolve().parents[1] / 'scripts/install_apsim_macos.py'
spec = importlib.util.spec_from_file_location('native_installer', path)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


def test_archive_cannot_escape_cache(tmp_path):
    archive = tmp_path / 'bad.tar.gz'
    with tarfile.open(archive, 'w:gz') as tar:
        item = tarfile.TarInfo('../outside.txt')
        item.size = 4
        tar.addfile(item, io.BytesIO(b'bad!'))
    with pytest.raises(ValueError, match='Unsafe archive path'):
        installer.extract_files(archive, tmp_path / 'cache')
    assert not (tmp_path / 'outside.txt').exists()


def test_links_are_not_followed_and_executables_keep_mode(tmp_path):
    archive = tmp_path / 'files.tar.gz'
    with tarfile.open(archive, 'w:gz') as tar:
        item = tarfile.TarInfo('dotnet')
        item.size = 4
        item.mode = 0o755
        tar.addfile(item, io.BytesIO(b'tool'))
        link = tarfile.TarInfo('external')
        link.type = tarfile.SYMTYPE
        link.linkname = '../../outside'
        tar.addfile(link)
    installer.extract_files(archive, tmp_path / 'cache')
    assert (tmp_path / 'cache/dotnet').read_bytes() == b'tool'
    if sys.platform != 'win32':
        assert (tmp_path / 'cache/dotnet').stat().st_mode & 0o111
    assert not (tmp_path / 'cache/external').exists()


def test_grid_preparation_keeps_generated_inputs_in_output(tmp_path):
    spec = importlib.util.spec_from_file_location('grid_validator', path.with_name('validate_apsim_grid.py'))
    grid = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(grid)
    engine = tmp_path / 'engine'
    engine.mkdir()
    import json
    import sys
    (engine / 'command.json').write_text(json.dumps([sys.executable]))
    fixtures = grid.ROOT / 'examples/apsim_grid/providers'
    before = {p.name: installer.file_hash(p) for p in fixtures.iterdir() if p.is_file()}
    tasks = grid.prepare(engine, tmp_path / 'validation')
    assert len(tasks) == 4
    assert len(list((tmp_path / 'validation/soil_scenarios').glob('*.csv'))) == 4
    assert {p.name: installer.file_hash(p) for p in fixtures.iterdir() if p.is_file()} == before


def test_checksum_mismatch_never_publishes_download(tmp_path, monkeypatch):
    body = io.BytesIO(b'corrupt')
    body.status = 200
    monkeypatch.setattr(installer.urllib.request, 'urlopen', lambda *a, **k: body)
    target = tmp_path / 'sdk.tar.gz'
    with pytest.raises(RuntimeError, match='Checksum mismatch'):
        installer.download('https://example.invalid/sdk', target, '0' * 128)
    assert not target.exists()
    assert not target.with_suffix('.gz.part').exists()
