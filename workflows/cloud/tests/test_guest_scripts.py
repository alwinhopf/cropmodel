"""Execute the shutdown hook with fake metadata and a fake gcloud binary."""
import os
import shutil
import subprocess
from pathlib import Path
import pytest

CLOUD = Path(__file__).resolve().parents[1]


def test_guest_mode_accepts_generic_payload_but_rejects_invalid_metadata(tmp_path):
    from cloud_io import workload_mode
    assert workload_mode(tmp_path) == 'model'
    meta = tmp_path / 'scenario_meta.json'
    for mode in ('sequence', 'experiment', 'tasks', 'analysis'):
        meta.write_text('{"run_mode":"' + mode + '"}')
        assert workload_mode(tmp_path) == mode
    meta.write_text('{"run_mode":"invalid"}')
    with pytest.raises(ValueError):
        workload_mode(tmp_path)
    meta.write_text('{')
    with pytest.raises(ValueError):
        workload_mode(tmp_path)


def bash_binary():
    candidates = [Path('C:/msys64/usr/bin/bash.exe'), Path('C:/rtools45/usr/bin/bash.exe')]
    if os.name == 'nt':
        git = shutil.which('git')
        if git:
            git_root = Path(git).resolve().parents[1]
            for rel in ('usr/bin/bash.exe', 'bin/bash.exe'):
                candidate = git_root / rel
                if candidate.is_file():
                    candidates.append(candidate)
            # Prefer Git's usr/bin/bash.exe over bin/bash.exe wrapper which resets PATH.
            candidates = [c for c in candidates if c.parent.name == 'bin' and c.parent.parent.name == 'usr'] + [
                c for c in candidates if not (c.parent.name == 'bin' and c.parent.parent.name == 'usr')
            ]
    else:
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
    script_copy = tmp_path / 'worker_shutdown.sh'
    script_copy.write_bytes((CLOUD / 'worker_shutdown.sh').read_bytes().replace(b'\r\n', b'\n'))
    command = f'export PATH="{bash_path(mocks)}:/usr/bin:/bin:$PATH"; bash "{bash_path(script_copy)}"'
    completed = subprocess.run([binary, '-c', command], env=env, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
    if opt_in == 'true':
        assert 'storage rsync /dev/shm/dssat_work/results gs://test/runs/run/results' in calls.read_text()
    else:
        assert not calls.exists()


@pytest.mark.parametrize('opt_in', ['false', '', 'true'])
def test_oci_shutdown_results_storage_is_opt_in(tmp_path, opt_in):
    binary = bash_binary()
    mocks = tmp_path / 'bin'
    mocks.mkdir()
    curl = mocks / 'curl'
    curl.write_text('''#!/bin/bash
url="${@: -1}"
case "$url" in
  */metadata/store-results-in-cloud) printf '%s' "$TEST_OPT_IN" ;;
  */metadata/oci-namespace) printf 'myns' ;;
  */metadata/oci-bucket) printf 'mybkt' ;;
  */metadata/run-id) printf 'run' ;;
esac
''', newline='\n')
    oci = mocks / 'oci'
    oci.write_text('''#!/bin/bash
printf '%s\\n' "$*" >> "$TEST_CALLS"
''', newline='\n')
    curl.chmod(0o755)
    oci.chmod(0o755)
    calls = tmp_path / 'calls.txt'
    env = {**os.environ, 'TEST_OPT_IN': opt_in, 'TEST_CALLS': bash_path(calls)}
    script_copy = tmp_path / 'oci_worker_shutdown.sh'
    script_copy.write_bytes((CLOUD / 'oci_worker_shutdown.sh').read_bytes().replace(b'\r\n', b'\n'))
    command = f'export PATH="{bash_path(mocks)}:/usr/bin:/bin:$PATH"; bash "{bash_path(script_copy)}"'
    completed = subprocess.run([binary, '-c', command], env=env, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
    if opt_in == 'true':
        assert 'os object sync --namespace-name myns --bucket-name mybkt --prefix runs/run/results/ --src-dir /dev/shm/dssat_work/results' in calls.read_text()
    else:
        assert not calls.exists()


def test_guest_scripts_have_valid_bash_syntax():
    binary = bash_binary()
    for name in [
        'worker_startup.sh', 'worker_shutdown.sh', 'orchestrator_startup.sh', 'orchestrator_shutdown.sh',
        'oci_worker_startup.sh', 'oci_worker_shutdown.sh', 'oci_orchestrator_startup.sh', 'oci_orchestrator_shutdown.sh',
        'build_rust.sh',
    ]:
        assert b'\r\n' not in (CLOUD / name).read_bytes(), f'{name} must use LF line endings'
        subprocess.run([binary, '-n', bash_path(CLOUD / name)], check=True, capture_output=True, text=True)


@pytest.mark.parametrize('name', ['worker_startup.sh', 'oci_worker_startup.sh'])
@pytest.mark.parametrize('rust', [False, True])
def test_worker_runs_the_rust_version_of_a_payload_with_its_source(tmp_path, name, rust):
    """Runs the lines of the start script that choose the program, with short stand-in folders."""
    text = (CLOUD / name).read_text(encoding='utf-8')
    block = text[text.index('[ -n "$DSSAT_CSM" ]'):text.index('for file in /opt/dssat/DSSATPRO')]
    here = bash_path(tmp_path)
    block = block.replace('/opt/dssat', f'{here}/dssat').replace('/tmp/rust_source', f'{here}/moved')
    work = tmp_path / 'work'
    work.mkdir()
    if rust:
        (work / 'rust_source').mkdir()
        (work / 'rust_source' / 'Cargo.toml').write_text('')
        (work / 'build_rust.sh').write_bytes(b'[ -f "$1/Cargo.toml" ] || exit 9\necho building >&2\necho "$2/dssat-csm"\n')
    script = tmp_path / 'block.sh'
    script.write_bytes(('set -euo pipefail\nexport PATH="/usr/bin:/bin:$PATH"\nunset DSSAT_ROOT\nDSSAT_CSM=fortran\n' + f'WORK_DIR="{here}/work"\n' + block
                        + '\nbash -c \'echo "$DSSAT_CSM|${DSSAT_ROOT:-none}"\'\n').encode())
    completed = subprocess.run([bash_binary(), bash_path(script)], capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
    expected = f'{here}/dssat-rust/dssat-csm|{here}/dssat' if rust else 'fortran|none'
    assert completed.stdout.strip() == expected


def test_oci_startup_scripts_initialize_home_before_path():
    for name in ('oci_worker_startup.sh', 'oci_orchestrator_startup.sh'):
        text = (CLOUD / name).read_text(encoding='utf-8')
        assert 'HOME=' in text, f'{name} must initialize HOME before $HOME under set -u'
        assert text.index('HOME=') < text.index('$HOME/bin'), f'{name} must define HOME before expanding $HOME'


def test_oci_startup_scripts_use_isolated_oci_cli_venv():
    for name in ('oci_worker_startup.sh', 'oci_orchestrator_startup.sh'):
        text = (CLOUD / name).read_text(encoding='utf-8')
        assert 'python3-venv' in text
        assert '/opt/oci-cli' in text
        assert '--break-system-packages -q oci-cli' not in text
