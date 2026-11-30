"""Data shared by the steps of one repair task."""

from pathlib import Path
from typing import Any, NotRequired, TypedDict

from coding_agent.schemas import (
    CaseSpec,
    RepairFeedback,
    RepairPlan,
    RepairResult,
    TestResult,
    VerificationResult,
)


class WorkflowState(TypedDict):
    # 本次运行的总目录，用来保存计划、补丁和各阶段的报告。
    run_dir: Path
    # 原始任务和案例配置，包括修复要求、允许修改的文件和验收规则。
    case: CaseSpec
    # 本次运行的代码目录，修复 Agent 在这里修改文件。
    workspace: NotRequired[Path]
    # 修复前的测试结果，供 Planner 查看哪些检查失败了。
    before: NotRequired[TestResult]
    # Planner 生成的修复计划，记录改哪些文件、怎么改、怎么验证。
    plan: NotRequired[RepairPlan]
    # 修复 Agent 的提交结果，包括补丁、退出状态和违规文件。
    repair: NotRequired[RepairResult]
    # 修复后的测试结果，记录实际通过了哪些检查。
    after: NotRequired[TestResult]
    # 验证 Agent 的独立审查结论，包括发现的问题和判断依据。
    verification: NotRequired[VerificationResult]
    # 已通过固定验收的不可覆盖补丁快照；不等于审查批准。
    passed_candidates: NotRequired[list[dict[str, Any]]]
    # prepare 确认后的 Docker 镜像 ID，后续修复和验收使用同一个镜像。
    image: NotRequired[str]
    # 当前修复轮次，首轮为 1。
    attempt: NotRequired[int]
    # 上一轮问题与更早轮次的失败证据，供返修时一起核对。
    feedback: NotRequired[RepairFeedback]
    # 阻止流程继续的错误，由 finalize 写入结果。
    error: NotRequired[str]
    # finalize 产出的最终运行汇总。
    summary: NotRequired[dict[str, Any]]


def load_saved_state(run_dir: Path) -> WorkflowState:
    run_dir = run_dir.resolve(strict=True)
    case = CaseSpec.model_validate_json((run_dir / "case.json").read_text(encoding="utf-8"))
    return {"run_dir": run_dir, "case": case}
