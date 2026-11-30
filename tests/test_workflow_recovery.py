"""Recover operational failures through the real graph and local acceptance checks."""

import json
import subprocess
import sys

import pytest

from coding_agent import baseline, verification, workflow
from coding_agent.execution import grade_report
from coding_agent.read_only_agent import ReadOnlyAgentError
from coding_agent.schemas import RepairPlan, RepairResult, TokenUsage

FIXED = (
    "from urllib.parse import parse_qs\n\n"
    "def parse_query(query):\n    return parse_qs(query, keep_blank_values=True)\n"
)


@pytest.fixture
def harness(monkeypatch, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    practice = baseline.load_practice_case()
    (source / "querykit.py").write_bytes((practice.source_dir / "querykit.py").read_bytes())
    (source / "notes.txt").write_text("original documentation\n")
    case = practice.model_copy(update={"source_dir": source})
    test_runs, review_calls = [], []

    def local_tests(image, workspace, case):
        test_runs.append(workspace)
        proc = subprocess.run(
            [sys.executable, "-B", str(case.acceptance_script), str(workspace)],
            capture_output=True, text=True, timeout=10, check=False,
        )
        return grade_report(
            returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr,
            expected_checks=case.expected_checks, command=[],
        )

    def approve(messages, *, workspace, model_name, result_model):
        review_calls.append(workspace)
        return json.dumps({"verdict": "approved", "summary": "通过", "evidence": ["本地验收5/5"]})

    monkeypatch.setattr(baseline, "resolve_image", lambda image: image)
    monkeypatch.setattr(workflow, "run_planning", lambda *args, **kwargs: RepairPlan(
        target_files=["querykit.py"], steps=["修复参数解析"], checks=["保留重复值和空值"],
    ))
    monkeypatch.setattr(verification, "run_read_only_agent", approve)
    return case, tmp_path / "run", local_tests, test_runs, review_calls


@pytest.mark.parametrize("problem", ["empty", "rejected", "scope", "steps", "time"])
def test_recoverable_failures_retry_then_require_real_tests_and_review(harness, problem):
    case, run, tests, test_runs, review_calls = harness
    calls = []

    def repair(case, workspace, image, output, *, plan, feedback):
        calls.append(feedback)
        status, limit_reason, agent_calls = "Submitted", None, 1
        if len(calls) == 1:
            if problem not in {"empty", "rejected"}:
                (workspace / "querykit.py").write_text(FIXED)
            if problem == "rejected":
                status = "SubmissionRejected"
            elif problem == "scope":
                (workspace / "notes.txt").write_text("changed documentation\n")
            elif problem == "steps":
                status, limit_reason, agent_calls = "LimitsExceeded", "steps", 15
            elif problem == "time":
                status, limit_reason = "TimeExceeded", "time"
        else:
            assert len(calls) == 2
            assert feedback.execution_notes
            assert feedback.failures == [] and feedback.issues == []
            if problem == "scope":
                assert (workspace / "notes.txt").read_text() == "original documentation\n"
                assert (workspace / "querykit.py").read_text() == FIXED
                assert any("已从原始源码恢复" in note for note in feedback.execution_notes)
                # No new code edit is needed: the complete existing patch must remain usable.
            elif problem in {"empty", "rejected"}:
                (workspace / "querykit.py").write_text(FIXED)
        return RepairResult(
            workspace=workspace, trajectory_path=output / "trajectory.json", patch="",
            agent_exit={"exit_status": status, "limit_reason": limit_reason},
            agent_calls=agent_calls, token_usage=TokenUsage(), estimated_cost_usd=None,
        )

    _, summary = workflow.run_workflow(
        "fake-image", case=case, run_dir=run, test_runner=tests, repair_runner=repair,
    )
    assert summary["accepted"] is True and summary["attempts"] == 2
    assert len(test_runs) == 2  # baseline + the actually submitted, in-scope candidate
    assert len(review_calls) == 1
    assert json.loads((run / "attempts/01/after.json").read_text())["accepted"] is False
    assert json.loads((run / "attempts/01/feedback.json").read_text())["execution_notes"]
    assert (case.source_dir / "notes.txt").read_text() == "original documentation\n"
    assert "notes.txt" not in (run / "patch.diff").read_text()
    if problem == "scope":
        assert json.loads((run / "attempts/01/scope-restoration.json").read_text())["restored_paths"] == [
            "notes.txt",
        ]
        assert json.loads((run / "attempts/01/repair.json").read_text())["scope_violations"] == [
            "notes.txt",
        ]


@pytest.mark.parametrize("problem", ["cost", "unknown", "symlink", "binary"])
def test_nonrecoverable_failures_stop_without_tests_or_review(harness, problem):
    case, run, tests, test_runs, review_calls = harness
    calls = []

    def repair(case, workspace, image, output, **kwargs):
        calls.append(output)
        (workspace / "querykit.py").write_text(FIXED)
        status, reason = "Submitted", None
        if problem == "cost":
            status, reason = "LimitsExceeded", "cost"
        elif problem == "unknown":
            status = "UnexpectedRuntimeError"
        elif problem == "symlink":
            (workspace / "leak").symlink_to(case.source_dir / "notes.txt")
        else:
            (workspace / "notes.txt").write_bytes(b"\xff\x00")
        return RepairResult(
            workspace=workspace, trajectory_path=output / "trajectory.json", patch="",
            agent_exit={"exit_status": status, "limit_reason": reason}, agent_calls=15,
            token_usage=TokenUsage(), estimated_cost_usd=None,
        )

    _, summary = workflow.run_workflow(
        "fake-image", case=case, run_dir=run, test_runner=tests, repair_runner=repair,
    )
    assert summary["accepted"] is False and summary["attempts"] == len(calls) == 1
    assert len(test_runs) == 1 and review_calls == []
    assert not (run / "attempts/01/feedback.json").exists()
    assert not (run / "attempts/01/scope-restoration.json").exists()
    assert (case.source_dir / "notes.txt").read_text() == "original documentation\n"


def test_persistent_empty_submissions_stop_at_three_rounds_and_keep_execution_history(harness):
    case, run, tests, test_runs, review_calls = harness
    calls = []

    def empty(case, workspace, image, output, *, plan, feedback):
        calls.append(feedback)
        if len(calls) == 3:
            assert feedback.history[0].execution_notes
        return RepairResult(
            workspace=workspace, trajectory_path=output / "trajectory.json", patch="",
            agent_exit={"exit_status": "SubmissionRejected"}, agent_calls=1,
            token_usage=TokenUsage(), estimated_cost_usd=None,
        )

    _, summary = workflow.run_workflow(
        "fake-image", case=case, run_dir=run, test_runner=tests, repair_runner=empty,
    )
    assert not summary["accepted"] and summary["attempts"] == len(calls) == 3
    assert "3 轮修复上限" in summary["failure_reason"]
    assert len(test_runs) == 1 and review_calls == []


def test_restoration_failure_stops_before_next_repair(harness, monkeypatch):
    case, run, tests, test_runs, review_calls = harness
    calls = []

    def repair(case, workspace, image, output, **kwargs):
        calls.append(output)
        (workspace / "querykit.py").write_text(FIXED)
        (workspace / "notes.txt").write_text("changed docs\n")
        return RepairResult(
            workspace=workspace, trajectory_path=output / "trajectory.json", patch="",
            agent_exit={"exit_status": "Submitted"}, agent_calls=1,
            token_usage=TokenUsage(), estimated_cost_usd=None,
        )

    def cannot_restore(*args, **kwargs):
        raise RuntimeError("restoration failed")

    monkeypatch.setattr(workflow, "restore_scope_changes", cannot_restore)
    _, summary = workflow.run_workflow(
        "fake-image", case=case, run_dir=run, test_runner=tests, repair_runner=repair,
    )
    assert not summary["accepted"] and summary["attempts"] == len(calls) == 1
    assert "准备返修失败" in summary["failure_reason"]
    assert len(test_runs) == 1 and review_calls == []


@pytest.mark.parametrize("problem", ["empty", "unsubmitted"])
def test_single_run_entry_also_skips_acceptance_for_invalid_submissions(harness, monkeypatch, problem):
    case, run, tests, test_runs, review_calls = harness

    def repair(case, workspace, image, output, **kwargs):
        return RepairResult(
            workspace=workspace, trajectory_path=output / "trajectory.json",
            patch="" if problem == "empty" else "candidate patch",
            agent_exit={"exit_status": "Submitted" if problem == "empty" else "LimitsExceeded"},
            agent_calls=1, token_usage=TokenUsage(), estimated_cost_usd=None,
        )

    monkeypatch.setattr(baseline, "run_tests", tests)
    monkeypatch.setattr(baseline, "run_repair", repair)
    monkeypatch.setattr(baseline, "new_run_dir", lambda: run)
    _, summary = baseline.run_baseline("fake-image", scripted=False, case=case)
    assert not summary["accepted"]
    assert len(test_runs) == 1 and review_calls == []
    assert json.loads((run / "after.json").read_text())["error"] == "invalid_candidate"


def test_workflow_discards_only_generated_bytecode_before_candidate_acceptance(harness):
    case, run, tests, test_runs, review_calls = harness

    def repair(case, workspace, image, output, **kwargs):
        (workspace / "querykit.py").write_text(FIXED)
        cache = workspace / "__pycache__/querykit.cpython-36.pyc"
        cache.parent.mkdir()
        cache.write_bytes(b"\xff\x00cache")
        return RepairResult(
            workspace=workspace, trajectory_path=output / "trajectory.json", patch="",
            agent_exit={"exit_status": "Submitted"}, agent_calls=1,
            token_usage=TokenUsage(), estimated_cost_usd=None,
        )

    _, summary = workflow.run_workflow(
        "fake-image", case=case, run_dir=run, test_runner=tests, repair_runner=repair,
    )
    assert summary["accepted"] and summary["attempts"] == 1
    assert len(test_runs) == 2 and len(review_calls) == 1
    assert json.loads((run / "attempts/01/generated-artifacts-workflow.json").read_text()) == {
        "removed_paths": ["__pycache__/querykit.cpython-36.pyc"],
    }


def test_failure_diagnosis_balance_error_stops_before_another_repair(harness, monkeypatch):
    case, run, tests, test_runs, review_calls = harness
    repair_calls, diagnosis_calls = [], []

    def repair(case, workspace, image, output, **kwargs):
        repair_calls.append(output)
        (workspace / "querykit.py").write_text(
            "from urllib.parse import parse_qs\n"
            "def parse_query(query): return parse_qs(query)\n"
        )
        return RepairResult(
            workspace=workspace, trajectory_path=output / "trajectory.json", patch="",
            agent_exit={"exit_status": "Submitted"}, agent_calls=1,
            token_usage=TokenUsage(), estimated_cost_usd=None,
        )

    def balance_error(*args, **kwargs):
        diagnosis_calls.append(kwargs)
        assert kwargs["max_calls"] == 3
        raise ReadOnlyAgentError("模型接口余额不足。")

    monkeypatch.setattr(verification, "run_read_only_agent", balance_error)
    _, summary = workflow.run_workflow(
        "fake-image", case=case, run_dir=run, test_runner=tests, repair_runner=repair,
    )
    assert not summary["accepted"] and summary["attempts"] == 1
    assert "余额不足" in summary["failure_reason"]
    assert len(repair_calls) == len(diagnosis_calls) == 1
    assert len(test_runs) == 2 and review_calls == []
    assert not (run / "attempts/01/feedback.json").exists()
