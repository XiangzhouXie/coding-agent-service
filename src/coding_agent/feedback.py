"""Carry actual failure observations across repair rounds without recursive history."""

from copy import deepcopy
from pathlib import Path

from coding_agent.acceptance_context import acceptance_context
from coding_agent.recovery import execution_recovery_notes
from coding_agent.schemas import (
    FeedbackHistoryEntry,
    RepairFeedback,
    RepairResult,
    TestResult,
    VerificationResult,
)
from coding_agent.test_evidence import test_diagnostics

# 当前最多修复3轮，保留2轮历史即可覆盖之前的全部修复轮次。
MAX_HISTORY_ENTRIES = 2
MAX_HISTORY_DIAGNOSTIC_CHARS = 3000


def _compact_diagnostics(text: str) -> str:
    if len(text) <= MAX_HISTORY_DIAGNOSTIC_CHARS:
        return text
    marker = "\n[历史日志已截断，保留开头与结尾]\n"
    tail_size = MAX_HISTORY_DIAGNOSTIC_CHARS - 1000 - len(marker)
    return text[:1000] + marker + text[-tail_size:]


def build_repair_feedback(
    after: TestResult, verification: VerificationResult, *, workspace: Path,
    attempt: int, previous: RepairFeedback | None = None,
    repair: RepairResult | None = None, extra_execution_notes: list[str] | None = None,
) -> RepairFeedback:
    """Record this round and retain earlier evidence, even if test names are identical."""
    if attempt < 1:
        raise ValueError("Feedback requires a positive repair attempt")
    history = []
    if previous is not None:
        # 兼容旧文件：previous是刚上一轮的反馈，缺少轮次时由当前轮次推得。
        previous_attempt = previous.attempt or attempt - 1
        if not 0 < previous_attempt < attempt:
            raise ValueError("Previous feedback must belong to an earlier repair attempt")
        history = [entry.model_copy(deep=True) for entry in previous.history]
        history.append(FeedbackHistoryEntry(
            attempt=previous_attempt,
            failures=deepcopy(previous.failures),
            issues=list(previous.issues),
            review_evidence=list(previous.review_evidence),
            diagnostics=_compact_diagnostics(previous.diagnostics),
            execution_notes=list(previous.execution_notes),
        ))
        history = history[-MAX_HISTORY_ENTRIES:]
    failures = after.report.failures if after.reproduces_failure and after.report else []
    execution_notes = execution_recovery_notes(repair) if repair is not None else []
    execution_notes += extra_execution_notes or []
    # 测试失败时，保留独立诊断的新信息；旧版把失败项序列化进issues的重复记录不再转发。
    issues = verification.issues if (
        not execution_notes and (not failures or verification.diagnosis_status == "available")
    ) else []
    test_context = acceptance_context(after, workspace)
    if after.accepted and verification.verdict == "revise":
        test_context += (
            "\n本轮固定验收已通过。审查意见是待核对的返修依据，不代表已复现缺陷；"
            "请结合原始需求、源码和可运行反例判断，只修正确认存在的问题，"
            "不要为满足旧测试或未经证实的猜测改写需求；保留当前已通过的行为。"
        )
    return RepairFeedback(
        attempt=attempt,
        failures=failures,
        issues=issues,
        review_evidence=list(verification.evidence) if issues else [],
        diagnostics=test_diagnostics(after),
        test_context=test_context,
        history=history,
        execution_notes=execution_notes,
    )
