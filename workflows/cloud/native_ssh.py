"""Opt-in, non-interactive OpenSSH transport for public-IP GCE workers on Windows.

The existing GCE key stays local. Instance identity/IP comes from the authenticated
Compute API. accept-new trusts the first key for that immutable instance ID and
rejects changed keys; no TLS or SSH host-key checks are disabled.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import getpass
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def install_native_transport():
    try:
        from . import cloud_runner as cli
    except ImportError:
        import cloud_runner as cli
    try:
        from .job_controller import RemoteJob
    except ImportError:
        from job_controller import RemoteJob
    command_timeout = int(os.environ.get('CROPMODEL_COMMAND_TIMEOUT_SECONDS', '300'))
    transfer_timeout = int(os.environ.get('CROPMODEL_TRANSFER_TIMEOUT_SECONDS', '600'))
    if not 60 <= command_timeout <= 3600 or not 60 <= transfer_timeout <= 7200:
        raise ValueError('Native command/transfer timeout outside supported bounds')
    base = Path(os.environ.get("WINDIR", "C:/Windows")) / "System32/OpenSSH"
    ssh = base / "ssh.exe" if os.name == "nt" else Path(shutil.which("ssh") or "")
    scp = base / "scp.exe" if os.name == "nt" else Path(shutil.which("scp") or "")
    key = Path.home() / ".ssh/google_compute_engine"
    if not ssh.is_file() or not scp.is_file() or not key.is_file():
        raise RuntimeError("Native OpenSSH and the existing GCE key are required")
    hosts = Path.home() / ".ssh/cropmodel_compute_known_hosts"
    hosts.parent.mkdir(parents=True, exist_ok=True)
    endpoints = {}
    lock = threading.Lock()

    def options(job):
        identity = job.project, job.zone, job.name
        with lock:
            endpoint = endpoints.get(identity)
        if endpoint is None:
            response = cli.run_command([job.gcloud, "compute", "instances", "describe", job.name,
                                        f"--project={job.project}", f"--zone={job.zone}", "--format=json"])
            instance = json.loads(response.stdout)
            net_if = instance["networkInterfaces"][0]
            if os.environ.get("CROPMODEL_INTERNAL_IP") == "1" and net_if.get("networkIP"):
                ip = net_if["networkIP"]
            else:
                ip = net_if["accessConfigs"][0]["natIP"]
            import ipaddress
            ip = str(ipaddress.ip_address(ip))
            # The existing key comment is the GCE login name for this workspace.
            user = os.environ.get("CROPMODEL_SSH_USER", getpass.getuser())
            endpoint = (f"{user}@{ip}", "compute." + str(instance["id"]))
            with lock:
                endpoints[identity] = endpoint
        remote, alias = endpoint
        return remote, ["-i", str(key), "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
                        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
                        "-o", "StrictHostKeyChecking=accept-new", "-o", f"HostKeyAlias={alias}",
                        "-o", f"UserKnownHostsFile={hosts}"]

    def command(job, command, check=True):
        remote, flags = options(job)
        return subprocess.run([str(ssh), "-n", "-T", *flags, remote, command], capture_output=True,
                              stdin=subprocess.DEVNULL, text=True, check=check, timeout=command_timeout)

    def copy(job, source, destination, upload=False):
        remote, flags = options(job)
        # -O uses SCP's predictable legacy protocol with these explicit paths;
        # no wildcard or arbitrary shell path is accepted here.
        args = [str(scp), "-O", *flags]
        args += [str(source), f"{remote}:{destination}"] if upload else [f"{remote}:{source}", str(destination)]
        return subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL,
                              text=True, check=True, timeout=transfer_timeout)

    RemoteJob.command = command
    RemoteJob.scp = copy
