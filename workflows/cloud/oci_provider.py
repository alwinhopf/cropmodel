"""Oracle Cloud Infrastructure (OCI) backend for bounded CropModel workers and orchestrators.

Reuses OpenSSH (ssh/scp -O) and OCI Object Storage pre-conditioned leases to provide
the same admission bounds, Spot/preemptible recovery, checksummed collection, and
opt-in cloud result storage contracts as the Google Cloud implementation.
"""
from __future__ import annotations

import configparser
import getpass
import hashlib
import ipaddress
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:
    from . import cloud_runner as cli
except ImportError:
    import cloud_runner as cli
try:
    from .cloud_io import export_results, import_results, sha256_file
except ImportError:
    from cloud_io import export_results, import_results, sha256_file
try:
    from . import resource_admission as admission
except ImportError:
    import resource_admission as admission

REMOTE = "/var/lib/cropmodel"
_STAGING_LOCK = threading.Lock()
SUPPORTED_PROVIDERS: tuple[str, ...] = ("gcp", "oci")

OCI_DEFAULT_WORKER_MACHINE = "VM.Standard.E5.Flex:8ocpu-32gb"
OCI_DEFAULT_SHARDED_MACHINE = "VM.Standard.E5.Flex:2ocpu-16gb"
OCI_DEFAULT_ORCHESTRATOR_MACHINE = "VM.Standard.E5.Flex:1ocpu-8gb"
OCI_MIN_BOOT_DISK_GB = 50
OCI_MAX_BOOT_DISK_GB = 500

OCI_FIXED_SHAPES: dict[str, dict[str, Any]] = {
    # Conservative 2-vCPU accounting aligns E2.1.Micro with e2-micro/e2-small coordinators.
    "VM.Standard.E2.1.Micro": {"ocpus": 1, "vcpus": 2, "memory_gb": 1, "flex": False},
    "VM.Standard.E2.1": {"ocpus": 1, "vcpus": 2, "memory_gb": 8, "flex": False},
    "VM.Standard.E2.2": {"ocpus": 2, "vcpus": 4, "memory_gb": 16, "flex": False},
    "VM.Standard.E2.4": {"ocpus": 4, "vcpus": 8, "memory_gb": 32, "flex": False},
    "VM.Standard.E2.8": {"ocpus": 8, "vcpus": 16, "memory_gb": 64, "flex": False},
    "VM.Standard2.1": {"ocpus": 1, "vcpus": 2, "memory_gb": 15, "flex": False},
    "VM.Standard2.2": {"ocpus": 2, "vcpus": 4, "memory_gb": 30, "flex": False},
    "VM.Standard2.4": {"ocpus": 4, "vcpus": 8, "memory_gb": 60, "flex": False},
    "VM.Standard2.8": {"ocpus": 8, "vcpus": 16, "memory_gb": 120, "flex": False},
}

OCI_FLEX_SHAPES: dict[str, dict[str, int]] = {
    "VM.Standard.E3.Flex": {"vcpus_per_ocpu": 2, "default_ocpus": 4, "default_mem_per_ocpu": 8, "max_mem_per_ocpu": 64},
    "VM.Standard.E4.Flex": {"vcpus_per_ocpu": 2, "default_ocpus": 4, "default_mem_per_ocpu": 8, "max_mem_per_ocpu": 64},
    "VM.Standard.E5.Flex": {"vcpus_per_ocpu": 2, "default_ocpus": 4, "default_mem_per_ocpu": 8, "max_mem_per_ocpu": 64},
    "VM.Standard3.Flex": {"vcpus_per_ocpu": 2, "default_ocpus": 4, "default_mem_per_ocpu": 8, "max_mem_per_ocpu": 64},
    "VM.Optimized3.Flex": {"vcpus_per_ocpu": 2, "default_ocpus": 4, "default_mem_per_ocpu": 8, "max_mem_per_ocpu": 14},
    "VM.Standard.A1.Flex": {"vcpus_per_ocpu": 1, "default_ocpus": 4, "default_mem_per_ocpu": 6, "max_mem_per_ocpu": 64},
    "VM.Standard.A2.Flex": {"vcpus_per_ocpu": 2, "default_ocpus": 4, "default_mem_per_ocpu": 8, "max_mem_per_ocpu": 64},
}

OCI_ORCHESTRATOR_SHAPES: tuple[str, ...] = (
    "VM.Standard.E2.1.Micro",
    "VM.Standard.E2.1",
    "VM.Standard.E2.2",
    "VM.Standard.E3.Flex",
    "VM.Standard.E4.Flex",
    "VM.Standard.E5.Flex",
    "VM.Standard3.Flex",
    "VM.Optimized3.Flex",
    "VM.Standard.A1.Flex",
    "VM.Standard.A2.Flex",
)

_CAPACITY_ERROR_TOKENS: tuple[str, ...] = (
    "OutOfHostCapacity",
    "out of host capacity",
    "LimitExceeded",
    "InsufficientCapacity",
    "InternalError",
)


def normalize_provider(provider: str | None) -> str:
    """Validate and normalize cloud provider selector ('gcp' or 'oci')."""
    val = (provider or os.environ.get("CROPMODEL_CLOUD_PROVIDER") or "gcp").strip().lower()
    if val not in SUPPORTED_PROVIDERS:
        raise ValueError(f"Unsupported cloud provider '{provider}'. Supported: {', '.join(SUPPORTED_PROVIDERS)}")
    return val


def find_oci_binary() -> str:
    """Locate the OCI CLI executable on Windows, macOS, or Linux."""
    names = ["oci.exe", "oci.cmd", "oci.bat", "oci"] if platform.system() == "Windows" else ["oci"]
    for name in names:
        found = shutil.which(name)
        if found:
            return found

    candidates = [
        "/opt/homebrew/bin/oci",
        "/usr/local/bin/oci",
        os.path.expanduser("~/bin/oci"),
        os.path.expanduser("~/lib/oracle-cli/bin/oci"),
    ]
    if platform.system() == "Windows":
        local_app = os.environ.get("LOCALAPPDATA", os.path.expanduser(r"~\AppData\Local"))
        candidates = [
            os.path.expanduser(r"~\bin\oci.exe"),
            os.path.expanduser(r"~\bin\oci.cmd"),
            os.path.expanduser(r"~\lib\oracle-cli\Scripts\oci.exe"),
            os.path.join(local_app, "Programs", "Oracle", "oci-cli", "oci.exe"),
            r"C:\Program Files\Oracle\oci_cli\oci.exe",
            r"C:\Program Files (x86)\Oracle\oci_cli\oci.exe",
        ] + candidates
    for candidate in candidates:
        if os.path.isfile(candidate) and (platform.system() == "Windows" or os.access(candidate, os.X_OK)):
            return candidate

    raise FileNotFoundError(
        "The Oracle Cloud Infrastructure CLI ('oci') was not found in PATH.\n"
        "Install OCI CLI: https://docs.oracle.com/en-us/iaas/Content/API/SDKDocs/cliinstall.htm\n"
        "Then configure credentials via: oci setup config"
    )


def oci_cli_command(
    oci_bin: str,
    *args: str,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
) -> list[str]:
    """Build an OCI CLI argument vector forwarding optional config-file and profile flags."""
    cmd = [oci_bin]
    if oci_config:
        cmd += ["--config-file", str(oci_config)]
    if oci_profile:
        cmd += ["--profile", str(oci_profile)]
    cmd.extend(args)
    return cmd


def run_oci(
    oci_bin: str,
    args: list[str] | tuple[str, ...],
    *,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    check: bool = True,
    capture: bool = True,
    timeout: int = 900,
) -> subprocess.CompletedProcess[str]:
    """Execute an OCI CLI subcommand using the shared runner."""
    cmd = oci_cli_command(oci_bin, *args, oci_config=oci_config, oci_profile=oci_profile)
    return cli.run_command(cmd, check=check, capture=capture, timeout=timeout)


def load_oci_config(
    config_path: Path | str | None = None,
    profile: str | None = None,
) -> dict[str, str]:
    """Parse ~/.oci/config (or configured path/profile) using stdlib configparser."""
    resolved_path = Path(
        config_path
        or os.environ.get("OCI_CLI_CONFIG_FILE")
        or (Path.home() / ".oci" / "config")
    ).expanduser()
    if not resolved_path.is_file():
        return {}
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(resolved_path, encoding="utf-8")
    target_profile = profile or os.environ.get("OCI_CLI_PROFILE") or "DEFAULT"
    if target_profile == "DEFAULT":
        return {k.lower(): v.strip() for k, v in parser.defaults().items() if v is not None}
    if not parser.has_section(target_profile):
        raise ValueError(f"OCI config profile '{target_profile}' not found in {resolved_path}")
    return {k.lower(): v.strip() for k, v in parser.items(target_profile) if v is not None}


def resolve_oci_ssh_keys(ssh_key_file: Path | str | None = None) -> tuple[Path, Path]:
    """Locate a local private/public SSH keypair for OCI compute instances."""
    raw = ssh_key_file or os.environ.get("OCI_SSH_KEY_FILE") or os.environ.get("CROPMODEL_SSH_KEY_FILE")
    if raw:
        candidate = Path(raw).expanduser()
        if candidate.suffix == ".pub":
            pub_path = candidate
            priv_path = candidate.with_suffix("")
        else:
            priv_path = candidate
            pub_path = Path(str(candidate) + ".pub")
        if not priv_path.is_file() or not pub_path.is_file():
            raise ValueError(f"OCI SSH keypair missing private or public file: {priv_path} / {pub_path}")
        return priv_path, pub_path

    ssh_dir = Path.home() / ".ssh"
    for stem in ("id_ed25519", "id_rsa", "oci_compute", "google_compute_engine"):
        priv = ssh_dir / stem
        pub = ssh_dir / f"{stem}.pub"
        if priv.is_file() and pub.is_file():
            return priv, pub

    raise ValueError(
        "No local SSH keypair found in ~/.ssh for OCI VM access.\n"
        "Create one with: ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519 -N \"\"\n"
        "Or pass --ssh-key-file / set OCI_SSH_KEY_FILE."
    )


def sanitize_oci_bucket_name(raw_name: str) -> str:
    """Sanitize a default bucket name to valid OCI Object Storage characters."""
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw_name).strip(".-")
    return cleaned[:255] or "dssat-bioenergy-oci"


def resolve_oci_context(
    *,
    project_id: str | None = None,
    region: str | None = None,
    zone: str | None = None,
    compartment_id: str | None = None,
    tenancy_id: str | None = None,
    subnet_id: str | None = None,
    image_id: str | None = None,
    bucket_name: str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
) -> dict[str, Any]:
    """Resolve OCI compartment, tenancy, region, bucket, and optional network/image overrides."""
    cfg = load_oci_config(oci_config, oci_profile)
    resolved_tenancy = tenancy_id or os.environ.get("OCI_TENANCY_OCID") or cfg.get("tenancy")
    resolved_compartment = (
        compartment_id
        or project_id
        or os.environ.get("OCI_COMPARTMENT_ID")
        or cfg.get("compartment-id")
        or resolved_tenancy
    )
    if not resolved_compartment:
        raise ValueError(
            "No OCI compartment or tenancy OCID configured.\n"
            "Pass --compartment-id (or --project), set OCI_COMPARTMENT_ID / OCI_TENANCY_OCID, "
            "or configure ~/.oci/config via 'oci setup config'."
        )
    if not resolved_tenancy and resolved_compartment.startswith("ocid1.tenancy."):
        resolved_tenancy = resolved_compartment

    resolved_region = region or os.environ.get("OCI_REGION") or cfg.get("region")
    if not resolved_region:
        raise ValueError(
            "No OCI region configured.\n"
            "Pass --region (e.g. eu-frankfurt-1), set OCI_REGION, or set region in ~/.oci/config."
        )

    suffix_source = resolved_compartment or resolved_tenancy or "default"
    short_hash = hashlib.sha256(suffix_source.encode("utf-8")).hexdigest()[:12]
    resolved_bucket = bucket_name or os.environ.get("OCI_BUCKET") or f"dssat-bioenergy-{short_hash}"
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,256}", resolved_bucket):
        raise ValueError("Invalid OCI Object Storage bucket name")

    return {
        "tenancy_id": resolved_tenancy,
        "compartment_id": resolved_compartment,
        "region": resolved_region,
        "zone": zone,
        "subnet_id": subnet_id or os.environ.get("OCI_SUBNET_ID"),
        "image_id": image_id or os.environ.get("OCI_IMAGE_ID"),
        "bucket_name": resolved_bucket,
        "oci_config": str(oci_config) if oci_config else None,
        "oci_profile": oci_profile,
    }


def parse_oci_machine_spec(
    machine_type: str | None,
    *,
    ocpus: int | None = None,
    memory_gb: int | None = None,
    max_cpus: int | None = None,
    enforce_budget: bool = True,
    is_orchestrator: bool = False,
) -> dict[str, Any]:
    """Parse an OCI shape specification and enforce CropModel vCPU and memory bounds.

    Supports both fixed shapes (e.g. ``VM.Standard.E2.1.Micro``) and Flex shapes
    (e.g. ``VM.Standard.E4.Flex`` with ``ocpus``/``memory_gb`` or compact notation
    ``VM.Standard.E4.Flex:8ocpu-32gb``).
    """
    raw = (machine_type or (OCI_DEFAULT_ORCHESTRATOR_MACHINE if is_orchestrator else OCI_DEFAULT_WORKER_MACHINE)).strip()
    inline_ocpus: int | None = None
    inline_mem: int | None = None
    shape = raw
    if ":" in raw:
        shape, suffix = raw.split(":", 1)
        m_full = re.fullmatch(r"(\d+)(?:ocpus?)?[-:](\d+)(?:gb)?", suffix, flags=re.IGNORECASE)
        m_cpu = re.fullmatch(r"(\d+)(?:ocpus?)?", suffix, flags=re.IGNORECASE)
        if m_full:
            inline_ocpus = int(m_full.group(1))
            inline_mem = int(m_full.group(2))
        elif m_cpu:
            inline_ocpus = int(m_cpu.group(1))
        else:
            raise ValueError(f"Unsupported OCI shape sizing suffix '{suffix}' in '{raw}'")

    if shape in OCI_FIXED_SHAPES:
        info = OCI_FIXED_SHAPES[shape]
        resolved_ocpus = int(info["ocpus"])
        resolved_mem = int(info["memory_gb"])
        vcpus = int(info["vcpus"])
        flex = False
    elif shape in OCI_FLEX_SHAPES:
        info = OCI_FLEX_SHAPES[shape]
        default_ocpus = 1 if is_orchestrator else int(info["default_ocpus"])
        resolved_ocpus = int(ocpus if ocpus is not None else (inline_ocpus if inline_ocpus is not None else default_ocpus))
        if not 1 <= resolved_ocpus <= 64:
            raise ValueError(f"OCI Flex OCPUs must be between 1 and 64 (got {resolved_ocpus})")
        default_mem = resolved_ocpus * int(info["default_mem_per_ocpu"])
        resolved_mem = int(memory_gb if memory_gb is not None else (inline_mem if inline_mem is not None else default_mem))
        max_mem = resolved_ocpus * int(info["max_mem_per_ocpu"])
        if not resolved_ocpus <= resolved_mem <= max_mem:
            raise ValueError(
                f"OCI memory_gb for {shape} with {resolved_ocpus} OCPUs must be between {resolved_ocpus} and {max_mem} GB"
            )
        vcpus = resolved_ocpus * int(info["vcpus_per_ocpu"])
        flex = True
    else:
        supported = ", ".join([*sorted(OCI_FLEX_SHAPES), *sorted(OCI_FIXED_SHAPES)])
        raise ValueError(f"Unsupported OCI shape '{shape}'. Supported shapes: {supported}")

    cpus_limit, _ = admission.resolve_quota(max_cpus=max_cpus)
    if enforce_budget and vcpus > cpus_limit:
        raise ValueError(f"OCI shape {shape} ({vcpus} vCPUs) exceeds the {cpus_limit}-vCPU cloud budget")

    if is_orchestrator:
        if shape not in OCI_ORCHESTRATOR_SHAPES or vcpus > 4 or resolved_mem > 32:
            raise ValueError(
                f"Unsupported OCI orchestrator shape '{raw}' ({vcpus} vCPUs, {resolved_mem} GB). "
                f"Use <= 4 vCPUs and <= 32 GB from: {', '.join(OCI_ORCHESTRATOR_SHAPES)}"
            )

    return {
        "shape": shape,
        "ocpus": resolved_ocpus,
        "memory_gb": resolved_mem,
        "vcpus": vcpus,
        "flex": flex,
    }


def oci_machine_vcpus(
    machine_type: str | None,
    *,
    ocpus: int | None = None,
    memory_gb: int | None = None,
    max_cpus: int | None = None,
    enforce_budget: bool = True,
) -> int:
    """Return physical vCPU count for an OCI shape, optionally enforcing the budget."""
    return int(
        parse_oci_machine_spec(
            machine_type,
            ocpus=ocpus,
            memory_gb=memory_gb,
            max_cpus=max_cpus,
            enforce_budget=enforce_budget,
        )["vcpus"]
    )


def validate_oci_orchestrator_machine(
    machine_type: str | None,
    *,
    ocpus: int | None = None,
    memory_gb: int | None = None,
) -> int:
    """Ensure an OCI coordinator VM stays within the lightweight <= 4 vCPU envelope."""
    return int(
        parse_oci_machine_spec(
            machine_type,
            ocpus=ocpus,
            memory_gb=memory_gb,
            enforce_budget=True,
            is_orchestrator=True,
        )["vcpus"]
    )


def get_oci_namespace(
    oci_bin: str,
    *,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
) -> str:
    """Retrieve the OCI Object Storage namespace for the active tenancy."""
    res = run_oci(oci_bin, ["os", "ns", "get"], oci_config=oci_config, oci_profile=oci_profile)
    payload = json.loads(res.stdout or "{}")
    ns = str(payload.get("data", "")).strip()
    if not ns:
        raise RuntimeError(f"Could not determine OCI Object Storage namespace from output: {res.stdout}")
    return ns


def ensure_oci_bucket(
    oci_bin: str,
    namespace: str,
    compartment_id: str,
    bucket_name: str,
    *,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
) -> str:
    """Verify the target OCI Object Storage bucket exists or create it cleanly."""
    check_res = run_oci(
        oci_bin,
        ["os", "bucket", "get", "--namespace-name", namespace, "--name", bucket_name],
        oci_config=oci_config,
        oci_profile=oci_profile,
        check=False,
    )
    if check_res.returncode == 0:
        return bucket_name

    create_res = run_oci(
        oci_bin,
        [
            "os", "bucket", "create",
            "--namespace-name", namespace,
            "--compartment-id", compartment_id,
            "--name", bucket_name,
        ],
        oci_config=oci_config,
        oci_profile=oci_profile,
        check=False,
    )
    if create_res.returncode != 0 and "BucketAlreadyExists" not in (create_res.stderr or ""):
        raise RuntimeError(f"Failed to create OCI bucket '{bucket_name}': {create_res.stderr or create_res.stdout}")
    return bucket_name


def _extract_put_etag(res: subprocess.CompletedProcess[str]) -> str:
    """Return the uploaded object's ETag from `oci os object put` JSON stdout, or ''."""
    if res.returncode != 0 or not (res.stdout or "").strip():
        return ""
    try:
        doc = json.loads(res.stdout)
    except ValueError:
        return ""
    if not isinstance(doc, dict):
        return ""
    data = doc.get("data")
    nested = data if isinstance(data, dict) else {}
    return str(doc.get("etag") or nested.get("etag") or "").strip()


def oci_object_put(
    oci_bin: str,
    namespace: str,
    bucket_name: str,
    object_name: str,
    local_file: Path | str,
    *,
    force: bool = True,
    no_overwrite: bool = False,
    if_none_match: str | None = None,
    if_match: str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    check: bool = True,
    timeout: int = 900,
) -> subprocess.CompletedProcess[str]:
    """Upload a local file to OCI Object Storage."""
    args = [
        "os", "object", "put",
        "--namespace-name", namespace,
        "--bucket-name", bucket_name,
        "--name", object_name,
        "--file", str(local_file),
    ]
    if no_overwrite or if_none_match == "*":
        args.append("--no-overwrite")
    elif if_match:
        args += ["--if-match", if_match, "--force"]
    elif force:
        args.append("--force")
    return run_oci(oci_bin, args, oci_config=oci_config, oci_profile=oci_profile, check=check, timeout=timeout)


def oci_object_get(
    oci_bin: str,
    namespace: str,
    bucket_name: str,
    object_name: str,
    local_file: Path | str,
    *,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    check: bool = True,
    timeout: int = 900,
) -> subprocess.CompletedProcess[str]:
    """Download an object from OCI Object Storage to a local path."""
    Path(local_file).parent.mkdir(parents=True, exist_ok=True)
    args = [
        "os", "object", "get",
        "--namespace-name", namespace,
        "--bucket-name", bucket_name,
        "--name", object_name,
        "--file", str(local_file),
    ]
    return run_oci(oci_bin, args, oci_config=oci_config, oci_profile=oci_profile, check=check, timeout=timeout)


def oci_object_head(
    oci_bin: str,
    namespace: str,
    bucket_name: str,
    object_name: str,
    *,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    check: bool = False,
) -> dict[str, Any] | None:
    """Fetch OCI Object Storage object metadata/headers (including etag)."""
    args = [
        "os", "object", "head",
        "--namespace-name", namespace,
        "--bucket-name", bucket_name,
        "--name", object_name,
    ]
    res = run_oci(oci_bin, args, oci_config=oci_config, oci_profile=oci_profile, check=check)
    if res.returncode != 0 or not (res.stdout or "").strip():
        return None
    return json.loads(res.stdout)


def oci_object_delete(
    oci_bin: str,
    namespace: str,
    bucket_name: str,
    object_name: str,
    *,
    if_match: str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Delete an object from OCI Object Storage."""
    args = [
        "os", "object", "delete",
        "--namespace-name", namespace,
        "--bucket-name", bucket_name,
        "--name", object_name,
        "--force",
    ]
    if if_match:
        args += ["--if-match", if_match]
    return run_oci(oci_bin, args, oci_config=oci_config, oci_profile=oci_profile, check=check)


def oci_object_bulk_delete(
    oci_bin: str,
    namespace: str,
    bucket_name: str,
    prefix: str,
    *,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Delete all OCI Object Storage objects sharing a prefix."""
    args = [
        "os", "object", "bulk-delete",
        "--namespace-name", namespace,
        "--bucket-name", bucket_name,
        "--prefix", prefix,
        "--force",
    ]
    return run_oci(oci_bin, args, oci_config=oci_config, oci_profile=oci_profile, check=check)


def oci_object_sync(
    oci_bin: str,
    namespace: str,
    bucket_name: str,
    prefix: str,
    *,
    src_dir: Path | str | None = None,
    dest_dir: Path | str | None = None,
    exclude: list[str] | tuple[str, ...] = (),
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Synchronize a local directory with an OCI Object Storage prefix."""
    if bool(src_dir) == bool(dest_dir):
        raise ValueError("Specify exactly one of src_dir or dest_dir for oci_object_sync")
    norm_prefix = prefix.rstrip("/") + "/"
    args = [
        "os", "object", "sync",
        "--namespace-name", namespace,
        "--bucket-name", bucket_name,
        "--prefix", norm_prefix,
    ]
    if src_dir:
        args += ["--src-dir", str(src_dir)]
    else:
        Path(dest_dir).mkdir(parents=True, exist_ok=True)
        args += ["--dest-dir", str(dest_dir)]
    for pattern in exclude:
        args += ["--exclude", pattern]
    return run_oci(oci_bin, args, oci_config=oci_config, oci_profile=oci_profile, check=check)


def _download_oci_run_results(
    oci_bin: str,
    namespace: str,
    bucket_name: str,
    job_id: str,
    downloads: Path | str,
    *,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    timeout: int = 1800,
) -> int:
    """Download persisted OCI run results via Object Storage bulk-download and atomic replace."""
    dest_root = Path(downloads)
    dest_root.mkdir(parents=True, exist_ok=True)
    prefix = f"runs/{job_id}/results/"
    with tempfile.TemporaryDirectory(dir=dest_root) as scratch_str:
        scratch = Path(scratch_str)
        run_oci(
            oci_bin,
            [
                "os", "object", "bulk-download",
                "--namespace-name", namespace,
                "--bucket-name", bucket_name,
                "--prefix", prefix,
                "--download-dir", str(scratch),
                "--overwrite",
                "--parallel-operations-count", "8",
            ],
            oci_config=oci_config,
            oci_profile=oci_profile,
            check=True,
            timeout=timeout,
        )
        src_root = scratch / "runs" / job_id / "results"
        if not src_root.is_dir():
            raise RuntimeError(f"OCI bulk-download produced no results directory for runs/{job_id}/results/")
        moved = 0
        for src in sorted(src_root.rglob("*")):
            if not src.is_file():
                continue
            rel = src.relative_to(src_root)
            dst = dest_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".dl.tmp")
            os.replace(src, tmp)
            os.replace(tmp, dst)
            moved += 1
        if moved == 0:
            raise RuntimeError(f"OCI bulk-download returned 0 files for runs/{job_id}/results/")
        return moved


def _oci_instance_vcpus(instance: dict[str, Any]) -> int:
    shape = str(instance.get("shape") or "")
    shape_cfg = instance.get("shape-config") or instance.get("shapeConfig") or {}
    raw_ocpus = shape_cfg.get("ocpus")
    if shape in OCI_FLEX_SHAPES:
        ocpus = int(float(raw_ocpus)) if raw_ocpus is not None else OCI_FLEX_SHAPES[shape]["default_ocpus"]
        return ocpus * OCI_FLEX_SHAPES[shape]["vcpus_per_ocpu"]
    if shape in OCI_FIXED_SHAPES:
        return int(OCI_FIXED_SHAPES[shape]["vcpus"])
    if raw_ocpus is not None:
        return int(float(raw_ocpus)) * 2
    raise ValueError(f"Unsupported or unknown active OCI shape '{shape}'")


@contextmanager
def oci_admit(
    oci_bin: str,
    compartment_id: str,
    cpus: int,
    *,
    max_cpus: int | None = None,
    max_workers: int | None = None,
    lease_wait_seconds: int | None = None,
    bucket_name: str | None = None,
    namespace: str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
):
    """Acquire an ETag-checked OCI Object Storage admission lease and enforce worker/vCPU caps."""
    max_cpus, max_workers = admission.resolve_quota(max_cpus=max_cpus, max_workers=max_workers)
    if cpus <= 0 or cpus > max_cpus:
        raise ValueError(f"Requested OCI vCPUs exceed quota ({cpus} vs {max_cpus})")
    wait = int(os.environ.get("CROPMODEL_LEASE_WAIT_SECONDS", "300")) if lease_wait_seconds is None else int(lease_wait_seconds)
    if not 10 <= wait <= 3600:
        raise ValueError("Invalid lease wait bound")

    with admission._LOCAL_ADMISSION_LOCK:
        ns = namespace or get_oci_namespace(oci_bin, oci_config=oci_config, oci_profile=oci_profile)
        comp_hash = hashlib.sha256(compartment_id.encode("utf-8")).hexdigest()[:12]
        lease_bucket = (
            os.environ.get("CROPMODEL_ADMISSION_BUCKET")
            or bucket_name
            or f"dssat-bioenergy-{comp_hash}"
        )
        ensure_oci_bucket(oci_bin, ns, compartment_id, lease_bucket, oci_config=oci_config, oci_profile=oci_profile)
        lease_obj = f"admission/{comp_hash}.json"

        with tempfile.TemporaryDirectory() as scratch_str:
            scratch = Path(scratch_str)
            lease_file = scratch / "lease.json"
            existing_file = scratch / "existing_lease.json"
            lease_file.write_text(json.dumps({"owner": uuid.uuid4().hex, "expires": time.time() + 180}), encoding="utf-8")
            deadline = time.monotonic() + wait
            etag = ""
            last_err = ""
            acquired_etag = ""
            while True:
                created = oci_object_put(
                    oci_bin, ns, lease_bucket, lease_obj, lease_file,
                    no_overwrite=True, oci_config=oci_config, oci_profile=oci_profile, check=False,
                )
                acquired_etag = _extract_put_etag(created)
                if not acquired_etag:
                    last_err = (created.stderr or created.stdout or last_err).strip()
                    head_info = oci_object_head(
                        oci_bin, ns, lease_bucket, lease_obj,
                        oci_config=oci_config, oci_profile=oci_profile, check=False,
                    )
                    if head_info and head_info.get("etag"):
                        old_etag = str(head_info["etag"])
                        got = oci_object_get(
                            oci_bin, ns, lease_bucket, lease_obj, existing_file,
                            oci_config=oci_config, oci_profile=oci_profile, check=False,
                        )
                        if got.returncode == 0 and existing_file.is_file():
                            try:
                                doc = json.loads(existing_file.read_text(encoding="utf-8"))
                                if float(doc.get("expires", 0)) < time.time():
                                    replaced = oci_object_put(
                                        oci_bin, ns, lease_bucket, lease_obj, lease_file,
                                        if_match=old_etag, oci_config=oci_config, oci_profile=oci_profile, check=False,
                                    )
                                    acquired_etag = _extract_put_etag(replaced)
                                    if not acquired_etag:
                                        last_err = (replaced.stderr or replaced.stdout or last_err).strip()
                            except (ValueError, TypeError, KeyError):
                                pass
                if acquired_etag:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"OCI admission lease busy; retry later ({last_err})" if last_err else "OCI admission lease busy; retry later")
                time.sleep(2)

            confirmed: dict[str, Any] | None = None
            for attempt in range(3):
                confirmed = oci_object_head(
                    oci_bin, ns, lease_bucket, lease_obj,
                    oci_config=oci_config, oci_profile=oci_profile, check=False,
                )
                if confirmed and str(confirmed.get("etag") or "") == acquired_etag:
                    break
                if attempt < 2:
                    time.sleep(2)
            else:
                oci_object_delete(
                    oci_bin, ns, lease_bucket, lease_obj,
                    if_match=acquired_etag, oci_config=oci_config, oci_profile=oci_profile, check=False,
                )
                raise RuntimeError("Cannot confirm OCI admission lease ETag")
            etag = acquired_etag

            try:
                list_res = None
                for attempt in range(3):
                    list_res = run_oci(
                        oci_bin,
                        ["compute", "instance", "list", "--compartment-id", compartment_id, "--all"],
                        oci_config=oci_config,
                        oci_profile=oci_profile,
                        check=False,
                    )
                    if list_res.returncode == 0:
                        break
                    if attempt < 2:
                        time.sleep(2)
                else:
                    raise RuntimeError("Cannot inspect OCI compartment capacity")
                raw_data = json.loads(list_res.stdout or "{}")
                instances = raw_data.get("data", raw_data) if isinstance(raw_data, dict) else raw_data
                active = [
                    inst for inst in (instances or [])
                    if str(inst.get("lifecycle-state") or inst.get("lifecycleState") or "").upper()
                    not in ("TERMINATED", "TERMINATING")
                ]
                used = sum(_oci_instance_vcpus(inst) for inst in active)
                workers = sum(
                    not str(inst.get("display-name") or inst.get("displayName") or "").startswith("cropmodel-orch-")
                    for inst in active
                )
                if used + cpus > max_cpus or workers + 1 > max_workers:
                    raise RuntimeError(f"OCI compartment admission denied: {used}+{cpus} vCPUs, {workers}+1 workers")
                yield
            finally:
                if etag:
                    oci_object_delete(
                        oci_bin, ns, lease_bucket, lease_obj,
                        if_match=etag, oci_config=oci_config, oci_profile=oci_profile, check=False,
                    )


def oci_preflight_vm(
    machine_type: str | None,
    payload: Path | str,
    disk_gb: int,
    *,
    weather_on_disk: bool = False,
    results_on_disk: bool = False,
    ocpus: int | None = None,
    memory_gb: int | None = None,
    is_orchestrator: bool = False,
) -> dict[str, Any]:
    """Validate payload expansion and output headroom against the OCI shape memory and disk."""
    spec = parse_oci_machine_spec(
        machine_type,
        ocpus=ocpus,
        memory_gb=memory_gb,
        enforce_budget=False,
        is_orchestrator=is_orchestrator,
    )
    memory_mb = int(spec["memory_gb"]) * 1024
    return admission.storage_preflight(payload, memory_mb, int(disk_gb), weather_on_disk, results_on_disk)


def resolve_availability_domains(
    oci_bin: str,
    compartment_id: str,
    requested_ad: str | None = None,
    *,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
) -> list[str]:
    """Return ordered OCI Availability Domains for launch and capacity failover."""
    res = run_oci(
        oci_bin,
        ["iam", "availability-domain", "list", "--compartment-id", compartment_id],
        oci_config=oci_config,
        oci_profile=oci_profile,
        check=False,
    )
    ads: list[str] = []
    if res.returncode == 0 and (res.stdout or "").strip():
        payload = json.loads(res.stdout)
        rows = payload.get("data", payload) if isinstance(payload, dict) else payload
        ads = [str(r["name"]) for r in (rows or []) if isinstance(r, dict) and r.get("name")]

    if requested_ad:
        if ads:
            exact = [a for a in ads if a == requested_ad or a.endswith(requested_ad)]
            rest = [a for a in ads if a not in exact]
            if exact:
                return [*exact, *rest]
        return [requested_ad, *[a for a in ads if a != requested_ad]]

    if not ads:
        raise RuntimeError(f"No OCI Availability Domains returned for compartment {compartment_id}: {res.stderr}")
    return ads


def resolve_subnet_id(
    oci_bin: str,
    compartment_id: str,
    subnet_id: str | None = None,
    *,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
) -> str:
    """Resolve an OCI VCN subnet OCID from explicit configuration or compartment lookup."""
    explicit = subnet_id or os.environ.get("OCI_SUBNET_ID")
    if explicit:
        return explicit
    res = run_oci(
        oci_bin,
        ["network", "subnet", "list", "--compartment-id", compartment_id],
        oci_config=oci_config,
        oci_profile=oci_profile,
        check=False,
    )
    if res.returncode == 0 and (res.stdout or "").strip():
        payload = json.loads(res.stdout)
        rows = payload.get("data", payload) if isinstance(payload, dict) else payload
        available = [r for r in (rows or []) if str(r.get("lifecycle-state", "")).upper() in ("", "AVAILABLE")]
        public = [r for r in available if not r.get("prohibit-public-ip-on-vnic", False)]
        if len(public) == 1:
            return str(public[0]["id"])
        if len(public) > 1:
            names = ", ".join(f"{r.get('display-name')}={r.get('id')}" for r in public[:4])
            raise ValueError(
                f"Multiple public subnets exist in compartment {compartment_id} ({names}). "
                "Specify --subnet-id or set OCI_SUBNET_ID."
            )
    raise ValueError(
        f"No usable OCI public subnet found in compartment {compartment_id}.\n"
        "Create a VCN with an Internet Gateway and public subnet, then pass --subnet-id or set OCI_SUBNET_ID."
    )


def resolve_ubuntu_image_id(
    oci_bin: str,
    compartment_id: str,
    shape: str,
    image_id: str | None = None,
    *,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
) -> str:
    """Resolve the newest Canonical Ubuntu 24.04 (or 22.04) platform image OCID for the shape."""
    explicit = image_id or os.environ.get("OCI_IMAGE_ID")
    if explicit:
        return explicit
    for version in ("24.04", "22.04"):
        res = run_oci(
            oci_bin,
            [
                "compute", "image", "list",
                "--compartment-id", compartment_id,
                "--operating-system", "Canonical Ubuntu",
                "--operating-system-version", version,
                "--shape", shape,
                "--sort-by", "TIMECREATED",
                "--sort-order", "DESC",
                "--limit", "1",
            ],
            oci_config=oci_config,
            oci_profile=oci_profile,
            check=False,
        )
        if res.returncode == 0 and (res.stdout or "").strip():
            payload = json.loads(res.stdout)
            rows = payload.get("data", payload) if isinstance(payload, dict) else payload
            if rows and isinstance(rows[0], dict) and rows[0].get("id"):
                return str(rows[0]["id"])
    raise ValueError(
        f"Could not find Canonical Ubuntu 24.04/22.04 image for OCI shape '{shape}' in {compartment_id}. "
        "Pass --image-id or set OCI_IMAGE_ID explicitly."
    )


def _openssh_binaries() -> tuple[str, str]:
    if os.name == "nt":
        win_base = Path(os.environ.get("WINDIR", "C:/Windows")) / "System32/OpenSSH"
        ssh = win_base / "ssh.exe"
        scp = win_base / "scp.exe"
        if ssh.is_file() and scp.is_file():
            return str(ssh), str(scp)
    ssh_bin = shutil.which("ssh")
    scp_bin = shutil.which("scp")
    if not ssh_bin or not scp_bin:
        raise RuntimeError("OpenSSH ssh and scp binaries are required for OCI worker communication")
    return ssh_bin, scp_bin


class OciRemoteJob:
    """SSH/SCP and lifecycle wrapper for an ephemeral OCI compute instance."""

    def __init__(
        self,
        oci_bin: str,
        compartment_id: str,
        instance_id: str | None,
        name: str,
        *,
        zone: str | None = None,
        ssh_key_file: Path | str | None = None,
        ssh_user: str | None = None,
        oci_config: Path | str | None = None,
        oci_profile: str | None = None,
    ):
        self.oci = oci_bin
        self.compartment_id = compartment_id
        self.instance_id = instance_id
        self.name = name
        self.zone = zone
        self.ssh_key_file = Path(ssh_key_file) if ssh_key_file else None
        self.ssh_user = ssh_user or os.environ.get("CROPMODEL_SSH_USER", "ubuntu")
        self.oci_config = oci_config
        self.oci_profile = oci_profile
        self._endpoint_lock = threading.Lock()
        self._endpoint: tuple[str, str] | None = None
        self.command_timeout = int(os.environ.get("CROPMODEL_COMMAND_TIMEOUT_SECONDS", "300"))
        self.transfer_timeout = int(os.environ.get("CROPMODEL_TRANSFER_TIMEOUT_SECONDS", "1800"))

    def _resolve_endpoint(self) -> tuple[str, list[str]]:
        if not self.instance_id:
            raise RuntimeError(f"OCI instance '{self.name}' has no OCID assigned")
        key_path = self.ssh_key_file
        if key_path is None:
            key_path, _ = resolve_oci_ssh_keys()
        hosts = Path.home() / ".ssh" / "cropmodel_compute_known_hosts"
        hosts.parent.mkdir(parents=True, exist_ok=True)

        with self._endpoint_lock:
            endpoint = self._endpoint
        if endpoint is None:
            res = run_oci(
                self.oci,
                ["compute", "instance", "list-vnics", "--instance-id", self.instance_id],
                oci_config=self.oci_config,
                oci_profile=self.oci_profile,
            )
            payload = json.loads(res.stdout or "{}")
            vnics = payload.get("data", payload) if isinstance(payload, dict) else payload
            if not vnics:
                raise RuntimeError(f"No VNIC IP information returned for OCI instance {self.instance_id}")
            vnic = vnics[0]
            use_internal = os.environ.get("CROPMODEL_INTERNAL_IP") == "1"
            ip_raw = vnic.get("private-ip") if use_internal and vnic.get("private-ip") else vnic.get("public-ip") or vnic.get("private-ip")
            if not ip_raw:
                raise RuntimeError(f"No public or private IP assigned to OCI instance {self.instance_id}")
            ip = str(ipaddress.ip_address(ip_raw))
            endpoint = (f"{self.ssh_user}@{ip}", f"oci.{self.instance_id}")
            with self._endpoint_lock:
                self._endpoint = endpoint

        remote, alias = endpoint
        flags = [
            "-i", str(key_path),
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=20",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"HostKeyAlias={alias}",
            "-o", f"UserKnownHostsFile={hosts}",
        ]
        return remote, flags

    def command(self, command: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        ssh_bin, _ = _openssh_binaries()
        remote, flags = self._resolve_endpoint()
        return subprocess.run(
            [ssh_bin, "-n", "-T", *flags, remote, command],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            check=check,
            timeout=self.command_timeout,
        )

    def scp(self, source: Path | str, destination: Path | str, upload: bool = False) -> subprocess.CompletedProcess[str]:
        _, scp_bin = _openssh_binaries()
        remote, flags = self._resolve_endpoint()
        args = [scp_bin, "-O", *flags]
        args += [str(source), f"{remote}:{destination}"] if upload else [f"{remote}:{source}", str(destination)]
        return subprocess.run(
            args,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            check=True,
            timeout=self.transfer_timeout,
        )

    def status(self) -> dict[str, Any] | None:
        try:
            result = self.command(f"sudo cat {REMOTE}/status.json", check=False)
        except (subprocess.TimeoutExpired, OSError, RuntimeError):
            return None
        if result.returncode:
            return None
        try:
            return json.loads(result.stdout)
        except ValueError:
            return None

    def snapshot(self, destination: Path | str):
        self.command(
            "sudo /usr/bin/python3 $([ -f /dev/shm/dssat_work/cloud_io.py ] && echo /dev/shm/dssat_work/cloud_io.py || echo /var/lib/cropmodel/cloud_io.py) export "
            "/dev/shm/dssat_work/results /tmp/cropmodel-results.tar.gz && "
            "sudo chmod 644 /tmp/cropmodel-results.tar.gz"
        )
        with tempfile.TemporaryDirectory() as scratch:
            archive = Path(scratch) / "results.tar.gz"
            self.scp("/tmp/cropmodel-results.tar.gz", archive)
            return import_results(archive, destination)

    def restore(self, source: Path | str) -> None:
        source_path = Path(source)
        if source_path.exists() and any(source_path.iterdir()):
            with tempfile.TemporaryDirectory() as scratch:
                archive = Path(scratch) / "resume.tar.gz"
                count = export_results(source_path, archive, prefixes=("checkpoints/", "raw_summaries/"))
                if count:
                    self.scp(archive, "/tmp/cropmodel-resume.tar.gz", upload=True)
                    self.command(
                        "sudo /usr/bin/python3 $([ -f /dev/shm/dssat_work/cloud_io.py ] && echo /dev/shm/dssat_work/cloud_io.py || echo /var/lib/cropmodel/cloud_io.py) import "
                        "/tmp/cropmodel-resume.tar.gz /dev/shm/dssat_work/results && "
                        "rm /tmp/cropmodel-resume.tar.gz"
                    )
        self.command(f"sudo touch {REMOTE}/START")

    def lifecycle_state(self) -> str:
        """Query the OCI instance lifecycle-state by OCID or display name fallback."""
        if self.instance_id:
            res = run_oci(
                self.oci,
                ["compute", "instance", "get", "--instance-id", self.instance_id],
                oci_config=self.oci_config,
                oci_profile=self.oci_profile,
                check=False,
            )
            if res.returncode == 0 and (res.stdout or "").strip():
                doc = json.loads(res.stdout)
                data = doc.get("data", doc) if isinstance(doc, dict) else {}
                return str(data.get("lifecycle-state") or data.get("lifecycleState") or "").upper()
        instances = list_oci_instances(
            self.oci,
            self.compartment_id,
            display_name=self.name,
            oci_config=self.oci_config,
            oci_profile=self.oci_profile,
        )
        for inst in instances:
            state = str(inst.get("lifecycle-state") or "").upper()
            if state not in ("TERMINATED", "TERMINATING"):
                self.instance_id = str(inst["id"])
                return state
        return "TERMINATED" if instances else ""

    def delete(self) -> None:
        """Terminate the OCI instance and its boot volume, verifying TERMINATED/TERMINATING absence."""
        target_ids: list[str] = [self.instance_id] if self.instance_id else []
        if not target_ids:
            for inst in list_oci_instances(
                self.oci,
                self.compartment_id,
                display_name=self.name,
                oci_config=self.oci_config,
                oci_profile=self.oci_profile,
            ):
                state = str(inst.get("lifecycle-state") or "").upper()
                if state not in ("TERMINATED", "TERMINATING") and inst.get("id"):
                    target_ids.append(str(inst["id"]))
        if not target_ids:
            return

        last_err = ""
        for _ in range(3):
            remaining: list[str] = []
            for ocid in target_ids:
                res = run_oci(
                    self.oci,
                    [
                        "compute", "instance", "terminate",
                        "--instance-id", ocid,
                        "--preserve-boot-volume", "false",
                        "--force",
                    ],
                    oci_config=self.oci_config,
                    oci_profile=self.oci_profile,
                    check=False,
                )
                last_err = res.stderr or last_err
                state_res = run_oci(
                    self.oci,
                    ["compute", "instance", "get", "--instance-id", ocid],
                    oci_config=self.oci_config,
                    oci_profile=self.oci_profile,
                    check=False,
                )
                if state_res.returncode == 0 and (state_res.stdout or "").strip():
                    data = json.loads(state_res.stdout).get("data", {})
                    if str(data.get("lifecycle-state", "")).upper() not in ("TERMINATED", "TERMINATING"):
                        remaining.append(ocid)
            if not remaining:
                return
            target_ids = remaining
            time.sleep(2)
        raise RuntimeError(f"Could not verify OCI termination of {self.name} ({target_ids}): {last_err}")


def list_oci_instances(
    oci_bin: str,
    compartment_id: str,
    *,
    display_name: str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
) -> list[dict[str, Any]]:
    """List OCI compute instances in a compartment."""
    args = ["compute", "instance", "list", "--compartment-id", compartment_id, "--all"]
    if display_name:
        args += ["--display-name", display_name]
    res = run_oci(oci_bin, args, oci_config=oci_config, oci_profile=oci_profile, check=False)
    if res.returncode != 0 or not (res.stdout or "").strip():
        return []
    payload = json.loads(res.stdout)
    rows = payload.get("data", payload) if isinstance(payload, dict) else payload
    return list(rows or [])


def terminate_oci_target(
    oci_bin: str,
    compartment_id: str,
    target: str,
    *,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
) -> list[str]:
    """Terminate an OCI instance by OCID or display name and return terminated OCIDs."""
    terminated: list[str] = []
    if target.startswith("ocid1.instance."):
        job = OciRemoteJob(oci_bin, compartment_id, target, target, oci_config=oci_config, oci_profile=oci_profile)
        job.delete()
        terminated.append(target)
        return terminated
    matches = list_oci_instances(
        oci_bin, compartment_id, display_name=target, oci_config=oci_config, oci_profile=oci_profile
    )
    active = [
        inst for inst in matches
        if str(inst.get("lifecycle-state") or "").upper() not in ("TERMINATED", "TERMINATING") and inst.get("id")
    ]
    for inst in active:
        ocid = str(inst["id"])
        job = OciRemoteJob(oci_bin, compartment_id, ocid, target, oci_config=oci_config, oci_profile=oci_profile)
        job.delete()
        terminated.append(ocid)
    return terminated


def submit_oci_job(
    payload_path: Path | str,
    run_cmd: str,
    *,
    run_id: str | None = None,
    instance_name: str | None = None,
    project_id: str | None = None,
    compartment_id: str | None = None,
    tenancy_id: str | None = None,
    region: str | None = None,
    zone: str | None = None,
    machine_type: str | None = None,
    ocpus: int | None = None,
    memory_gb: int | None = None,
    subnet_id: str | None = None,
    image_id: str | None = None,
    ssh_key_file: Path | str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    output_dir: Path | str | None = None,
    resume_dir: Path | str | None = None,
    poll: bool = True,
    timeout_seconds: int = 7200,
    store_results_in_cloud: bool = False,
    spot_retries: int = 2,
    checkpoint_interval: int = 120,
    collection_timeout_seconds: int = 600,
    weather_on_disk: bool = False,
    results_on_disk: bool = False,
    boot_disk_gb: int | None = None,
    bucket_name: str | None = None,
    preemptible: bool = True,
    max_cpus: int | None = None,
    max_workers: int | None = None,
) -> int:
    """Stage a simulation/analysis payload to OCI Object Storage and execute on an ephemeral VM."""
    try:
        from .job_controller import completion_ok, new_ids
    except ImportError:
        from job_controller import completion_ok, new_ids

    if os.environ.get("CROPMODEL_NATIVE_SSH") == "1":
        # OCI transport already uses OpenSSH; clear or ignore GCE monkey-patching assumptions.
        pass

    resolved_boot_disk = OCI_MIN_BOOT_DISK_GB if boot_disk_gb is None else int(boot_disk_gb)
    if not OCI_MIN_BOOT_DISK_GB <= resolved_boot_disk <= OCI_MAX_BOOT_DISK_GB:
        raise ValueError(f"OCI boot volume size must be between {OCI_MIN_BOOT_DISK_GB} and {OCI_MAX_BOOT_DISK_GB} GB")
    if timeout_seconds < 60 or timeout_seconds > 86400:
        raise ValueError("Timeout must be between 60 seconds and 24 hours")
    if not 60 <= collection_timeout_seconds <= 7200:
        raise ValueError("Collection timeout must be between 60 seconds and 2 hours")
    if not poll and not store_results_in_cloud:
        raise ValueError("--no-wait requires --store-results-in-cloud to preserve results")
    if not 0 <= spot_retries <= 5:
        raise ValueError("Spot retries must be between 0 and 5")

    cpus_limit, workers_limit = admission.resolve_quota(max_cpus=max_cpus, max_workers=max_workers)
    shape_spec = parse_oci_machine_spec(
        machine_type,
        ocpus=ocpus,
        memory_gb=memory_gb,
        max_cpus=cpus_limit,
        enforce_budget=True,
    )

    oci_bin = find_oci_binary()
    ctx = resolve_oci_context(
        project_id=project_id,
        region=region,
        zone=zone,
        compartment_id=compartment_id,
        tenancy_id=tenancy_id,
        subnet_id=subnet_id,
        image_id=image_id,
        bucket_name=bucket_name,
        oci_config=oci_config,
        oci_profile=oci_profile,
    )
    comp_id = ctx["compartment_id"]
    resolved_bucket = ctx["bucket_name"]
    priv_key, pub_key = resolve_oci_ssh_keys(ssh_key_file)
    ns = get_oci_namespace(oci_bin, oci_config=oci_config, oci_profile=oci_profile)
    ensure_oci_bucket(oci_bin, ns, comp_id, resolved_bucket, oci_config=oci_config, oci_profile=oci_profile)
    resolved_subnet = resolve_subnet_id(oci_bin, comp_id, ctx["subnet_id"], oci_config=oci_config, oci_profile=oci_profile)
    resolved_image = resolve_ubuntu_image_id(
        oci_bin, comp_id, shape_spec["shape"], ctx["image_id"], oci_config=oci_config, oci_profile=oci_profile
    )
    ad_candidates = resolve_availability_domains(
        oci_bin, comp_id, requested_ad=zone, oci_config=oci_config, oci_profile=oci_profile
    )

    job_id, _ = new_ids()
    if run_id:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", run_id):
            raise ValueError("Invalid run ID")
        job_id = run_id + "_" + uuid.uuid4().hex[:12]

    root = Path(output_dir or Path.home() / "Downloads" / "cropmodel_cloud_results")
    root.mkdir(parents=True, exist_ok=True)
    downloads = Path(resume_dir) if resume_dir else root / (job_id + "_artifacts")
    downloads.mkdir(parents=True, exist_ok=True)

    scripts = Path(__file__).parent
    last_error = "OCI cloud job did not complete"
    use_public_ip = os.environ.get("CROPMODEL_INTERNAL_IP") != "1"

    with tempfile.TemporaryDirectory() as scratch_str:
        scratch = Path(scratch_str)
        payload = Path(payload_path)
        if payload.is_dir():
            archive = scratch / "payload.tar.gz"
            cli.create_posix_tarball(archive, payload)
            payload = archive
        if not payload.is_file():
            raise FileNotFoundError(payload)

        staging_prefix = f"jobs/{job_id}/staging"
        staged_tarball = f"{staging_prefix}/payload.tar.gz"
        staged_cloud_io = f"{staging_prefix}/cloud_io.py"
        detached = False
        try:
            for _attempt in range(spot_retries + 1):
                with _STAGING_LOCK:
                    upload_timeout = min(10800, max(900, int(payload.stat().st_size / (1024 * 1024)) + 900))
                    oci_object_put(
                        oci_bin, ns, resolved_bucket, staged_tarball, payload,
                        oci_config=oci_config, oci_profile=oci_profile, timeout=upload_timeout,
                    )
                    oci_object_put(
                        oci_bin, ns, resolved_bucket, staged_cloud_io, scripts / "cloud_io.py",
                        oci_config=oci_config, oci_profile=oci_profile,
                    )

                _, name = new_ids()
                if instance_name:
                    if not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", instance_name):
                        raise ValueError("Instance prefix must be a lowercase name, <=41 characters")
                    name = instance_name + "-" + uuid.uuid4().hex[:16]

                admission.preflight_vm(
                    oci_bin,
                    zone or ad_candidates[0],
                    machine_type,
                    payload,
                    resolved_boot_disk,
                    weather_on_disk=weather_on_disk,
                    results_on_disk=results_on_disk,
                    provider="oci",
                    ocpus=shape_spec["ocpus"],
                    memory_gb=shape_spec["memory_gb"],
                )

                job: OciRemoteJob | None = None
                metadata = {
                    "oci-namespace": ns,
                    "oci-bucket": resolved_bucket,
                    "input-object": staged_tarball,
                    "cloud-io-object": staged_cloud_io,
                    "run-id": job_id,
                    "run-cmd": run_cmd,
                    "payload-sha256": sha256_file(payload),
                    "store-results-in-cloud": "true" if store_results_in_cloud else "false",
                    "wait-for-controller": "true" if poll else "false",
                    "timeout-seconds": str(timeout_seconds),
                    "collection-timeout-seconds": str(collection_timeout_seconds),
                    "weather-on-disk": "true" if weather_on_disk else "false",
                    "results-on-disk": "true" if results_on_disk else "false",
                }
                startup_path = scripts / "oci_worker_startup.sh"
                for candidate_ad in ad_candidates:
                    launch_args = [
                        "compute", "instance", "launch",
                        "--availability-domain", candidate_ad,
                        "--compartment-id", comp_id,
                        "--display-name", name,
                        "--shape", shape_spec["shape"],
                        "--subnet-id", resolved_subnet,
                        "--assign-public-ip", "true" if use_public_ip else "false",
                        "--image-id", resolved_image,
                        "--boot-volume-size-in-gbs", str(resolved_boot_disk),
                        "--ssh-authorized-keys-file", str(pub_key),
                        "--user-data-file", str(startup_path),
                        "--metadata", json.dumps(metadata, separators=(",", ":")),
                        "--wait-for-state", "RUNNING",
                    ]
                    if shape_spec["flex"]:
                        launch_args += [
                            "--shape-config",
                            json.dumps({"ocpus": shape_spec["ocpus"], "memoryInGBs": shape_spec["memory_gb"]}),
                        ]
                    if preemptible:
                        launch_args += [
                            "--preemptible-instance-config",
                            json.dumps({"preemptionAction": {"type": "TERMINATE"}}),
                        ]

                    candidate_job = OciRemoteJob(
                        oci_bin, comp_id, None, name,
                        zone=candidate_ad,
                        ssh_key_file=priv_key,
                        oci_config=oci_config,
                        oci_profile=oci_profile,
                    )
                    try:
                        with admission.admit(
                            oci_bin, comp_id, ctx["region"], shape_spec["vcpus"],
                            max_cpus=cpus_limit, max_workers=workers_limit,
                            provider="oci", bucket_name=resolved_bucket, namespace=ns,
                            oci_config=oci_config, oci_profile=oci_profile,
                        ):
                            create = run_oci(oci_bin, launch_args, oci_config=oci_config, oci_profile=oci_profile, check=False)
                    except BaseException:
                        candidate_job.delete()
                        raise

                    if create.returncode == 0:
                        created_doc = json.loads(create.stdout or "{}")
                        created_data = created_doc.get("data", created_doc) if isinstance(created_doc, dict) else {}
                        candidate_job.instance_id = str(created_data.get("id") or "")
                        job = candidate_job
                        break

                    candidate_job.delete()
                    last_error = create.stderr or create.stdout or "OCI VM creation failed"
                    if any(tok in last_error for tok in _CAPACITY_ERROR_TOKENS):
                        continue
                    raise RuntimeError(last_error)

                if job is None:
                    raise RuntimeError(last_error)

                if not poll:
                    detached = True
                    print(
                        f"Submitted OCI instance {name} ({job.instance_id}) in {comp_id}/{job.zone}; "
                        f"cloud outputs: oci://{ns}/{resolved_bucket}/runs/{job_id}"
                    )
                    return 0

                deadline = time.monotonic() + timeout_seconds
                next_snapshot = time.monotonic() + checkpoint_interval
                started = False
                preserve_for_collection = False
                try:
                    while time.monotonic() < deadline:
                        marker = job.status()
                        if marker and marker.get("status") == "READY" and not started:
                            job.restore(downloads)
                            started = True
                        elif marker and marker.get("status") == "DONE":
                            preserve_for_collection = True
                            try:
                                job.snapshot(downloads)
                            except (subprocess.SubprocessError, OSError, ValueError) as exc:
                                if store_results_in_cloud:
                                    print(
                                        f"SSH snapshot failed ({exc}); falling back to OCI Object Storage "
                                        f"runs/{job_id}/results/"
                                    )
                                    _download_oci_run_results(
                                        oci_bin, ns, resolved_bucket, job_id, downloads,
                                        oci_config=oci_config, oci_profile=oci_profile,
                                        timeout=job.transfer_timeout,
                                    )
                                else:
                                    job.snapshot(downloads)
                            preserve_for_collection = False
                            job.command(f"sudo touch {REMOTE}/COLLECTED", check=False)
                            if not completion_ok(marker):
                                raise RuntimeError(f"OCI worker failed: {marker}")
                            for source in ([] if root.resolve() == downloads.resolve() else downloads.iterdir()):
                                if source.is_file():
                                    temp = root / (source.name + ".tmp")
                                    shutil.copy2(source, temp)
                                    temp.replace(root / source.name)
                            print(f"Verified local results: {downloads}")
                            return 0
                        elif marker and marker.get("status") == "ERROR":
                            try:
                                job.snapshot(downloads)
                            except (subprocess.SubprocessError, OSError, ValueError):
                                log_res = job.command("sudo tail -n 80 /var/log/cropmodel_worker.log", check=False)
                                if (log_res.stdout or log_res.stderr):
                                    (downloads / "worker_error.log").write_text(
                                        (log_res.stdout or "") + (log_res.stderr or ""),
                                        encoding="utf-8",
                                    )
                            job.command(f"sudo touch {REMOTE}/COLLECTED", check=False)
                            raise RuntimeError(f"OCI worker failed: {marker}")
                        if started and time.monotonic() >= next_snapshot:
                            try:
                                job.snapshot(downloads)
                            except (subprocess.SubprocessError, OSError, ValueError) as exc:
                                print(f"Checkpoint transfer will retry: {exc}")
                            next_snapshot = time.monotonic() + checkpoint_interval
                        if job.lifecycle_state() in {"", "TERMINATED", "TERMINATING", "STOPPED"}:
                            break
                        time.sleep(15)
                    else:
                        raise TimeoutError(f"OCI cloud job exceeded {timeout_seconds}s")
                    last_error = "Preemptible OCI VM interrupted; retrying from verified local checkpoints"
                    print(last_error)
                finally:
                    if preserve_for_collection:
                        print(
                            f"Final collection failed; leaving OCI instance {job.name} ({job.instance_id}) "
                            f"available for recovery within its remaining lifetime window. "
                            f"Local destination: {downloads}"
                        )
                    else:
                        job.delete()

            raise RuntimeError(last_error)
        finally:
            if not detached:
                oci_object_delete(
                    oci_bin, ns, resolved_bucket, staged_tarball,
                    oci_config=oci_config, oci_profile=oci_profile, check=False,
                )
                oci_object_delete(
                    oci_bin, ns, resolved_bucket, staged_cloud_io,
                    oci_config=oci_config, oci_profile=oci_profile, check=False,
                )
