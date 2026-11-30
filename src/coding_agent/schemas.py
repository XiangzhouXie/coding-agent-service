"""Shared inputs and results for planning, repair, and verification."""

from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    computed_field,
    field_validator,
    model_validator,
)

Count = Annotated[int, Field(strict=True, ge=0)]
PositiveCount = Annotated[int, Field(strict=True, gt=0)]
PlanText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class CaseSpec(BaseModel):
    """Program-managed case configuration; private checks stay outside the workspace."""

    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(min_length=1)
    source_dir: Path
    task: str = Field(min_length=1)
    allowed_files: tuple[str, ...] = Field(min_length=1)
    acceptance_script: Path
    expected_checks: PositiveCount
    synthetic: bool = True

    @field_validator("allowed_files")
    @classmethod
    def relative_files(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for value in values:
            path = PurePosixPath(value)
            if (not value or path.is_absolute() or ".." in path.parts
                    or "\\" in value or path.as_posix() != value or value == "."):
                raise ValueError("allowed_files must contain relative POSIX file paths")
        if len(set(values)) != len(values):
            raise ValueError("allowed_files must not contain duplicates")
        return values


class RepairPlan(BaseModel):
    """Suggested files, changes, and checks for one known defect."""

    model_config = ConfigDict(extra="forbid")

    # 建议修改的文件，由程序检查是否在案例允许的范围内。
    target_files: list[PlanText] = Field(min_length=1)
    # 给修复 Agent 的具体修改步骤。
    steps: list[PlanText] = Field(min_length=1)
    # 修复后建议检查的场景和预期行为。
    checks: list[PlanText] = Field(min_length=1)


class FeedbackHistoryEntry(BaseModel):
    """A past observation, without nesting its own history or environment instructions."""

    # 产生这些失败证据的修复轮次。
    attempt: PositiveCount
    failures: list[dict[str, Any]] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    review_evidence: list[str] = Field(default_factory=list)
    # 保留历史真实日志的摘要，不由模型重新编写要求。
    diagnostics: str = ""
    # 历史提交、修改范围或运行限制问题，与代码审查问题分开。
    execution_notes: list[str] = Field(default_factory=list)


class RepairFeedback(BaseModel):
    # 当前反馈对应的修复轮次；旧版保存文件缺少该字段时为 0。
    attempt: Count = 0
    # 固定验收测出的失败项，保留输入、预期结果和实际结果。
    failures: list[dict[str, Any]] = Field(default_factory=list)
    # Verifier有依据的代码问题；可来自测试失败后的独立诊断或最终代码审查。
    issues: list[str] = Field(default_factory=list)
    # 支持独立诊断的需求、源码或报错依据，与建议一起交给Repair。
    review_evidence: list[str] = Field(default_factory=list)
    # 从本轮真实测试日志中截取的断言/异常；完整日志仍保留在 after.json。
    diagnostics: str = ""
    # 独立验收与工作区的差异说明，以及日志对应测试方法的静态核对结果。
    test_context: str = ""
    # 更早轮次的失败证据；当前轮证据仍在上面的字段里，不在这里重复。
    history: list[FeedbackHistoryEntry] = Field(default_factory=list)
    # 程序检查出的提交/范围/运行问题，不表示功能测试已通过。
    execution_notes: list[str] = Field(default_factory=list)


class AcceptanceReport(BaseModel):
    """The report format emitted by the currently supported acceptance script."""

    model_config = ConfigDict(extra="forbid", strict=True)

    # 实际通过的检查项数。
    passed: Count
    # 实际执行的检查项总数。
    total: PositiveCount
    # 每个失败项的详情，例如输入、预期结果和实际结果。
    failures: list[dict[str, Any]]

    @model_validator(mode="after")
    def consistent_counts(self) -> Self:
        if self.passed > self.total or len(self.failures) != self.total - self.passed:
            raise ValueError("test counts and failure details disagree")
        return self


class TestResult(BaseModel):
    """Acceptance is derived from the process AND its validated report."""

    # 执行验收时使用的命令及其参数。
    command: list[str] = Field(default_factory=list)
    # 案例要求执行的检查项数，用来核对实际报告的 total。
    expected_checks: PositiveCount
    # 测试进程的退出码。当前脚本约定 0 表示全通过，1 表示有失败项。
    returncode: int | None = None
    # 从 stdout 解析并校验后的报告，包含通过数、总数和失败详情。
    report: AcceptanceReport | None = None
    # 命令的标准输出原文，验收脚本在这里输出 JSON 报告。
    stdout: str = ""
    # 命令的标准错误输出，用来排查执行时的报错。
    stderr: str = ""
    # 这次测试是否超过了允许的运行时间。
    timed_out: bool = False
    # 执行或报告解析问题。具体的测试失败项记录在 report.failures 中。
    error: str | None = None

    # 测试正常结束、检查项数符合预期且全部通过时为 True。
    @computed_field
    @property
    def accepted(self) -> bool:
        return bool(
            not self.timed_out and self.error is None and self.returncode == 0
            and self.report is not None and self.report.total == self.expected_checks
            and self.report.passed == self.expected_checks
        )

    # 测试正常运行且确实测出了失败时为 True，Planner 用它确认缺陷已复现。
    @property
    def reproduces_failure(self) -> bool:
        return bool(
            not self.timed_out and self.error is None and self.returncode == 1
            and self.report is not None and self.report.total == self.expected_checks
            and self.report.passed < self.report.total
        )


class TokenUsage(BaseModel):
    prompt_tokens: Count = 0
    completion_tokens: Count = 0
    total_tokens: Count = 0


class CandidateCheck(BaseModel):
    """Check the current workspace against the original source, without grading correctness."""

    has_patch: bool
    scope_violations: list[str] = Field(default_factory=list)
    # 链接、特殊文件、非UTF-8变更等不进入自动恢复。
    unsafe_paths: list[str] = Field(default_factory=list)

    @computed_field
    @property
    def ready_for_submission(self) -> bool:
        return self.has_patch and not self.scope_violations and not self.unsafe_paths


class RepairResult(BaseModel):
    """A repair submission, not a claim that the tests passed."""

    workspace: Path
    trajectory_path: Path
    agent_exit: dict[str, Any]
    agent_calls: Count
    token_usage: TokenUsage
    estimated_cost_usd: float | None
    patch: str
    scope_violations: list[str] = Field(default_factory=list)
    # 当前完整候选的检查，旧版结果文件可能没有此字段。
    candidate_check: CandidateCheck | None = None


class VerificationResult(BaseModel):
    """Structured result of an independent patch review."""

    model_config = ConfigDict(extra="forbid")

    verdict: Literal["approved", "revise", "inconclusive"]
    summary: str = Field(min_length=1)
    issues: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    # 程序记录失败诊断是否成功；模型不能据此覆盖固定验收结果。
    diagnosis_status: Literal["not_requested", "available", "unavailable"] = "not_requested"
    diagnosis_note: str = ""
    # 模型原始意见与程序决策分开保存；这些字段由程序覆盖，不信任模型自报。
    model_verdict: Literal["approved", "revise", "inconclusive"] | None = None
    review_status: Literal["not_requested", "completed", "needs_confirmation"] = "not_requested"
    review_note: str = ""
