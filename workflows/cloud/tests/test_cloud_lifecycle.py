"""Offline behavioral checks: never create a VM or contact Google."""
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path
from unittest.mock import Mock
import pytest

CLOUD = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLOUD))
import cloud_io
import job_controller as controller


def result(code=0, stdout='', stderr=''):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def test_transfer_roundtrip_excludes_in_progress_files(tmp_path):
    source = tmp_path / 'source'
    (source / 'checkpoints').mkdir(parents=True)
    (source / 'checkpoints/00000001.json.gz').write_bytes(b'complete')
    (source / 'half.tmp').write_bytes(b'partial')
    archive = tmp_path / 'transfer.tar.gz'
    cloud_io.export_results(source, archive)
    dest = tmp_path / 'dest'
    inventory = cloud_io.import_results(archive, dest)
    assert list(inventory) == ['checkpoints/00000001.json.gz']
    assert (dest / 'checkpoints/00000001.json.gz').read_bytes() == b'complete'


@pytest.mark.parametrize('name', ['../escape', '/escape', 'C:/escape', 'a\\b'])
def test_transfer_rejects_traversal(tmp_path, name):
    archive = tmp_path / 'malicious.tar.gz'
    with tarfile.open(archive, 'w:gz') as tar:
        for member, data in [(name, b'bad'), ('transfer_manifest.json', json.dumps({name: 'hash'}).encode())]:
            info = tarfile.TarInfo(member)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    with pytest.raises(ValueError):
        cloud_io.import_results(archive, tmp_path / 'results')


def test_checksum_failure_does_not_publish(tmp_path):
    archive = tmp_path / 'corrupt.tar.gz'
    with tarfile.open(archive, 'w:gz') as tar:
        for name, data in [('result.csv', b'corrupt'), ('transfer_manifest.json', b'{"result.csv":"wrong"}')]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    destination = tmp_path / 'results'
    with pytest.raises(ValueError, match='Checksum'):
        cloud_io.import_results(archive, destination)
    assert not (destination / 'result.csv').exists()


@pytest.mark.parametrize('machine,count', [('c2d-highcpu-4', 8), ('c2d-highcpu-16', 2), ('c2d-highcpu-32', 1), ('unknown', 1)])
def test_quota_bounds(machine, count):
    with pytest.raises(ValueError):
        controller.validate_resources(machine, count)


def test_names_are_unique_and_valid():
    names = [controller.new_ids()[1] for _ in range(1000)]
    assert len(set(names)) == 1000
    assert all(len(n) <= 63 and n.startswith('cropmodel-') for n in names)


@pytest.fixture
def fake_cloud(monkeypatch, tmp_path):
    calls, creates = [], []
    def run(args, **kwargs):
        calls.append(args)
        if args[1:4] == ['compute', 'instances', 'create']:
            spec = next(a.split('=', 1)[1] for a in args if a.startswith('--metadata-from-file='))
            metadata = {k: Path(v).read_text() for k, v in (item.split('=', 1) for item in spec.split(','))}
            creates.append((args, metadata))
        if args[1:4] == ['compute', 'instances', 'list']:
            return result(stdout='RUNNING' if '--format=value(status)' in args else '')
        return result()
    monkeypatch.setattr(controller.cli, 'find_gcloud_binary', lambda: 'gcloud')
    monkeypatch.setattr(controller.cli, 'ensure_gcs_bucket', lambda *a: 'gs://test')
    monkeypatch.setattr(controller.cli, 'run_command', run)
    monkeypatch.setattr(controller.time, 'sleep', lambda _: None)
    payload = tmp_path / 'payload.tar.gz'
    payload.write_bytes(b'inputs only')
    return payload, calls, creates


def test_default_has_no_cloud_results_and_preserves_command(fake_cloud, monkeypatch, tmp_path):
    payload, calls, creates = fake_cloud
    states = iter([{'status': 'READY'}, {'status': 'DONE', 'exit_code': 0}])
    monkeypatch.setattr(controller.RemoteJob, 'status', lambda self: next(states))
    restore, snapshot = Mock(), Mock()
    monkeypatch.setattr(controller.RemoteJob, 'restore', restore)
    monkeypatch.setattr(controller.RemoteJob, 'snapshot', snapshot)
    command = 'TREATMENTS=2,3,4,5,7,8,9,10 python3 worker.py'
    assert controller.submit_job(payload, command, project_id='explicit-project', output_dir=tmp_path / 'out') == 0
    metadata = creates[0][1]
    assert metadata['store-results-in-cloud'] == 'false'
    assert metadata['run-cmd'] == command
    assert metadata['payload-sha256'] == cloud_io.sha256_file(payload)
    assert metadata['weather-on-disk'] == 'false'
    assert any(a.startswith('--max-run-duration=') for a in creates[0][0])
    assert all('/runs/' not in str(c) for c in calls if 'storage' in c)
    deletes = [c for c in calls if c[1:4] == ['compute', 'instances', 'delete']]
    assert deletes and all('--project=explicit-project' in c for c in deletes)
    restore.assert_called_once()
    snapshot.assert_called_once()


def test_large_collection_window_is_propagated_and_server_bounded(fake_cloud, monkeypatch, tmp_path):
    payload, _, creates = fake_cloud
    monkeypatch.setattr(controller.RemoteJob, 'status', lambda self: {'status': 'DONE', 'exit_code': 0})
    monkeypatch.setattr(controller.RemoteJob, 'snapshot', Mock())
    assert controller.submit_job(payload, 'worker', project_id='p', output_dir=tmp_path / 'out',
                                 timeout_seconds=86400, collection_timeout_seconds=7200, weather_on_disk=True) == 0
    assert creates[0][1]['collection-timeout-seconds'] == '7200'
    assert creates[0][1]['weather-on-disk'] == 'true'
    assert '--max-run-duration=93900s' in creates[0][0]


def test_results_on_disk_boot_disk_and_custom_bucket(fake_cloud, monkeypatch, tmp_path):
    payload, calls, creates = fake_cloud
    buckets = []
    monkeypatch.setattr(controller.cli, 'ensure_gcs_bucket', lambda gcloud, name, loc, proj: buckets.append((name, loc, proj)) or f'gs://{name}')
    monkeypatch.setattr(controller.RemoteJob, 'status', lambda self: {'status': 'DONE', 'exit_code': 0})
    monkeypatch.setattr(controller.RemoteJob, 'snapshot', Mock())
    assert controller.submit_job(
        payload, 'worker', project_id='p', output_dir=tmp_path / 'out',
        machine_type='n2d-standard-16', results_on_disk=True, boot_disk_gb=80, bucket_name='custom-bucket'
    ) == 0
    assert buckets == [('custom-bucket', 'europe-west1', 'p')]
    assert creates[0][1]['results-on-disk'] == 'true'
    assert '--boot-disk-size=80GB' in creates[0][0]
    assert '--machine-type=n2d-standard-16' in creates[0][0]


@pytest.mark.parametrize('machine,count,cpus', [
    ('c2d-highcpu-8', 3, 8),
    ('c2d-standard-16', 1, 16),
    ('c3d-highcpu-8', 2, 8),
    ('n2-highmem-8', 2, 8),
    ('n2d-standard-4', 4, 4),
    ('e2-standard-8', 2, 8),
])
def test_expanded_machine_families_accepted(machine, count, cpus):
    assert controller.validate_resources(machine, count) == cpus


@pytest.mark.parametrize('marker', [{'status': 'ERROR', 'exit_code': 1}, {'status': 'DONE', 'exit_code': 2}, {'status': 'DONE'}])
def test_error_markers_never_succeed(fake_cloud, monkeypatch, tmp_path, marker):
    payload, calls, _ = fake_cloud
    monkeypatch.setattr(controller.RemoteJob, 'status', lambda self: marker)
    monkeypatch.setattr(controller.RemoteJob, 'snapshot', Mock())
    with pytest.raises(RuntimeError, match='Worker failed'):
        controller.submit_job(payload, 'worker', project_id='p', output_dir=tmp_path / 'out')
    assert any(c[1:4] == ['compute', 'instances', 'delete'] for c in calls)


def test_download_failure_preserves_guest_collection_window(fake_cloud, monkeypatch, tmp_path):
    payload, calls, _ = fake_cloud
    monkeypatch.setattr(controller.RemoteJob, 'status', lambda self: {'status': 'DONE', 'exit_code': 0})
    monkeypatch.setattr(controller.RemoteJob, 'snapshot', Mock(side_effect=ValueError('Checksum mismatch')))
    with pytest.raises(ValueError, match='Checksum'):
        controller.submit_job(payload, 'worker', project_id='p', output_dir=tmp_path / 'out')
    assert not any(c[1:4] == ['compute', 'instances', 'delete'] for c in calls)
    assert not any('COLLECTED' in str(c) for c in calls)


def test_timeout_fails_and_deletes(fake_cloud, monkeypatch, tmp_path):
    payload, calls, _ = fake_cloud
    monkeypatch.setattr(controller.RemoteJob, 'status', lambda self: None)
    ticks = iter([0, 0, 61])
    monkeypatch.setattr(controller.time, 'monotonic', lambda: next(ticks))
    with pytest.raises(TimeoutError):
        controller.submit_job(payload, 'worker', project_id='p', output_dir=tmp_path / 'out', timeout_seconds=60)
    assert any(c[1:4] == ['compute', 'instances', 'delete'] for c in calls)


def test_no_wait_requires_explicit_cloud_storage(fake_cloud, tmp_path):
    payload, calls, _ = fake_cloud
    with pytest.raises(ValueError, match='no-wait'):
        controller.submit_job(payload, 'worker', project_id='p', output_dir=tmp_path / 'out', poll=False)
    assert calls == []


def test_explicit_cloud_storage_detach(fake_cloud, tmp_path):
    payload, calls, creates = fake_cloud
    assert controller.submit_job(payload, 'worker', project_id='p', output_dir=tmp_path / 'out', poll=False, store_results_in_cloud=True) == 0
    assert creates[0][1]['store-results-in-cloud'] == 'true'
    assert not any(c[1:4] == ['compute', 'instances', 'delete'] for c in calls)


def test_preemption_retries_from_local_checkpoints(fake_cloud, monkeypatch, tmp_path):
    payload, _, creates = fake_cloud
    restored = []
    original = controller.cli.run_command
    def run(args, **kwargs):
        if '--format=value(status)' in args and len(creates) == 1:
            return result(stdout='')
        return original(args, **kwargs)
    monkeypatch.setattr(controller.cli, 'run_command', run)
    states = iter([{'status': 'READY'}, {'status': 'READY'}, {'status': 'DONE', 'exit_code': 0}])
    monkeypatch.setattr(controller.RemoteJob, 'status', lambda self: next(states))
    monkeypatch.setattr(controller.RemoteJob, 'restore', lambda self, path: restored.append(path))
    monkeypatch.setattr(controller.RemoteJob, 'snapshot', Mock())
    assert controller.submit_job(payload, 'worker', project_id='p', output_dir=tmp_path / 'out', spot_retries=1) == 0
    assert len(creates) == 2 and len(restored) == 2 and restored[0] == restored[1]
    assert creates[0][0][4] != creates[1][0][4]


def test_launch_timeout_still_verifies_deletion(fake_cloud, monkeypatch, tmp_path):
    payload, calls, _ = fake_cloud
    original = controller.cli.run_command
    def run(args, **kwargs):
        if args[1:4] == ['compute', 'instances', 'create']:
            raise subprocess.TimeoutExpired(args, 900)
        return original(args, **kwargs)
    monkeypatch.setattr(controller.cli, 'run_command', run)
    with pytest.raises(subprocess.TimeoutExpired):
        controller.submit_job(payload, 'worker', project_id='p', output_dir=tmp_path / 'out')
    assert any(c[1:4] == ['compute', 'instances', 'delete'] for c in calls)


def test_unverified_deletion_is_an_error(monkeypatch):
    monkeypatch.setattr(controller.cli, 'run_command', lambda *a, **k: result(1, stderr='Permission denied'))
    monkeypatch.setattr(controller.time, 'sleep', lambda _: None)
    with pytest.raises(RuntimeError, match='Could not verify deletion'):
        controller.RemoteJob('gcloud', 'explicit-project', 'europe-west1-b', 'name').delete()


def test_restore_does_not_replace_new_guest_provenance(tmp_path):
    source = tmp_path / 'results'
    (source / 'checkpoints').mkdir(parents=True)
    (source / 'checkpoints/point.json.gz').write_bytes(b'checkpoint')
    (source / 'binary.sha256').write_text('previous binary')
    archive = tmp_path / 'resume.tar.gz'
    cloud_io.export_results(source, archive, prefixes=('checkpoints/', 'raw_summaries/'))
    with tarfile.open(archive) as stream:
        assert 'checkpoints/point.json.gz' in stream.getnames()
        assert 'binary.sha256' not in stream.getnames()


def test_status_polling_reuses_one_key_expiration(monkeypatch):
    calls = []
    monkeypatch.setattr(controller.cli, 'run_command', lambda args, **kw: calls.append(args) or result())
    job = controller.RemoteJob('gcloud', 'project', 'europe-west1-b', 'name')
    job.command('first')
    job.command('second')
    expirations = [[v for v in args if v.startswith('--ssh-key-expiration=')] for args in calls]
    assert expirations[0] and expirations[0] == expirations[1]
    assert all('--ssh-key-expire-after=1d' not in args for args in calls)


def test_new_remote_job_refreshes_ssh_key_expiration(monkeypatch):
    exps = iter(['2026-11-01T00:00:00Z', '2026-11-02T00:00:00Z'])
    monkeypatch.setattr(controller, '_new_ssh_key_expiration', lambda: next(exps))
    calls = []
    monkeypatch.setattr(controller.cli, 'run_command', lambda args, **kw: calls.append(args) or result())
    job1 = controller.RemoteJob('gcloud', 'project', 'europe-west1-b', 'vm1')
    job2 = controller.RemoteJob('gcloud', 'project', 'europe-west1-b', 'vm2')
    job1.command('a')
    job2.command('b')
    assert '--ssh-key-expiration=2026-11-01T00:00:00Z' in calls[0]
    assert '--ssh-key-expiration=2026-11-02T00:00:00Z' in calls[1]
