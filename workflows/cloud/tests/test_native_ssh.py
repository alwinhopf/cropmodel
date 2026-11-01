"""Native transport never prompts and pins keys to immutable GCE instance IDs."""
import json
import os
import subprocess
import sys
import pytest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cloud_runner
import job_controller
import native_ssh


@pytest.mark.parametrize('command_timeout,transfer_timeout', [(300, 600), (1800, 7200)])
def test_native_transport_is_batch_only_and_pins_instance_key(tmp_path, monkeypatch, command_timeout, transfer_timeout):
    home = tmp_path / 'home'
    (home / '.ssh').mkdir(parents=True)
    (home / '.ssh/google_compute_engine').write_text('test fixture, not a real key')
    binary = tmp_path / 'Windows/System32/OpenSSH'
    binary.mkdir(parents=True)
    for name in ('ssh.exe', 'scp.exe'):
        (binary / name).write_text('mock executable')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    monkeypatch.setenv('WINDIR', str(tmp_path / 'Windows'))
    monkeypatch.setenv('CROPMODEL_SSH_USER', 'fixture-user')
    monkeypatch.setenv('CROPMODEL_COMMAND_TIMEOUT_SECONDS', str(command_timeout))
    monkeypatch.setenv('CROPMODEL_TRANSFER_TIMEOUT_SECONDS', str(transfer_timeout))
    if os.name != 'nt':
        monkeypatch.setattr(native_ssh.shutil, 'which', lambda name: str(binary / (name + '.exe')))
    # Record original methods for fixture cleanup after the explicit installer.
    monkeypatch.setattr(job_controller.RemoteJob, 'command', job_controller.RemoteJob.command)
    monkeypatch.setattr(job_controller.RemoteJob, 'scp', job_controller.RemoteJob.scp)
    api_calls, transport_calls = [], []
    def api(args, **kwargs):
        api_calls.append(args)
        return subprocess.CompletedProcess(args, 0, json.dumps({'id': '12345', 'networkInterfaces': [{'accessConfigs': [{'natIP': '192.0.2.5'}]}]}), '')
    def run(args, **kwargs):
        transport_calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, '', '')
    monkeypatch.setattr(cloud_runner, 'run_command', api)
    monkeypatch.setattr(native_ssh.subprocess, 'run', run)
    native_ssh.install_native_transport.cache_clear()
    try:
        native_ssh.install_native_transport()
        job = job_controller.RemoteJob('gcloud', 'project', 'zone', 'instance')
        job.command('status')
        job.command('status again')
        job.scp('/tmp/results.tar.gz', tmp_path / 'results.tar.gz')
        assert len(api_calls) == 1
        assert all('BatchMode=yes' in args and 'StrictHostKeyChecking=accept-new' in args for args, _ in transport_calls)
        assert all('HostKeyAlias=compute.12345' in args for args, _ in transport_calls)
        assert all('StrictHostKeyChecking=no' not in args for args, _ in transport_calls)
        assert [kwargs['timeout'] for _, kwargs in transport_calls] == [command_timeout, command_timeout, transfer_timeout]
        assert all(kwargs['stdin'] == subprocess.DEVNULL for _, kwargs in transport_calls)
        assert '-n' in transport_calls[0][0] and '-T' in transport_calls[0][0]
        assert 'fixture-user@192.0.2.5' in transport_calls[0][0]
    finally:
        native_ssh.install_native_transport.cache_clear()


def test_native_timeouts_reject_unbounded_values(monkeypatch):
    monkeypatch.setenv('CROPMODEL_TRANSFER_TIMEOUT_SECONDS', '0')
    native_ssh.install_native_transport.cache_clear()
    with pytest.raises(ValueError, match='timeout'):
        native_ssh.install_native_transport()


def test_large_sdk_transfer_timeout_is_forwarded(monkeypatch):
    calls = []
    monkeypatch.setattr(cloud_runner.subprocess, 'run', lambda *args, **kwargs: calls.append(kwargs) or subprocess.CompletedProcess(args, 0, '', ''))
    cloud_runner.run_command(['fixture-command'], timeout=7200)
    assert calls[0]['timeout'] == 7200


def test_native_transport_prefers_internal_ip_when_requested(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    (home / '.ssh').mkdir(parents=True)
    (home / '.ssh/google_compute_engine').write_text('test fixture')
    binary = tmp_path / 'Windows/System32/OpenSSH'
    binary.mkdir(parents=True)
    for name in ('ssh.exe', 'scp.exe'):
        (binary / name).write_text('mock executable')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    monkeypatch.setenv('WINDIR', str(tmp_path / 'Windows'))
    monkeypatch.setenv('CROPMODEL_SSH_USER', 'cropmodel')
    monkeypatch.setenv('CROPMODEL_INTERNAL_IP', '1')
    if os.name != 'nt':
        monkeypatch.setattr(native_ssh.shutil, 'which', lambda name: str(binary / (name + '.exe')))
    monkeypatch.setattr(job_controller.RemoteJob, 'command', job_controller.RemoteJob.command)
    monkeypatch.setattr(job_controller.RemoteJob, 'scp', job_controller.RemoteJob.scp)
    transport_calls = []
    monkeypatch.setattr(
        cloud_runner,
        'run_command',
        lambda args, **kwargs: subprocess.CompletedProcess(
            args,
            0,
            json.dumps({'id': '999', 'networkInterfaces': [{'networkIP': '10.132.0.99', 'accessConfigs': [{'natIP': '192.0.2.99'}]}]}),
            '',
        ),
    )
    monkeypatch.setattr(
        native_ssh.subprocess,
        'run',
        lambda args, **kwargs: transport_calls.append(args) or subprocess.CompletedProcess(args, 0, '', ''),
    )
    native_ssh.install_native_transport.cache_clear()
    try:
        native_ssh.install_native_transport()
        job = job_controller.RemoteJob('gcloud', 'project', 'zone', 'instance')
        job.command('status')
        assert 'cropmodel@10.132.0.99' in transport_calls[0]
    finally:
        native_ssh.install_native_transport.cache_clear()
