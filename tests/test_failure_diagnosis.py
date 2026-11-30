"""Failed tests may receive independent critique, but can never be approved by a model."""

import json

import pytest

from coding_agent import verification
from coding_agent.feedback import build_repair_feedback
from coding_agent.read_only_agent import ReadOnlyAgentError
from coding_agent.repair import build_repair_task, collect_patch
from coding_agent.schemas import AcceptanceReport, CaseSpec, RepairResult, TokenUsage
from coding_agent.schemas import TestResult as Result


@pytest.fixture
def failed_candidate(tmp_path):
    source = tmp_path / "source"
    workspace = tmp_path / "workspace"
    source.mkdir()
    workspace.mkdir()
    original = b"def normalize(items): return sorted(items)\n"
    (source / "code.py").write_bytes(original)
    (workspace / "code.py").write_text("def normalize(items): return list(items)\n")
    patch, violations = collect_patch({"code.py": original}, workspace, ("code.py",))
    assert not violations
    case = CaseSpec(
        case_id="diagnosis-fixture", source_dir=source, allowed_files=("code.py",),
        task="normalize的结果应忽略输入顺序。", acceptance_script=tmp_path / "verify.py",
        expected_checks=2,
    )
    repair = RepairResult(
        workspace=workspace, trajectory_path=tmp_path / "trajectory.json", patch=patch,
        agent_exit={"exit_status": "Submitted"}, agent_calls=1,
        token_usage=TokenUsage(), estimated_cost_usd=None,
    )
    after = Result(
        expected_checks=2, returncode=1,
        report=AcceptanceReport(passed=1, total=2, failures=[{"check": "test_order"}]),
        stderr="FAIL: test_order (Tests)\nAssertionError: input order affected output\n",
    )
    return case, repair, after


def test_failed_candidate_receives_bounded_independent_critique_and_repair_keeps_both_sources(
    monkeypatch, failed_candidate,
):
    case, repair, after = failed_candidate
    calls = []

    def diagnose(messages, **kwargs):
        calls.append(kwargs)
        text = messages[0]["content"] + messages[1]["content"]
        assert case.task in text and repair.patch in text
        assert "input order affected output" in text
        assert "不能因为猜测隐藏测试" in text
        assert kwargs["max_calls"] == 3
        return json.dumps({
            "verdict": "revise", "summary": "候选没有归一化顺序。",
            "issues": ["当前直接返回输入顺序，应按需求归一化。"],
            "evidence": ["原始需求要求顺序无关，但补丁返回list(items)。"],
        })

    monkeypatch.setattr(verification, "run_read_only_agent", diagnose)
    result = verification.run_verification(case, repair, after, model_name="test/model")
    assert result.verdict == "revise" and result.diagnosis_status == "available"
    assert len(calls) == 1
    feedback = build_repair_feedback(after, result, workspace=repair.workspace, attempt=1)
    assert feedback.failures == after.report.failures
    assert feedback.issues == result.issues
    assert feedback.review_evidence == result.evidence
    task = build_repair_task(case, feedback=feedback)
    assert "test_order" in task and result.issues[0] in task and result.evidence[0] in task


@pytest.mark.parametrize("reply", [
    {"verdict": "approved", "summary": "模型认为可以通过", "evidence": ["猜测测试有误"],
     "diagnosis_status": "available"},
    {"verdict": "revise", "summary": "失败", "issues": [], "evidence": ["存在报错"]},
    {"verdict": "revise", "summary": "失败", "issues": ["猜测问题"], "evidence": []},
    {"verdict": "inconclusive", "summary": "未知"},
    {"verdict": "revise", "summary": "空内容", "issues": [" "], "evidence": [" "]},
    "not JSON",
])
def test_invalid_or_approved_diagnosis_never_overrides_failing_tests(monkeypatch, failed_candidate, reply):
    case, repair, after = failed_candidate
    text = reply if isinstance(reply, str) else json.dumps(reply)
    monkeypatch.setattr(verification, "run_read_only_agent", lambda *args, **kwargs: text)
    result = verification.run_verification(case, repair, after, model_name="test/model")
    assert result.verdict == "revise" and result.diagnosis_status == "unavailable"
    assert result.issues == [] and result.evidence == []
    feedback = build_repair_feedback(after, result, workspace=repair.workspace, attempt=1)
    assert feedback.failures == after.report.failures
    assert feedback.issues == feedback.review_evidence == []


@pytest.mark.parametrize("reason", ["模型接口余额不足。", "模型调用失败（APIError）。"])
def test_provider_outage_stops_instead_of_scheduling_another_repair(monkeypatch, failed_candidate, reason):
    case, repair, after = failed_candidate

    def unavailable(*args, **kwargs):
        raise ReadOnlyAgentError(reason)

    monkeypatch.setattr(verification, "run_read_only_agent", unavailable)
    result = verification.run_verification(case, repair, after, model_name="test/model")
    assert result.verdict == "inconclusive" and result.diagnosis_status == "unavailable"
    assert reason in result.summary


def test_diagnostic_format_budget_error_falls_back_to_raw_test_feedback(monkeypatch, failed_candidate):
    case, repair, after = failed_candidate

    def unavailable(*args, **kwargs):
        raise ReadOnlyAgentError("JSON 输出无效：缺少issues")

    monkeypatch.setattr(verification, "run_read_only_agent", unavailable)
    result = verification.run_verification(case, repair, after, model_name="test/model")
    assert result.verdict == "revise" and result.diagnosis_status == "unavailable"
    assert "缺少issues" in result.diagnosis_note


@pytest.mark.parametrize("problem", ["scope", "unsubmitted", "empty", "mismatch", "report_missing", "wrong_count"])
def test_invalid_candidates_or_reports_do_not_trigger_diagnostic_calls(monkeypatch, failed_candidate, problem):
    case, repair, after = failed_candidate
    if problem == "scope":
        repair = repair.model_copy(update={"scope_violations": ["notes.txt"]})
    elif problem == "unsubmitted":
        repair = repair.model_copy(update={"agent_exit": {"exit_status": "LimitsExceeded"}})
    elif problem == "empty":
        repair = repair.model_copy(update={"patch": ""})
    elif problem == "mismatch":
        (repair.workspace / "code.py").write_text("def normalize(items): return None\n")
    elif problem == "report_missing":
        after = after.model_copy(update={"report": None})
    else:
        after = after.model_copy(update={"expected_checks": 3})

    def forbidden(*args, **kwargs):
        raise AssertionError("Invalid candidate/report must not call a model")

    monkeypatch.setattr(verification, "run_read_only_agent", forbidden)
    result = verification.run_verification(case, repair, after, model_name="test/model")
    assert result.verdict != "approved" and result.diagnosis_status == "not_requested"


def test_last_failed_round_can_skip_diagnosis_but_last_passed_round_still_requires_review(
    monkeypatch, failed_candidate,
):
    case, repair, after = failed_candidate
    calls = []

    def final_review(messages, **kwargs):
        calls.append(kwargs)
        assert "max_calls" not in kwargs
        return json.dumps({"verdict": "approved", "summary": "通过", "evidence": ["测试及代码支持"]})

    monkeypatch.setattr(verification, "run_read_only_agent", final_review)
    failed = verification.run_verification(
        case, repair, after, model_name="test/model", diagnose_failures=False,
    )
    assert failed.verdict == "revise" and calls == []
    passed = after.model_copy(update={
        "returncode": 0, "report": AcceptanceReport(passed=2, total=2, failures=[]),
    })
    result = verification.run_verification(
        case, repair, passed, model_name="test/model", diagnose_failures=False,
    )
    assert result.verdict == "approved" and len(calls) == 1
