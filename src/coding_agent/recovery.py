"""Allow bounded recovery of known operational failures, without accepting the candidate."""

from coding_agent.candidate import submission_notes
from coding_agent.schemas import RepairResult


def execution_recovery_notes(repair: RepairResult) -> list[str]:
    status = repair.agent_exit.get("exit_status")
    check = repair.candidate_check
    if (check is None or check.unsafe_paths or len(check.scope_violations) > 20
            or status not in {"Submitted", "SubmissionRejected", "LimitsExceeded", "TimeExceeded"}
            or repair.agent_exit.get("limit_reason") == "cost"):
        return []
    if status == "LimitsExceeded" and not (
        repair.agent_exit.get("limit_reason") == "steps" or repair.agent_calls >= 15
    ):
        return []
    notes = submission_notes(check)
    if check.scope_violations:
        notes.append("本轮未进入功能验收；流程只恢复普通越界文本，保留允许的代码改动后返修。")
    if status in {"LimitsExceeded", "TimeExceeded"}:
        notes.append("本轮达到次数或时间限制，尚未提交；已有代码保留，下一轮先核对当前代码再提交。")
    return notes
