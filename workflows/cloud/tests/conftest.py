"""Existing provider mocks use synthetic payloads; isolate their cloud admission too."""
from contextlib import nullcontext
import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

@pytest.fixture(autouse=True)
def mocked_admission_for_lifecycle_fixtures(request,monkeypatch):
    if request.node.path.name in ('test_cloud_lifecycle.py','test_orchestrator.py'):
        import job_controller, resource_admission
        monkeypatch.setattr(job_controller,'admit',lambda *a,**k:nullcontext())
        monkeypatch.setattr(resource_admission,'admit',lambda *a,**k:nullcontext())
        monkeypatch.setattr(job_controller,'preflight_vm',lambda *a,**k:{})
