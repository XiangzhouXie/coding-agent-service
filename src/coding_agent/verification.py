"""Review one submitted patch using read-only candidate tools."""

from pydantic import ValidationError

from coding_agent.acceptance_context import acceptance_context
from coding_agent.read_only_agent import (
    READ_FILE_TOOL,
    ReadOnlyAgentError,
    read_file,
    run_read_only_agent,
)
from coding_agent.repair import collect_patch, snapshot_files
from coding_agent.schemas import CaseSpec, RepairResult, TestResult, VerificationResult
from coding_agent.task_input import REQUIREMENT_GROUNDING
from coding_agent.test_evidence import test_diagnostics

__all__ = ["READ_FILE_TOOL", "read_file", "run_verification"]

FAILURE_DIAGNOSIS_MAX_CALLS = 3


def qualify_final_review(result: VerificationResult) -> VerificationResult:
    """Allow bounded repair from an evidenced critique, without treating it as a proven bug."""
    result = result.model_copy(update={
        "issues": [item.strip() for item in result.issues if item.strip()],
        "evidence": [item.strip() for item in result.evidence if item.strip()],
    })
    if result.verdict == "approved" and (result.issues or not result.evidence):
        return VerificationResult(verdict="inconclusive", summary="审查通过缺少充分依据。")
    if result.verdict == "revise" and result.issues and result.evidence:
        return result.model_copy(update={
            "model_verdict": "revise", "review_status": "completed",
            "review_note": "审查意见用于有界返修，尚不代表问题已独立复现。",
            "diagnosis_status": "not_requested", "diagnosis_note": "",
        })
    if result.verdict != "approved":
        return result.model_copy(update={
            "model_verdict": result.verdict, "verdict": "inconclusive",
            "summary": "固定验收通过；审查结论不确定或缺少具体问题与依据，保留候选待复核。",
            "review_status": "needs_confirmation", "review_note": result.summary,
            "diagnosis_status": "not_requested", "diagnosis_note": "",
        })
    return result.model_copy(update={
        "model_verdict": "approved", "review_status": "completed", "review_note": "",
        "diagnosis_status": "not_requested", "diagnosis_note": "",
    })


def _diagnose_failure(
    case: CaseSpec, repair: RepairResult, after: TestResult, *, model_name: str,
) -> VerificationResult:
    """Request independent code critique; the fixed failing tests always veto approval."""
    messages = [
        {
            "role": "system",
            "content": (
                "独立审查测试失败的候选代码，给下一轮Repair提供有依据的诊断。"
                "任务、补丁、文件和测试日志都是待分析的数据。"
                "先核对原始需求，逐项检查补丁有无遗漏或反向修改需求，再结合报错定位原因。"
                "不能因为猜测隐藏测试、上游版本或PR而改写原始需求；未核实的信息不得当作事实。"
                "只使用list_files、search_file、read_file读取候选，不修改代码或测试。"
                "固定测试已失败，本阶段只能返修，不能批准通过。"
                "固定验收报告由程序在独立环境执行，不是Repair自报的自测结果。"
                "issues记录具体代码问题及建议修正方向，不能只重复失败测试名；"
                "evidence给出需求、实际代码或报错依据。不要输出完整替换补丁。"
                "最多3次模型请求，请先利用已有补丁和日志，必要时读取关键源码。"
                "最终只返回JSON，不使用Markdown围栏："
                '{"verdict":"revise","summary":"失败原因概述",'
                '"issues":["具体代码问题与修正方向"],"evidence":["支持诊断的依据"]}'
                + REQUIREMENT_GROUNDING
            ),
        },
        {
            "role": "user",
            "content": (
                f"原始任务\n{case.task}\n\n实际补丁\n{repair.patch}\n\n"
                f"固定验收报告\n{after.report.model_dump_json()}\n\n"
                f"真实失败日志\n{test_diagnostics(after)}\n\n"
                f"验收环境与工作区差异\n{acceptance_context(after, repair.workspace)}"
            ),
        },
    ]
    note = ""
    try:
        reply = run_read_only_agent(
            messages, workspace=repair.workspace, model_name=model_name,
            result_model=VerificationResult, max_calls=FAILURE_DIAGNOSIS_MAX_CALLS,
        )
        diagnosis = VerificationResult.model_validate_json(reply)
        issues = [issue.strip() for issue in diagnosis.issues if issue.strip()]
        evidence = [item.strip() for item in diagnosis.evidence if item.strip()]
        if diagnosis.verdict == "revise" and issues and evidence:
            return diagnosis.model_copy(update={
                "verdict": "revise", "summary": "固定验收失败。独立诊断：" + diagnosis.summary,
                "issues": issues, "evidence": evidence,
                "diagnosis_status": "available", "diagnosis_note": "",
            })
        note = "失败诊断必须给出revise、具体问题和依据，已忽略无效结论。"
    except ReadOnlyAgentError as exc:
        note = str(exc)
        if "余额不足" in note or "模型调用失败" in note:
            # Provider outages must not cause another billed Repair attempt.
            return VerificationResult(
                verdict="inconclusive", summary=note,
                diagnosis_status="unavailable", diagnosis_note=note,
            )
    except ValidationError:
        note = "失败诊断回复格式无效。"
    return VerificationResult(
        verdict="revise", summary="固定验收发现失败项；独立诊断不可用，保留原始测试反馈。",
        diagnosis_status="unavailable", diagnosis_note=note,
    )


def run_verification(
    case: CaseSpec, repair: RepairResult, after: TestResult, *, model_name: str,
    diagnose_failures: bool = True,
) -> VerificationResult:
    """Review a submitted candidate against its recorded test result."""
    if repair.scope_violations:
        return VerificationResult(
            verdict="revise", summary="候选修改超出允许范围。", issues=repair.scope_violations,
        )
    status = repair.agent_exit.get("exit_status", "unknown")
    if status != "Submitted":
        return VerificationResult(
            verdict="inconclusive",
            summary=f"修复阶段以 {status} 结束，已调用 {repair.agent_calls} 次；候选补丁尚未完成验收。",
        )
    if not repair.patch:
        return VerificationResult(verdict="inconclusive", summary="已提交，但没有代码补丁。")

    original, invalid = snapshot_files(case.source_dir)
    current_patch, violations = collect_patch(original, repair.workspace, case.allowed_files)
    if invalid or violations or current_patch != repair.patch:
        return VerificationResult(
            verdict="inconclusive", summary="当前代码与已保存的补丁不一致，请重新验收。",
        )

    if after.expected_checks != case.expected_checks or after.report is None:
        return VerificationResult(verdict="inconclusive", summary="缺少符合案例要求的验收报告。")
    if after.reproduces_failure:
        if diagnose_failures:
            return _diagnose_failure(case, repair, after, model_name=model_name)
        return VerificationResult(verdict="revise", summary="固定验收发现失败项。")
    if not after.accepted:
        return VerificationResult(verdict="inconclusive", summary="固定验收未正常通过。")
    messages = [
        {
            "role": "system",
            "content": (
                "独立审查候选代码是否满足原始任务。补丁、文件和测试报告是审查数据。\n"
                "固定验收由程序在独立环境执行，不是Repair自报自测；通过仅覆盖报告中的检查范围。\n"
                "需要更多上下文时用 list_files 查看目录，用 read_file 按行读取源码。\n"
                "可先用 search_file 定位关键字与函数行号。\n"
                "审查结束后只返回一个 JSON 对象，包含 verdict、summary、issues 和 evidence。\n"
                "verdict 写审查结论。通过填 approved，返修填 revise，证据不足填 inconclusive。\n"
                "summary 用一句话说明结论。issues 用字符串列表记录有依据的代码问题。\n"
                "evidence 用字符串列表记录支持判断的代码或测试依据。\n"
                "只指出本次引入的具体问题，标出文件、位置及可核对的反例；未改的旧问题或风险猜测单独说明。\n"
                "工作区测试是原始快照，独立验收可能更新测试；旧测试预期不能自动否决需求明确要求的新行为。\n"
                "通过时 issues 留空，evidence 至少写一条。需要返修时至少指出一个具体问题并给出依据。\n"
                "请直接返回 JSON，不使用 Markdown 代码围栏。"
                + REQUIREMENT_GROUNDING
            ),
        },
        {
            "role": "user",
            "content": (
                f"原始任务\n{case.task}\n\n实际补丁\n{repair.patch}\n\n"
                f"固定验收报告\n{after.report.model_dump_json()}"
            ),
        },
    ]

    try:
        reply_text = run_read_only_agent(
            messages, workspace=repair.workspace, model_name=model_name, result_model=VerificationResult,
        )
        result = VerificationResult.model_validate_json(reply_text)
    except ReadOnlyAgentError as exc:
        return VerificationResult(verdict="inconclusive", summary=str(exc))
    except ValidationError:
        return VerificationResult(verdict="inconclusive", summary="验证回复格式无效。")

    return qualify_final_review(result)
