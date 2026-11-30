"""A shared provider outage must stop the batch and preserve its checkpoint."""

import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from coding_agent import swebench_batch as batch
from coding_agent.baseline import save_json
from coding_agent.schemas import AcceptanceReport
from coding_agent.schemas import TestResult as AcceptanceResult


def test_balance_failure_stops_before_next_task(monkeypatch, tmp_path):
    save_json(tmp_path / "manifest.json", {"count": 2})
    (tmp_path / "selected-instances.json").write_text(json.dumps([
        {"instance_id": "first", "image": "test-image", "patch": "reference"},
        {"instance_id": "second", "image": "test-image", "patch": "reference"},
    ]))
    calls = []

    def run(image, **kwargs):
        calls.append(kwargs)
        return kwargs["run_dir"], {
            "accepted": False, "verdict": "inconclusive", "attempts": 0,
            "failure_reason": "生成修复计划失败：模型接口余额不足。",
        }

    monkeypatch.setenv("MODEL_NAME", "test/model")
    monkeypatch.setattr(batch, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setattr(batch, "prepare_case", lambda *args, **kwargs: SimpleNamespace(source_dir=tmp_path))
    monkeypatch.setattr(batch, "OfficialAcceptance", lambda *args: SimpleNamespace(
        evaluate_patch=lambda *args: AcceptanceResult(
            expected_checks=1, returncode=0,
            report=AcceptanceReport(passed=1, total=1, failures=[]),
        ), directory=tmp_path,
    ))
    monkeypatch.setattr(batch, "run_workflow", run)
    monkeypatch.setattr(batch.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(
        args, returncode=0,
    ))
    monkeypatch.setattr(sys, "argv", ["batch", "--root", str(tmp_path)])

    assert batch.main() == 2
    assert len(calls) == 1
    assert json.loads((tmp_path / "manifest.json").read_text())["status"] == "blocked_model_balance"
    assert json.loads((tmp_path / "report.json").read_text())["finished"] == 1
    assert not (tmp_path / "tasks" / "second").exists()


@pytest.mark.parametrize("manifest_exists", [True, False])
def test_invalid_reference_environment_does_not_call_agents(monkeypatch, tmp_path, manifest_exists):
    if manifest_exists:
        save_json(tmp_path / "manifest.json", {"count": 2})
    save_json(tmp_path / "run-control.json", {"requested_limit": 1})
    (tmp_path / "selected-instances.json").write_text(json.dumps([
        {"instance_id": "first", "image": "test-image", "patch": "reference"},
        {"instance_id": "second", "image": "test-image", "patch": "reference"},
    ]))
    calls = []
    monkeypatch.setenv("MODEL_NAME", "test/model")
    monkeypatch.setattr(batch, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setattr(batch, "prepare_case", lambda *args, **kwargs: SimpleNamespace(source_dir=tmp_path))
    monkeypatch.setattr(batch, "OfficialAcceptance", lambda *args: SimpleNamespace(
        evaluate_patch=lambda *args: AcceptanceResult(expected_checks=1, error="network_failure"),
        directory=tmp_path,
    ))
    monkeypatch.setattr(batch, "run_workflow", lambda *args, **kwargs: calls.append(kwargs))
    monkeypatch.setattr(batch.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(
        args, returncode=0,
    ))
    monkeypatch.setattr(sys, "argv", ["batch", "--root", str(tmp_path)])

    assert batch.main() == 0
    assert not calls
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["selected"] == 1 and report["finished"] == 1
    assert "官方修复对照未通过" in report["results"][0]["failure_reason"]
    assert not (tmp_path / "tasks" / "second").exists()
    assert json.loads((tmp_path / "manifest.json").read_text())["count"] == 2


def test_network_fixture_is_limited_to_the_validated_requests_instance():
    options, setup = batch.evaluation_environment("psf__requests-1963")
    assert "--network=bridge" in options
    assert "HTTPBIN_URL=https://httpbin.org/" in options
    assert "REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt" in options
    assert "requests/cacert.pem" in setup
    assert batch.evaluation_environment("django__django-11133") == (["--network=none"], "")
    assert batch.evaluation_environment("psf__requests-another") == (["--network=none"], "")
