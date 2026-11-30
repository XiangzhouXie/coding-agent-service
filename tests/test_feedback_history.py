"""Retain conflicting observations across rounds without nesting feedback indefinitely."""

import pytest

from coding_agent.baseline import load_practice_case
from coding_agent.feedback import MAX_HISTORY_DIAGNOSTIC_CHARS, build_repair_feedback
from coding_agent.repair import build_repair_task
from coding_agent.schemas import AcceptanceReport, RepairFeedback, VerificationResult
from coding_agent.schemas import TestResult as Result


def failed(message):
    return Result(
        expected_checks=1, returncode=1,
        report=AcceptanceReport(passed=0, total=1, failures=[{"check": "test_same"}]),
        stderr=f"FAIL: test_same (Tests)\n{message}\n",
    )


def revise():
    return VerificationResult(verdict="revise", summary="测试未通过")


def test_same_test_name_keeps_old_assertion_and_new_exception_in_actual_repair_task(tmp_path):
    first = build_repair_feedback(
        failed("AssertionError: warning missing"), revise(), workspace=tmp_path, attempt=1,
    )
    second = build_repair_feedback(
        failed("IntegrityError: collision"), revise(), workspace=tmp_path, attempt=2, previous=first,
    )
    assert first.history == []
    assert second.attempt == 2 and [entry.attempt for entry in second.history] == [1]
    assert second.failures == second.history[0].failures
    task = build_repair_task(load_practice_case(), feedback=second)
    assert "AssertionError: warning missing" in task
    assert "IntegrityError: collision" in task
    assert "不同断言或异常" in task
    assert "不代表那些问题现在仍全部存在" in task


def test_history_stays_flat_bounded_and_does_not_mutate_previous_feedback(tmp_path):
    previous = None
    for attempt in range(1, 6):
        current = build_repair_feedback(
            failed(f"AssertionError: round {attempt}"), revise(),
            workspace=tmp_path, attempt=attempt, previous=previous,
        )
        if attempt == 3:
            assert [entry.attempt for entry in current.history] == [1, 2]
            previous.history[0].failures[0]["check"] = "mutated"
            previous.failures[0]["check"] = "also mutated"
            assert [entry.failures[0]["check"] for entry in current.history] == [
                "test_same", "test_same",
            ]
        previous = current
    assert [entry.attempt for entry in current.history] == [3, 4]
    for entry in current.model_dump()["history"]:
        assert "history" not in entry
        assert "test_context" not in entry


def test_historical_log_keeps_final_assertion_when_compacted(tmp_path):
    previous = RepairFeedback(attempt=1, diagnostics="Traceback header\n" + "noise\n" * 2000
                              + "AssertionError: final assertion\n")
    current = build_repair_feedback(
        failed("ValueError: latest"), revise(), workspace=tmp_path, attempt=2, previous=previous,
    )
    text = current.history[0].diagnostics
    assert len(text) == MAX_HISTORY_DIAGNOSTIC_CHARS
    assert text.startswith("Traceback header")
    assert text.endswith("AssertionError: final assertion\n")
    assert "ValueError: latest" in current.diagnostics


def test_historical_review_issues_are_kept_separate_from_current_test_failures(tmp_path):
    previous = RepairFeedback(attempt=1, issues=["review found missing boundary handling"])
    current = build_repair_feedback(
        failed("AssertionError: test failed"), revise(), workspace=tmp_path, attempt=2,
        previous=previous,
    )
    assert current.issues == []
    assert current.history[0].issues == previous.issues


def test_failure_diagnosis_and_evidence_survive_alongside_test_failures_and_history(tmp_path):
    review = VerificationResult(
        verdict="revise", summary="独立诊断", issues=["补丁违背原需求"],
        evidence=["任务要求顺序无关，候选直接比较列表"], diagnosis_status="available",
    )
    first = build_repair_feedback(
        failed("AssertionError: failed"), review, workspace=tmp_path, attempt=1,
    )
    assert first.failures and first.issues == review.issues and first.review_evidence == review.evidence
    second = build_repair_feedback(
        failed("AssertionError: latest"), revise(), workspace=tmp_path, attempt=2, previous=first,
    )
    assert second.history[0].issues == review.issues
    assert second.history[0].review_evidence == review.evidence


def test_legacy_feedback_without_attempt_can_be_used_as_immediately_previous_round(tmp_path):
    previous = RepairFeedback.model_validate({"diagnostics": "older warning failure"})
    current = build_repair_feedback(
        failed("ValueError: latest"), revise(), workspace=tmp_path, attempt=2, previous=previous,
    )
    assert current.history[0].attempt == 1


@pytest.mark.parametrize(("attempt", "previous"), [
    (0, None), (2, RepairFeedback(attempt=2)), (2, RepairFeedback(attempt=3)),
])
def test_out_of_order_rounds_are_rejected(tmp_path, attempt, previous):
    with pytest.raises(ValueError):
        build_repair_feedback(
            failed("AssertionError: latest"), revise(), workspace=tmp_path,
            attempt=attempt, previous=previous,
        )
