"""Execute the shutdown hook with fake metadata and a fake gcloud binary."""
import os
import shutil
import subprocess
from pathlib import Path
import pytest

CLOUD = Path(__file__).resolve().parents[1]


def bash_binary():
    candidates = [Path('C:/msys64/usr/bin/bash.exe'), Path('C:/rtools45/usr/bin/bash.exe')]
    if os.name != 'nt':
        binary = shutil.which('bash')
        if binary:
            return binary
    for path in candidates:
        if path.is_file():
            return str(path)
    pytest.skip('Bash is unavailable')


def bash_path(path):
    path = Path(path).resolve().as_posix()
    return '/' + path[0].lower() + path[2:] if os.name == 'nt' else path


@pytest.mark.parametrize('opt_in', ['false', '', 'true'])
def test_shutdown_results_storage_is_opt_in(tmp_path, opt_in):
    binary = bash_binary()
    mocks = tmp_path / 'bin'
    mocks.mkdir()
    curl = mocks / 'curl'
    curl.write_text('''#!/bin/bash
url="${@: -1}"
case "$url" in
  */store-results-in-cloud) printf '%s' "$TEST_OPT_IN" ;;
  */gcs-bucket) printf 'gs://test' ;;
  */run-id) printf 'run' ;;
esac
''', newline='\n')
    gcloud = mocks / 'gcloud'
    gcloud.write_text('''#!/bin/bash
printf '%s\\n' "$*" >> "$TEST_CALLS"
''', newline='\n')
    curl.chmod(0o755)
    gcloud.chmod(0o755)
    calls = tmp_path / 'calls.txt'
    env = {**os.environ, 'TEST_OPT_IN': opt_in, 'TEST_CALLS': bash_path(calls)}
    command = f'export PATH="{bash_path(mocks)}:/usr/bin:/bin:$PATH"; /usr/bin/bash "{bash_path(CLOUD / "worker_shutdown.sh")}"'
    completed = subprocess.run([binary, '-c', command], env=env, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
    if opt_in == 'true':
        assert 'storage rsync /dev/shm/dssat_work/results gs://test/runs/run/results' in calls.read_text()
    else:
        assert not calls.exists()


def test_guest_scripts_have_valid_bash_syntax():
    binary = bash_binary()
    for name in ['worker_startup.sh', 'worker_shutdown.sh']:
        subprocess.run([binary, '-n', bash_path(CLOUD / name)], check=True, capture_output=True, text=True)
