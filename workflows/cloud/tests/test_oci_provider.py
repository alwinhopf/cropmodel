"""Offline mocked tests for Oracle Cloud Infrastructure (OCI) cloud compute support."""
from __future__ import annotations

import json
import subprocess
import sys
import tarfile
import io
from pathlib import Path
import pytest

CLOUD = Path(__file__).resolve().parents[1]
if str(CLOUD) not in sys.path:
    sys.path.insert(0, str(CLOUD))

from cloud_io import sha256_file
import cloud_runner as cli
import job_controller as controller
import oci_provider
import orchestrator
import payload_builder as builder
import resource_admission as admission
import study_workflow as workflow
from test_reliability_fixes import result


def _ok(stdout: str = "", stderr: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, stdout, stderr)


def _write_fake_ssh_keys(tmp_path: Path) -> tuple[Path, Path]:
    priv = tmp_path / "id_ed25519"
    pub = tmp_path / "id_ed25519.pub"
    priv.write_text("PRIVATE-KEY", encoding="utf-8")
    pub.write_text("ssh-ed25519 AAAA_TEST_KEY oci-test@local\n", encoding="utf-8")
    return priv, pub


def test_oci_config_parsing_and_context_resolution(monkeypatch, tmp_path: Path):
    cfg = tmp_path / "oci_config"
    cfg.write_text(
        "[DEFAULT]\n"
        "user=ocid1.user.oc1..u1\n"
        "fingerprint=aa:bb:cc\n"
        "tenancy=ocid1.tenancy.oc1..testtenancy01\n"
        "region=eu-frankfurt-1\n"
        "key_file=/home/u/.oci/key%20.pem\n\n"
        "[ALT]\n"
        "tenancy=ocid1.tenancy.oc1..alt02\n"
        "compartment-id=ocid1.compartment.oc1..altcomp02\n"
        "region=us-ashburn-1\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("OCI_TENANCY_OCID", raising=False)
    monkeypatch.delenv("OCI_COMPARTMENT_ID", raising=False)
    monkeypatch.delenv("OCI_REGION", raising=False)
    monkeypatch.delenv("OCI_BUCKET", raising=False)

    parsed_default = oci_provider.load_oci_config(cfg)
    assert parsed_default["tenancy"] == "ocid1.tenancy.oc1..testtenancy01"
    assert "%20" in parsed_default["key_file"]

    ctx_default = oci_provider.resolve_oci_context(oci_config=cfg)
    assert ctx_default["tenancy_id"] == "ocid1.tenancy.oc1..testtenancy01"
    assert ctx_default["compartment_id"] == "ocid1.tenancy.oc1..testtenancy01"
    assert ctx_default["region"] == "eu-frankfurt-1"
    assert ctx_default["bucket_name"].startswith("dssat-bioenergy-")

    ctx_alt = oci_provider.resolve_oci_context(oci_config=cfg, oci_profile="ALT", bucket_name="my-oci-bkt")
    assert ctx_alt["compartment_id"] == "ocid1.compartment.oc1..altcomp02"
    assert ctx_alt["region"] == "us-ashburn-1"
    assert ctx_alt["bucket_name"] == "my-oci-bkt"

    missing_cfg = tmp_path / "missing_config"
    with pytest.raises(ValueError, match="compartment or tenancy"):
        oci_provider.resolve_oci_context(oci_config=missing_cfg)


def test_oci_shape_vcpu_and_quota_validation():
    assert oci_provider.OCI_DEFAULT_WORKER_MACHINE == "VM.Standard.E5.Flex:8ocpu-32gb"
    assert oci_provider.OCI_DEFAULT_SHARDED_MACHINE == "VM.Standard.E5.Flex:2ocpu-16gb"
    assert oci_provider.OCI_DEFAULT_ORCHESTRATOR_MACHINE == "VM.Standard.E5.Flex:1ocpu-8gb"

    spec = oci_provider.parse_oci_machine_spec("VM.Standard.E5.Flex:8ocpu-32gb")
    assert spec == {"shape": "VM.Standard.E5.Flex", "ocpus": 8, "memory_gb": 32, "vcpus": 16, "flex": True}
    assert oci_provider.parse_oci_machine_spec("VM.Standard.E3.Flex:4ocpu-16gb")["vcpus"] == 8
    assert oci_provider.parse_oci_machine_spec("VM.Standard.A2.Flex:2ocpu-16gb")["vcpus"] == 4
    assert controller.validate_resources("VM.Standard.E4.Flex", concurrent=2, provider="oci", ocpus=4, memory_gb=16) == 8
    assert controller.validate_resources("VM.Standard.E5.Flex", concurrent=2, provider="oci", ocpus=4, memory_gb=16) == 8
    assert controller.validate_resources("VM.Standard.A1.Flex", concurrent=1, provider="oci", ocpus=28, memory_gb=32) == 28
    with pytest.raises(ValueError, match="budget"):
        controller.validate_resources("VM.Standard.E5.Flex", concurrent=1, provider="oci", ocpus=16, memory_gb=64)
    with pytest.raises(ValueError, match="concurrently"):
        controller.validate_resources("VM.Standard.E5.Flex:4ocpu-16gb", concurrent=4, provider="oci")
    with pytest.raises(ValueError, match="Unsupported OCI shape"):
        controller.validate_resources("BM.Unknown.99", provider="oci")

    assert orchestrator.validate_orchestrator_machine("VM.Standard.E5.Flex:1ocpu-8gb", provider="oci") == 2
    assert orchestrator.validate_orchestrator_machine("VM.Standard.E2.1.Micro", provider="oci") == 2
    with pytest.raises(ValueError, match="Unsupported OCI orchestrator shape"):
        orchestrator.validate_orchestrator_machine("VM.Standard.E5.Flex:8ocpu-32gb", provider="oci")


def test_resolve_subnet_id_uses_network_subnet_list(monkeypatch):
    seen: list[list[str]] = []

    def fake_run_oci(oci_bin, subcmd, **kwargs):
        seen.append(subcmd)
        return _ok(
            stdout=json.dumps({
                "data": [
                    {"id": "ocid1.subnet.oc1..priv", "prohibit-public-ip-on-vnic": True},
                    {"id": "ocid1.subnet.oc1..pub", "prohibit-public-ip-on-vnic": False},
                ]
            })
        )

    monkeypatch.setattr(oci_provider, "run_oci", fake_run_oci)
    monkeypatch.delenv("OCI_SUBNET_ID", raising=False)
    resolved = oci_provider.resolve_subnet_id("oci", "ocid1.compartment.oc1..c1")
    assert resolved == "ocid1.subnet.oc1..pub"
    assert seen == [["network", "subnet", "list", "--compartment-id", "ocid1.compartment.oc1..c1"]]


@pytest.mark.parametrize("failure", ["healthy", "capacity", "inspection", "exception", "expired_replace"])
def test_oci_admission_etag_lease_lifecycle(monkeypatch, failure):
    calls: list[list[str]] = []
    put_count = 0

    def fake_run(cmd, **kwargs):
        nonlocal put_count
        calls.append(cmd)
        sub = cmd[1:4]
        if sub[:2] == ["os", "ns"]:
            return _ok(stdout=json.dumps({"data": "myns"}))
        if cmd[1:4] == ["os", "bucket", "get"]:
            return _ok(stdout=json.dumps({"data": {"name": "bkt"}}))
        if cmd[1:4] == ["os", "object", "put"]:
            put_count += 1
            if failure == "expired_replace" and put_count == 1 and "--no-overwrite" in cmd:
                assert "--force" not in cmd
                return _ok(code=0, stdout="", stderr="The object already exists and was not overwritten")
            if failure == "expired_replace" and "--if-match" in cmd:
                assert "--force" in cmd
                assert cmd[cmd.index("--if-match") + 1] == "etag-old"
                return _ok(stdout=json.dumps({"etag": "etag-new"}))
            assert "--no-overwrite" in cmd
            assert "--force" not in cmd
            return _ok(stdout=json.dumps({"etag": "etag-new"}))
        if cmd[1:4] == ["os", "object", "head"]:
            etag = "etag-new" if (failure != "expired_replace" or put_count >= 2) else "etag-old"
            return _ok(stdout=json.dumps({"etag": etag}))
        if cmd[1:4] == ["os", "object", "get"]:
            dest = Path(cmd[cmd.index("--file") + 1])
            dest.write_text(json.dumps({"owner": "dead", "expires": 1.0}), encoding="utf-8")
            return _ok()
        if cmd[1:4] == ["compute", "instance", "list"]:
            if failure == "inspection":
                return _ok(code=1, stderr="NotAuthorizedOrNotFound")
            return _ok(
                stdout=json.dumps({
                    "data": [
                        {
                            "id": "ocid1.instance.oc1..1",
                            "display-name": "cmw-active",
                            "lifecycle-state": "RUNNING",
                            "shape": "VM.Standard.E4.Flex",
                            "shape-config": {"ocpus": 8, "memory-in-gbs": 32},
                        },
                        {
                            "id": "ocid1.instance.oc1..2",
                            "display-name": "cmw-dead",
                            "lifecycle-state": "TERMINATED",
                            "shape": "VM.Standard.E4.Flex",
                            "shape-config": {"ocpus": 8, "memory-in-gbs": 32},
                        },
                    ]
                })
            )
        return _ok()

    monkeypatch.setattr(cli, "run_command", fake_run)
    if failure in {"healthy", "expired_replace"}:
        with admission.admit("oci", "ocid1.compartment.oc1..comp", None, 4, provider="oci", bucket_name="bkt"):
            pass
    else:
        with pytest.raises(RuntimeError):
            req_cpus = 16 if failure == "capacity" else 4
            with admission.admit("oci", "ocid1.compartment.oc1..comp", None, req_cpus, provider="oci", bucket_name="bkt"):
                if failure == "exception":
                    raise RuntimeError("launch error")

    expected_etag = "etag-new"
    assert any(cmd[1:4] == ["os", "object", "delete"] and expected_etag in cmd for cmd in calls)


def test_oci_admission_retries_transient_head_and_list_failures(monkeypatch):
    head_calls = 0
    list_calls = 0
    deleted_etags: list[str] = []

    def fake_run(cmd, **kwargs):
        nonlocal head_calls, list_calls
        sub = cmd[1:4]
        if sub[:2] == ["os", "ns"]:
            return _ok(stdout=json.dumps({"data": "ns"}))
        if sub == ["os", "bucket", "get"]:
            return _ok(stdout=json.dumps({"data": {"name": "bkt"}}))
        if sub == ["os", "object", "put"]:
            return _ok(stdout=json.dumps({"etag": "etag-retry"}))
        if sub == ["os", "object", "head"]:
            head_calls += 1
            if head_calls == 1:
                return _ok(code=1, stdout="", stderr="transient head error")
            return _ok(stdout=json.dumps({"etag": "etag-retry"}))
        if sub == ["compute", "instance", "list"]:
            list_calls += 1
            if list_calls == 1:
                return _ok(code=1, stdout="", stderr="transient list error")
            return _ok(stdout=json.dumps({"data": []}))
        if sub == ["os", "object", "delete"]:
            deleted_etags.append(cmd[cmd.index("--if-match") + 1])
            return _ok()
        return _ok()

    monkeypatch.setattr(cli, "run_command", fake_run)
    monkeypatch.setattr(oci_provider.time, "sleep", lambda *_: None)
    with admission.admit("oci", "ocid1.compartment.oc1..comp", None, 4, provider="oci", bucket_name="bkt"):
        pass

    assert head_calls == 2
    assert list_calls == 2
    assert deleted_etags == ["etag-retry"]


def test_oci_admission_no_overwrite_existing_unexpired_times_out(monkeypatch):
    import time as _time

    ticks = iter([0.0, 5.0, 11.0])

    def fake_run(cmd, **kwargs):
        sub = cmd[1:4]
        if sub[:2] == ["os", "ns"]:
            return _ok(stdout=json.dumps({"data": "myns"}))
        if sub == ["os", "bucket", "get"]:
            return _ok(stdout=json.dumps({"data": {"name": "bkt"}}))
        if sub == ["os", "object", "put"]:
            assert "--no-overwrite" in cmd
            assert "--force" not in cmd
            return _ok(code=0, stdout="", stderr="The object already exists and was not overwritten")
        if sub == ["os", "object", "head"]:
            return _ok(stdout=json.dumps({"etag": "etag-active"}))
        if sub == ["os", "object", "get"]:
            dest = Path(cmd[cmd.index("--file") + 1])
            dest.write_text(json.dumps({"owner": "other", "expires": _time.time() + 600}), encoding="utf-8")
            return _ok()
        raise AssertionError(f"Unexpected command during unexpired lease wait: {cmd}")

    monkeypatch.setattr(cli, "run_command", fake_run)
    monkeypatch.setattr(oci_provider.time, "sleep", lambda *_: None)
    monkeypatch.setattr(oci_provider.time, "monotonic", lambda: next(ticks, 999.0))

    with pytest.raises(RuntimeError, match="OCI admission lease busy"):
        with admission.admit(
            "oci", "ocid1.compartment.oc1..comp", None, 4,
            provider="oci", bucket_name="bkt", lease_wait_seconds=10,
        ):
            pass


def test_oci_preflight_vm_enforces_ram_and_disk(tmp_path: Path):
    payload = tmp_path / "payload.tar.gz"
    data = json.dumps({"resources": {"memory_mb": 4096, "result_bytes": 1024}}).encode("utf-8")
    with tarfile.open(payload, "w:gz") as tar:
        info = tarfile.TarInfo("analysis.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    res = admission.preflight_vm("oci", None, "VM.Standard.E4.Flex:2ocpu-16gb", payload, 50, provider="oci")
    assert res["payload_disk_bytes"] == 0
    with pytest.raises(ValueError, match="RAM exceeds"):
        admission.preflight_vm("oci", None, "VM.Standard.E2.1.Micro", payload, 50, provider="oci")


def test_oci_remote_job_openssh_and_termination_verification(monkeypatch, tmp_path: Path):
    priv, pub = _write_fake_ssh_keys(tmp_path)
    sub_calls: list[list[str]] = []
    oci_calls: list[list[str]] = []

    def fake_oci_run(cmd, **kwargs):
        oci_calls.append(cmd)
        if cmd[1:4] == ["compute", "instance", "list-vnics"]:
            return _ok(stdout=json.dumps({"data": [{"public-ip": "129.159.1.10", "private-ip": "10.0.0.5"}]}))
        if cmd[1:4] == ["compute", "instance", "get"]:
            return _ok(stdout=json.dumps({"data": {"id": "ocid1.instance.oc1..vm1", "lifecycle-state": "TERMINATED"}}))
        return _ok()

    def fake_subprocess(cmd, **kwargs):
        sub_calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, '{"status":"DONE","exit_code":0}', "")

    monkeypatch.setattr(cli, "run_command", fake_oci_run)
    monkeypatch.setattr(oci_provider, "_openssh_binaries", lambda: ("ssh", "scp"))
    monkeypatch.setattr(oci_provider.subprocess, "run", fake_subprocess)

    job = oci_provider.OciRemoteJob(
        "oci", "ocid1.compartment.oc1..c1", "ocid1.instance.oc1..vm1", "cmw-vm1", ssh_key_file=priv
    )
    st = job.status()
    assert st == {"status": "DONE", "exit_code": 0}
    job.scp(tmp_path / "src.txt", "/tmp/dst.txt", upload=True)
    job.delete()

    ssh_cmd = sub_calls[0]
    assert "ubuntu@129.159.1.10" in ssh_cmd
    assert "HostKeyAlias=oci.ocid1.instance.oc1..vm1" in ssh_cmd
    scp_cmd = sub_calls[1]
    assert scp_cmd[1] == "-O"
    assert any(
        cmd[1:4] == ["compute", "instance", "terminate"] and "--preserve-boot-volume" in cmd and "false" in cmd
        for cmd in oci_calls
    )


def test_submit_oci_job_local_collection_and_ad_failover(monkeypatch, tmp_path: Path):
    priv, pub = _write_fake_ssh_keys(tmp_path)
    monkeypatch.setenv("OCI_SSH_KEY_FILE", str(priv))
    monkeypatch.setenv("OCI_REGION", "eu-frankfurt-1")

    launch_ads: list[str] = []
    launched_cmds: list[list[str]] = []
    snapshot_calls: list[Path] = []
    deleted_objects: list[str] = []
    terminated = False
    state_seq = ["READY", "DONE"]

    def fake_run(cmd, **kwargs):
        nonlocal terminated
        sub = cmd[1:4]
        if sub[:2] == ["os", "ns"]:
            return _ok(stdout=json.dumps({"data": "tenancyns"}))
        if sub == ["os", "bucket", "get"]:
            return _ok(stdout=json.dumps({"data": {"name": "bkt"}}))
        if sub == ["network", "subnet", "list"]:
            return _ok(stdout=json.dumps({"data": [{"id": "ocid1.subnet.oc1..pub1", "prohibit-public-ip-on-vnic": False}]}))
        if sub == ["compute", "image", "list"]:
            return _ok(stdout=json.dumps({"data": [{"id": "ocid1.image.oc1..ubu24"}]}))
        if sub == ["iam", "availability-domain", "list"]:
            return _ok(stdout=json.dumps({"data": [{"name": "AD-1"}, {"name": "AD-2"}]}))
        if sub == ["compute", "instance", "launch"]:
            launched_cmds.append(cmd)
            ad = cmd[cmd.index("--availability-domain") + 1]
            launch_ads.append(ad)
            if ad == "AD-1":
                return _ok(code=1, stderr="OutOfHostCapacity in AD-1")
            terminated = False
            return _ok(stdout=json.dumps({"data": {"id": "ocid1.instance.oc1..launched", "lifecycle-state": "RUNNING"}}))
        if sub == ["compute", "instance", "terminate"]:
            terminated = True
            return _ok()
        if sub == ["compute", "instance", "get"]:
            lstate = "TERMINATED" if terminated else "RUNNING"
            return _ok(stdout=json.dumps({"data": {"id": "ocid1.instance.oc1..launched", "lifecycle-state": lstate}}))
        if sub == ["os", "object", "delete"]:
            deleted_objects.append(cmd[cmd.index("--name") + 1])
            return _ok()
        return _ok()

    monkeypatch.setattr(oci_provider, "find_oci_binary", lambda: "oci")
    monkeypatch.setattr(cli, "run_command", fake_run)
    monkeypatch.setattr(oci_provider.time, "sleep", lambda *_: None)
    monkeypatch.setattr(admission, "admit", lambda *a, **k: __import__("contextlib").nullcontext())
    monkeypatch.setattr(admission, "preflight_vm", lambda *a, **k: {})
    monkeypatch.setattr(oci_provider.OciRemoteJob, "status", lambda self: {"status": state_seq.pop(0), "exit_code": 0} if state_seq else {"status": "DONE", "exit_code": 0})
    monkeypatch.setattr(oci_provider.OciRemoteJob, "restore", lambda self, src: None)

    def fake_snapshot(self, dest):
        dest_p = Path(dest)
        dest_p.mkdir(parents=True, exist_ok=True)
        (dest_p / "cloud_results.csv").write_text("ok,1\n", encoding="utf-8")
        snapshot_calls.append(dest_p)
        return []

    monkeypatch.setattr(oci_provider.OciRemoteJob, "snapshot", fake_snapshot)
    monkeypatch.setattr(oci_provider.OciRemoteJob, "command", lambda self, c, check=True: _ok())

    payload = tmp_path / "payload.tar.gz"
    payload.write_bytes(b"payload")
    out_dir = tmp_path / "results"

    code = controller.submit_job(
        payload_path=payload,
        run_cmd="/usr/bin/python3 dssat_worker.py",
        project_id="ocid1.compartment.oc1..comp1",
        output_dir=out_dir,
        provider="oci",
    )
    assert code == 0
    assert launch_ads == ["AD-1", "AD-2"]
    assert (out_dir / "cloud_results.csv").read_text(encoding="utf-8") == "ok,1\n"
    assert len(snapshot_calls) == 1
    assert "--shape" in launched_cmds[-1]
    assert launched_cmds[-1][launched_cmds[-1].index("--boot-volume-size-in-gbs") + 1] == "50"
    meta = json.loads(launched_cmds[-1][launched_cmds[-1].index("--metadata") + 1])
    assert meta["store-results-in-cloud"] == "false"
    assert any(obj.endswith("/payload.tar.gz") for obj in deleted_objects)

    with pytest.raises(ValueError, match="50 and 500"):
        controller.submit_job(
            payload_path=payload, run_cmd="cmd", project_id="ocid1.compartment.oc1..comp1",
            boot_disk_gb=30, provider="oci",
        )


def test_submit_oci_job_retries_after_preemption(monkeypatch, tmp_path: Path):
    priv, pub = _write_fake_ssh_keys(tmp_path)
    monkeypatch.setenv("OCI_SSH_KEY_FILE", str(priv))
    monkeypatch.setenv("OCI_REGION", "eu-frankfurt-1")

    attempt = 0
    vm_states: dict[str, str] = {}

    def fake_run(cmd, **kwargs):
        nonlocal attempt
        sub = cmd[1:4]
        if sub[:2] == ["os", "ns"]:
            return _ok(stdout=json.dumps({"data": "tenancyns"}))
        if sub == ["os", "bucket", "get"]:
            return _ok(stdout=json.dumps({"data": {"name": "bkt"}}))
        if sub == ["network", "subnet", "list"]:
            return _ok(stdout=json.dumps({"data": [{"id": "ocid1.subnet.oc1..pub1", "prohibit-public-ip-on-vnic": False}]}))
        if sub == ["compute", "image", "list"]:
            return _ok(stdout=json.dumps({"data": [{"id": "ocid1.image.oc1..ubu24"}]}))
        if sub == ["iam", "availability-domain", "list"]:
            return _ok(stdout=json.dumps({"data": [{"name": "AD-1"}]}))
        if sub == ["compute", "instance", "launch"]:
            attempt += 1
            ocid = f"ocid1.instance.oc1..vm{attempt}"
            vm_states[ocid] = "TERMINATED" if attempt == 1 else "RUNNING"
            return _ok(stdout=json.dumps({"data": {"id": ocid}}))
        if sub == ["compute", "instance", "terminate"]:
            ocid = cmd[cmd.index("--instance-id") + 1]
            vm_states[ocid] = "TERMINATED"
            return _ok()
        if sub == ["compute", "instance", "get"]:
            ocid = cmd[cmd.index("--instance-id") + 1]
            return _ok(stdout=json.dumps({"data": {"lifecycle-state": vm_states.get(ocid, "TERMINATED")}}))
        return _ok()

    statuses = [{"status": "READY", "exit_code": 0}, {"status": "READY", "exit_code": 0}, {"status": "DONE", "exit_code": 0}]
    monkeypatch.setattr(oci_provider, "find_oci_binary", lambda: "oci")
    monkeypatch.setattr(cli, "run_command", fake_run)
    monkeypatch.setattr(oci_provider.time, "sleep", lambda *_: None)
    monkeypatch.setattr(admission, "admit", lambda *a, **k: __import__("contextlib").nullcontext())
    monkeypatch.setattr(admission, "preflight_vm", lambda *a, **k: {})
    monkeypatch.setattr(oci_provider.OciRemoteJob, "status", lambda self: statuses.pop(0))
    monkeypatch.setattr(oci_provider.OciRemoteJob, "restore", lambda self, src: None)
    monkeypatch.setattr(oci_provider.OciRemoteJob, "snapshot", lambda self, dest: (Path(dest).mkdir(parents=True, exist_ok=True), (Path(dest) / "cloud_results.csv").write_text("ok\n", encoding="utf-8"))[0] or [])
    monkeypatch.setattr(oci_provider.OciRemoteJob, "command", lambda self, c, check=True: _ok())

    payload = tmp_path / "payload.tar.gz"
    payload.write_bytes(b"payload")
    out_dir = tmp_path / "results_retry"
    assert controller.submit_job(
        payload_path=payload, run_cmd="cmd", project_id="ocid1.compartment.oc1..c1",
        output_dir=out_dir, spot_retries=1, provider="oci",
    ) == 0
    assert attempt == 2
    assert (out_dir / "cloud_results.csv").is_file()


def test_submit_oci_job_tolerates_checkpoint_timeout_and_uses_bucket_fallback(monkeypatch, tmp_path: Path):
    priv, pub = _write_fake_ssh_keys(tmp_path)
    monkeypatch.setenv("OCI_SSH_KEY_FILE", str(priv))
    monkeypatch.setenv("OCI_REGION", "eu-frankfurt-1")

    commands: list[str] = []
    bulk_downloads: list[str] = []
    snapshot_attempts = 0
    terminated = False
    state_seq = ["READY", "RUNNING", "DONE"]

    def fake_run(cmd, **kwargs):
        nonlocal terminated
        sub = cmd[1:4]
        if sub[:2] == ["os", "ns"]:
            return _ok(stdout=json.dumps({"data": "tenancyns"}))
        if sub == ["os", "bucket", "get"]:
            return _ok(stdout=json.dumps({"data": {"name": "bkt"}}))
        if sub == ["network", "subnet", "list"]:
            return _ok(stdout=json.dumps({"data": [{"id": "ocid1.subnet.oc1..pub1", "prohibit-public-ip-on-vnic": False}]}))
        if sub == ["compute", "image", "list"]:
            return _ok(stdout=json.dumps({"data": [{"id": "ocid1.image.oc1..ubu24"}]}))
        if sub == ["iam", "availability-domain", "list"]:
            return _ok(stdout=json.dumps({"data": [{"name": "AD-1"}]}))
        if sub == ["compute", "instance", "launch"]:
            terminated = False
            return _ok(stdout=json.dumps({"data": {"id": "ocid1.instance.oc1..fallbackvm", "lifecycle-state": "RUNNING"}}))
        if sub == ["compute", "instance", "terminate"]:
            terminated = True
            return _ok()
        if sub == ["compute", "instance", "get"]:
            return _ok(stdout=json.dumps({"data": {"lifecycle-state": "TERMINATED" if terminated else "RUNNING"}}))
        if sub == ["os", "object", "bulk-download"]:
            prefix = cmd[cmd.index("--prefix") + 1]
            dl_dir = Path(cmd[cmd.index("--download-dir") + 1])
            bulk_downloads.append(prefix)
            res_dir = dl_dir / prefix.strip("/")
            res_dir.mkdir(parents=True, exist_ok=True)
            (res_dir / "cloud_results.csv").write_text("fallback,1\n", encoding="utf-8")
            (res_dir / "completion.json").write_text('{"status":"SUCCESS"}', encoding="utf-8")
            return _ok()
        return _ok()

    def fake_snapshot(self, dest):
        nonlocal snapshot_attempts
        snapshot_attempts += 1
        raise subprocess.TimeoutExpired(cmd="scp", timeout=600)

    def fake_command(self, cmd_str, check=True):
        commands.append(cmd_str)
        return _ok()

    tick = iter([0.0, 0.0, 0.0, 100.0, 100.0, 200.0, 200.0, 300.0, 300.0])
    monkeypatch.setattr(oci_provider, "find_oci_binary", lambda: "oci")
    monkeypatch.setattr(cli, "run_command", fake_run)
    monkeypatch.setattr(oci_provider.time, "sleep", lambda *_: None)
    monkeypatch.setattr(oci_provider.time, "monotonic", lambda: next(tick, 300.0))
    monkeypatch.setattr(admission, "admit", lambda *a, **k: __import__("contextlib").nullcontext())
    monkeypatch.setattr(admission, "preflight_vm", lambda *a, **k: {})
    monkeypatch.setattr(oci_provider.OciRemoteJob, "status", lambda self: {"status": state_seq.pop(0), "exit_code": 0} if state_seq else {"status": "DONE", "exit_code": 0})
    monkeypatch.setattr(oci_provider.OciRemoteJob, "restore", lambda self, src: None)
    monkeypatch.setattr(oci_provider.OciRemoteJob, "snapshot", fake_snapshot)
    monkeypatch.setattr(oci_provider.OciRemoteJob, "command", fake_command)

    payload = tmp_path / "payload.tar.gz"
    payload.write_bytes(b"payload")
    out_dir = tmp_path / "results_fallback"

    code = controller.submit_job(
        payload_path=payload,
        run_cmd="cmd",
        run_id="fbtest",
        project_id="ocid1.compartment.oc1..c1",
        output_dir=out_dir,
        store_results_in_cloud=True,
        checkpoint_interval=60,
        provider="oci",
    )
    assert code == 0
    assert snapshot_attempts >= 2  # periodic timeout + final DONE timeout
    assert len(bulk_downloads) == 1 and bulk_downloads[0].startswith("runs/fbtest_")
    assert any("COLLECTED" in c for c in commands)
    assert (out_dir / "cloud_results.csv").read_text(encoding="utf-8") == "fallback,1\n"
    assert terminated is True


def test_oci_orchestrator_launch_execute_collect_and_teardown(monkeypatch, tmp_path: Path):
    priv, pub = _write_fake_ssh_keys(tmp_path)
    monkeypatch.setenv("OCI_SSH_KEY_FILE", str(priv))
    monkeypatch.setenv("OCI_REGION", "eu-frankfurt-1")

    fake_bucket_dir = tmp_path / "oci_bucket_store"
    fake_bucket_dir.mkdir()
    launches: list[list[str]] = []
    terminates: list[str] = []
    live_worker_alive = True

    def fake_run(cmd, **kwargs):
        sub = cmd[1:4]
        if sub[:2] == ["os", "ns"]:
            return _ok(stdout=json.dumps({"data": "myns"}))
        if sub == ["os", "bucket", "get"]:
            return _ok(stdout=json.dumps({"data": {"name": "test-bkt"}}))
        if sub == ["network", "subnet", "list"]:
            return _ok(stdout=json.dumps({"data": [{"id": "ocid1.subnet.oc1..s1", "prohibit-public-ip-on-vnic": False}]}))
        if sub == ["compute", "image", "list"]:
            return _ok(stdout=json.dumps({"data": [{"id": "ocid1.image.oc1..ubu24"}]}))
        if sub == ["iam", "availability-domain", "list"]:
            return _ok(stdout=json.dumps({"data": [{"name": "Uocm:EU-FRANKFURT-1-AD-1"}]}))
        if sub == ["os", "object", "put"]:
            obj = cmd[cmd.index("--name") + 1]
            src = Path(cmd[cmd.index("--file") + 1])
            dest = fake_bucket_dir / obj
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.read_bytes())
            return _ok()
        if sub == ["os", "object", "get"]:
            obj = cmd[cmd.index("--name") + 1]
            dst = Path(cmd[cmd.index("--file") + 1])
            src = fake_bucket_dir / obj
            if not src.is_file():
                return _ok(code=1, stderr="NotFound")
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
            return _ok()
        if sub == ["os", "object", "sync"]:
            prefix = cmd[cmd.index("--prefix") + 1].rstrip("/")
            if "--src-dir" in cmd:
                src_dir = Path(cmd[cmd.index("--src-dir") + 1])
                for p in src_dir.rglob("*"):
                    if p.is_file() and not p.name.endswith(".tmp"):
                        rel = p.relative_to(src_dir)
                        dst = fake_bucket_dir / prefix / rel
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        dst.write_bytes(p.read_bytes())
            elif "--dest-dir" in cmd:
                dest_dir = Path(cmd[cmd.index("--dest-dir") + 1])
                src_prefix_dir = fake_bucket_dir / prefix
                if src_prefix_dir.is_dir():
                    for p in src_prefix_dir.rglob("*"):
                        if p.is_file():
                            rel = p.relative_to(src_prefix_dir)
                            dst = dest_dir / rel
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            dst.write_bytes(p.read_bytes())
            return _ok()
        if sub == ["os", "object", "bulk-delete"]:
            prefix = cmd[cmd.index("--prefix") + 1].rstrip("/")
            target = fake_bucket_dir / prefix
            if target.exists():
                import shutil
                shutil.rmtree(target)
            return _ok()
        if sub == ["compute", "instance", "launch"]:
            launches.append(cmd)
            return _ok(stdout=json.dumps({"data": {"id": "ocid1.instance.oc1..orch1"}}))
        if sub == ["compute", "instance", "list"]:
            rows = [{"id": "ocid1.instance.oc1..orch1", "display-name": "cropmodel-orch-abc", "lifecycle-state": "RUNNING", "availability-domain": "AD-1"}]
            if live_worker_alive:
                rows.append({"id": "ocid1.instance.oc1..w1", "display-name": f"cmw-{orch_short}-w1", "lifecycle-state": "RUNNING", "availability-domain": "AD-1"})
            return _ok(stdout=json.dumps({"data": rows}))
        if sub == ["compute", "instance", "terminate"]:
            terminates.append(cmd[cmd.index("--instance-id") + 1])
            return _ok()
        if sub == ["compute", "instance", "get"]:
            return _ok(stdout=json.dumps({"data": {"id": cmd[cmd.index("--instance-id") + 1], "lifecycle-state": "TERMINATED"}}))
        return _ok()

    monkeypatch.setattr(oci_provider, "find_oci_binary", lambda: "oci")
    monkeypatch.setattr(cli, "run_command", fake_run)
    monkeypatch.setattr(admission, "admit", lambda *a, **k: __import__("contextlib").nullcontext())

    payload = tmp_path / "payload.tar.gz"
    payload.write_bytes(b"staged oci payload")
    out_dir = tmp_path / "orch_out"

    orch_short = ""
    sub_res = orchestrator.submit_orchestrated_job(
        payload_path=payload,
        run_cmd="/usr/bin/python3 dssat_worker.py",
        run_id="oci_study",
        project_id="ocid1.compartment.oc1..c1",
        bucket_name="test-bkt",
        output_dir=out_dir,
        store_results_in_cloud=True,
        provider="oci",
    )
    orch_id = sub_res["orchestrator_id"]
    orch_short = sub_res["orchestrator_short_id"]
    assert sub_res["provider"] == "oci"
    assert sub_res["instance_id"] == "ocid1.instance.oc1..orch1"
    assert len(launches) == 1

    # Extract plan from staged bundle and execute inside mocked OCI orchestrator
    bundle = fake_bucket_dir / f"orchestrator/{orch_id}/staging/orchestrator_bundle.tar.gz"
    assert bundle.is_file()
    exec_dir = tmp_path / "orch_vm_exec"
    exec_dir.mkdir()
    with tarfile.open(bundle, "r:gz") as tar:
        tar.extractall(exec_dir, filter="data")

    monkeypatch.setattr(
        controller,
        "submit_job",
        lambda **kw: (result(Path(kw["output_dir"])), 0)[1],
    )
    assert orchestrator.execute_orchestrator_plan(exec_dir / "orchestrator_plan.json") == 0

    collect_dir = tmp_path / "collected"
    collected = orchestrator.collect_orchestrator_results(
        orch_id,
        collect_dir,
        project_id="ocid1.compartment.oc1..c1",
        bucket_name="test-bkt",
        cleanup_cloud=True,
        provider="oci",
    )
    assert collected["status"] == "DONE"
    assert (collect_dir / "rows.csv").is_file()
    assert not (fake_bucket_dir / f"orchestrator/{orch_id}").exists()

    td = orchestrator.teardown_orchestrator(
        orch_id,
        project_id="ocid1.compartment.oc1..c1",
        provider="oci",
    )
    assert terminates[0] == f"cropmodel-orch-{orch_short}" or terminates[0] == "ocid1.instance.oc1..orch1"
    assert f"cmw-{orch_short}-w1" in td["deleted_workers"]


def test_study_workflow_accepts_oci_cloud_config(tmp_path: Path):
    src = tmp_path / "input.txt"
    src.write_text("alpha", encoding="utf-8")
    spec = {
        "schema": 1,
        "study": "bioenergy",
        "stages": [
            {
                "id": "validate",
                "kind": "validation",
                "image": "example/img@sha256:" + "a" * 64,
                "command": ["/usr/bin/python3", "run.py"],
                "files": {"input.txt": str(src)},
                "outputs": ["validated.csv"],
                "resources": {
                    "machine_type": "VM.Standard.E4.Flex:2ocpu-16gb",
                    "memory_mb": 1024,
                    "result_bytes": 1024,
                    "boot_disk_gb": 50,
                    "max_concurrent_vms": 1,
                },
                "cloud": {"provider": "oci", "compartment_id": "ocid1.compartment.oc1..c1"},
            }
        ],
    }
    validated = workflow.validate_workflow(spec)
    assert validated["stages"][0]["cloud"]["provider"] == "oci"


def test_cli_status_teardown_and_help_for_oci(monkeypatch, capsys):
    for sub in ("smoke-test", "submit-job", "submit-sharded", "submit-orchestrator", "status", "teardown"):
        res = subprocess.run(
            [sys.executable, str(CLOUD / "cloud_runner.py"), sub, "--help"],
            capture_output=True, text=True,
        )
        assert res.returncode == 0
        assert "--provider" in res.stdout

    monkeypatch.setattr(oci_provider, "find_oci_binary", lambda: "oci")
    monkeypatch.setattr(
        oci_provider,
        "resolve_oci_context",
        lambda **kw: {"compartment_id": "ocid1.tenancy.oc1..t1", "region": "eu-frankfurt-1", "bucket_name": "b", "tenancy_id": "ocid1.tenancy.oc1..t1"},
    )
    monkeypatch.setattr(
        oci_provider,
        "list_oci_instances",
        lambda *a, **k: [{"display-name": "cmw-1", "id": "ocid1.instance.oc1..w1", "shape": "VM.Standard.E4.Flex", "availability-domain": "AD-1", "lifecycle-state": "RUNNING"}],
    )
    monkeypatch.setattr(sys, "argv", ["cloud_runner.py", "status", "--provider", "oci"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    out = json.loads(capsys.readouterr().out)
    assert out[0]["id"] == "ocid1.instance.oc1..w1"
