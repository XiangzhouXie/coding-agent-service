"""Acceptance must reject incomplete repairs and invalid process reports."""

import json
import subprocess
import sys

import pytest

from coding_agent import execution
from coding_agent.baseline import CASE, load_practice_case


@pytest.mark.parametrize(
    ("implementation", "passed", "accepted"),
    [
        ("return parse_qs(query)", 4, False),
        ("return parse_qs(query, keep_blank_values=True)", 5, True),
    ],
)
def test_score_real_candidate_behavior(tmp_path, implementation, passed, accepted):
    (tmp_path / "querykit.py").write_text(
        "from urllib.parse import parse_qs\ndef parse_query(query):\n"
        f"    {implementation}\n"
    )
    process = subprocess.run(
        [sys.executable, str(CASE / "verify.py"), str(tmp_path)],
        capture_output=True, text=True, check=False,
    )
    result = execution.grade_report(
        returncode=process.returncode, stdout=process.stdout, stderr=process.stderr,
        expected_checks=5,
    )
    assert result.report.passed == passed
    assert result.accepted is accepted


@pytest.mark.parametrize("report", [
    "", "not-json", "null", "[]",
    json.dumps({"passed": True, "total": 5, "failures": []}),
    json.dumps({"passed": 5, "total": 5, "failures": [{"error": "still broken"}]}),
    json.dumps({"passed": 1, "total": 1, "failures": []}),
])
def test_zero_exit_is_insufficient_without_complete_valid_report(report):
    result = execution.grade_report(
        returncode=0, stdout=report, stderr="", expected_checks=5,
    )
    assert not result.accepted
    assert not result.reproduces_failure


def test_nonzero_exit_overrides_success_report():
    result = execution.grade_report(
        returncode=1, stdout='{"passed": 5, "total": 5, "failures": []}',
        stderr="process failed", expected_checks=5,
    )
    assert not result.accepted
    assert not result.reproduces_failure


def test_report_count_comes_from_case_not_fixed_five():
    result = execution.grade_report(
        returncode=0, stdout='{"passed": 2, "total": 2, "failures": []}',
        stderr="", expected_checks=2,
    )
    assert result.accepted


def test_test_timeout_is_recorded_and_own_container_is_stopped(monkeypatch, tmp_path):
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[:2] == ["docker", "run"]:
            raise subprocess.TimeoutExpired(command, 1, output=b"partial output")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(execution.subprocess, "run", fake_run)
    result = execution.run_tests("fake-image", tmp_path, load_practice_case(), timeout=1)
    name = calls[0][calls[0].index("--name") + 1]
    assert result.timed_out and not result.accepted
    assert result.error == "timeout" and result.stdout == "partial output"
    assert calls[1] == ["docker", "rm", "-f", name]
