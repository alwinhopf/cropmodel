"""VM identity: least-privilege scopes and an optional dedicated service account."""
import pytest

import job_controller


def test_default_scopes_are_compute_and_storage_only(monkeypatch):
    monkeypatch.delenv("CROPMODEL_VM_SCOPES", raising=False)
    monkeypatch.delenv("CROPMODEL_VM_SERVICE_ACCOUNT", raising=False)
    assert job_controller.vm_identity_args() == ["--scopes=storage-rw,compute-rw"]


def test_service_account_and_scope_override(monkeypatch):
    monkeypatch.setenv("CROPMODEL_VM_SERVICE_ACCOUNT", "cropmodel-vm@example-project.iam.gserviceaccount.com")
    monkeypatch.setenv("CROPMODEL_VM_SCOPES", "cloud-platform")
    assert job_controller.vm_identity_args() == [
        "--scopes=cloud-platform",
        "--service-account=cropmodel-vm@example-project.iam.gserviceaccount.com",
    ]


def test_service_account_must_be_an_email(monkeypatch):
    monkeypatch.setenv("CROPMODEL_VM_SERVICE_ACCOUNT", "x --scopes=cloud-platform")
    with pytest.raises(ValueError):
        job_controller.vm_identity_args()


def test_orchestrator_create_command_has_no_cloud_platform_scope():
    from pathlib import Path
    source = (Path(job_controller.__file__).with_name("orchestrator.py")).read_text()
    assert "--scopes=cloud-platform" not in source
