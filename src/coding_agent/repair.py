"""Reusable mini-SWE-agent repair stage. Acceptance happens separately."""

import difflib
import json
import os
import shlex
import subprocess
from pathlib import Path

from coding_agent.acceptance_context import TEST_ENVIRONMENT_CONTEXT
from coding_agent.context import allowed_files_context
from coding_agent.execution import container_limits
from coding_agent.model_profile import RepairModelProfile
from coding_agent.schemas import CaseSpec, RepairFeedback, RepairPlan, RepairResult, TokenUsage
from coding_agent.task_input import REQUIREMENT_GROUNDING


def prepare_sdk(config_dir: Path) -> None:
    os.environ.setdefault("MSWEA_GLOBAL_CONFIG_DIR", str(config_dir))
    os.environ.setdefault("MSWEA_SILENT_STARTUP", "1")
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    os.environ.setdefault("MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT", "2")


class ScriptedModel:
    """Known actions for the query-parser plumbing check, not an offline agent."""

    def __init__(self):
        self.config = {}
        fixed = (
            "from urllib.parse import parse_qs\n\n"
            "def parse_query(query: str) -> dict[str, list[str]]:\n"
            "    return parse_qs(query, keep_blank_values=True)\n"
        )
        edit = f"from pathlib import Path; Path('querykit.py').write_text({fixed!r})"
        self.commands = iter([
            "cat querykit.py", f"python -c {shlex.quote(edit)}",
            "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT",
        ])

    def query(self, messages, **kwargs):
        return {"role": "assistant", "content": "Scripted infrastructure check",
                "extra": {"actions": [{"command": next(self.commands)}], "cost": 0.0}}

    def format_message(self, **kwargs):
        return kwargs

    def format_observation_messages(self, message, outputs, template_vars=None):
        return [{"role": "user", "content": json.dumps(outputs)}]

    def get_template_vars(self):
        return {}

    def serialize(self):
        return {"model": {"kind": "scripted-no-llm"}}


def snapshot_files(root: Path) -> tuple[dict[str, bytes], list[str]]:
    """Do not follow symlinks or read special files left by candidate code."""
    files = {}
    invalid = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            invalid.append(relative)
        elif path.is_file():
            files[relative] = path.read_bytes()
        elif not path.is_dir():
            invalid.append(relative)
    return files, invalid


def collect_patch(
    before: dict[str, bytes], workspace: Path, allowed_files: tuple[str, ...],
) -> tuple[str, list[str]]:
    after, invalid = snapshot_files(workspace)
    changed = [name for name in sorted(before.keys() | after.keys())
               if before.get(name) != after.get(name)]
    violations = set(invalid) | (set(changed) - set(allowed_files))
    diffs = []
    for name in changed:
        try:
            old = before.get(name, b"").decode("utf-8")
            new = after.get(name, b"").decode("utf-8")
        except UnicodeDecodeError:
            violations.add(name)
            continue
        diff = list(difflib.unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True),
            fromfile=f"a/{name}" if name in before else "/dev/null",
            tofile=f"b/{name}" if name in after else "/dev/null",
        ))
        for line in diff:
            diffs.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(diffs), sorted(violations)


def build_repair_task(
    case: CaseSpec, *, plan: RepairPlan | None = None, feedback: RepairFeedback | None = None,
) -> str:
    """Build exactly the task sent to Repair; usable for replay without Docker or an API."""
    task = case.task
    if plan is not None:
        if not set(plan.target_files).issubset(case.allowed_files):
            raise RuntimeError("修复计划包含不允许修改的文件。")
        task += f"\n\nPlanner 修复计划\n{plan.model_dump_json(indent=2)}"
    if feedback is not None:
        task += f"\n\n返修反馈（当前轮与历史证据）\n{feedback.model_dump_json(indent=2)}"
        task += (
            "\n返修时先依据反馈简述上一轮失败原因、这次的修改点与验证办法，再执行终端操作。"
            "history是更早轮次的实际失败观测，不代表那些问题现在仍全部存在。"
            "同一个测试名在不同轮次可能因不同断言或异常失败，不要按测试名忽略历史日志。"
            "检查本次方案能否同时处理历史证据和当前失败，避免修好新问题又改回旧问题。"
            "原计划若与新证据冲突，应调整方案，不要只重复原计划。"
            "issues与review_evidence是独立Reviewer的问题和依据，核对后用于修正方案，"
            "不能把审查意见当作固定验收的豁免。"
            "优先采用test_context中的核对结果，不要重复搜索已确认没有静态定义的测试。"
            "execution_notes记录提交、范围或运行限制问题，不代表功能测试结果。"
            "上一轮允许的源码改动仍在工作区，先核对已有改动，避免重复从原始代码开始。"
            "若缺少证据，请说明不确定性，不要根据测试名称猜测或针对某条断言硬编码。"
        )
    return task


def run_repair(
    case: CaseSpec, workspace: Path, image: str, output: Path, *, scripted: bool = False,
    plan: RepairPlan | None = None,
    feedback: RepairFeedback | None = None,
    repository_path: str = "/workspace",
    python_path: str | None = None,
    image_source_path: str | None = None,
) -> RepairResult:
    """Modify a prepared workspace and return artifacts; never grade its own success."""
    task = build_repair_task(case, plan=plan, feedback=feedback)

    prepare_sdk(output.parent / "sdk-config")
    from coding_agent.candidate import cleanup_bytecode_cache, inspect_candidate
    from coding_agent.repair_agent import BudgetedRepairAgent
    from coding_agent.repair_environment import CheckedDockerEnvironment

    original, source_invalid = snapshot_files(case.source_dir)
    if source_invalid:
        raise RuntimeError("原始源码包含不支持的文件。")
    before, invalid = snapshot_files(workspace)
    if invalid:
        raise RuntimeError(f"原始工作目录包含不支持的文件：{invalid}")
    if scripted:
        if case.case_id != "synthetic-query-parser":
            raise RuntimeError("固定动作仅用于查询参数练习题。")
        model = ScriptedModel()
        profile_record = {"kind": "scripted-no-model", "provider_requests": 0}
    else:
        from minisweagent.models.litellm_model import LitellmModel

        model_name = os.getenv("MODEL_NAME", "")
        if not model_name or model_name == "provider/model-name":
            raise RuntimeError("请在本项目 .env 中填写 MODEL_NAME 和对应 provider 的密钥。")
        profile = RepairModelProfile.from_env()
        model_kwargs = profile.request_kwargs(model_name)
        profile_record = {
            "kind": "repair-model-profile", "model_name": model_name,
            **profile.model_dump(), "timeout": 60, "max_retries": 0,
            "budget_note": "Thinking and non-thinking defaults have different token budgets; compare profiles explicitly.",
        }
        model = LitellmModel(
            model_name=model_name, cost_tracking="ignore_errors", model_kwargs=model_kwargs,
        )
    (output / "repair-model-profile.json").write_text(
        json.dumps(profile_record, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    trajectory = output / "trajectory.json"
    env = None
    cleanup_events = []

    def submission_check():
        removed = cleanup_bytecode_cache(original, workspace)
        if removed:
            cleanup_events.append({"stage": "pre_submit", "removed_paths": removed})
        return inspect_candidate(original, workspace, case.allowed_files)[1]

    try:
        from coding_agent.self_tests import SELF_TEST_COMMAND, configure_self_tests

        environment = {"PYTHONDONTWRITEBYTECODE": "1"}
        runtime_mounts = []
        if python_path:
            environment["PATH"] = python_path
            environment["PYTEST_ADDOPTS"] = "-p no:cacheprovider"
            environment["XDG_CACHE_HOME"] = "/tmp/cache"
        if image_source_path:
            from coding_agent.native_runtime import configure_native_runtime

            runtime_env, runtime_mounts = configure_native_runtime(
                original, output, workspace=repository_path, image_source=image_source_path,
                image=image,
            )
            environment.update(runtime_env)
        self_test_env, self_test_mounts = configure_self_tests(output, workspace=repository_path)
        environment.update(self_test_env)
        environment.setdefault("PYTHONPATH", ":".join([
            repository_path, f"{repository_path}/src", f"{repository_path}/lib",
        ]))
        env = CheckedDockerEnvironment(
            submission_check=submission_check,
            image=image, cwd=repository_path, timeout=20, container_timeout="10m",
            env=environment,
            run_args=["--rm", "--entrypoint=", *container_limits(), *runtime_mounts, *self_test_mounts,
                      "--volume", f"{workspace}:{repository_path}:rw"],
        )
        agent = BudgetedRepairAgent(
            model=model, env=env,
            system_template=(
                f"你负责修复 {repository_path} 中的 Python 代码问题。请使用终端工具。"
                f"修改范围：{allowed_files_context(case.allowed_files)}。"
                "用终端的 ls、find 定位文件，用 sed 按段读源码，避免反复输出完整文件。"
                "优先修改计划中的目标文件，未获允许的测试文件只能参考，程序会核对实际修改范围。"
                "计划是建议，不是已验证的答案；先核对真实代码和失败证据，必要时纠正计划。"
                "返修时优先解决反馈中的实际断言/异常，不要重复上一轮无效方案。"
                f"{TEST_ENVIRONMENT_CONTEXT}"
                "优先运行与缺陷直接相关的小测试，避免整套测试耗尽时间。"
                f"pytest自测使用 {SELF_TEST_COMMAND} 测试路径::测试名 -- -q。"
                "该命令从独立目录执行，读取当前候选源码，保存日志和图片；每次最多15秒。"
                "不要在/workspace直接运行pytest生成图片、报告或缓存；超时应缩小测试范围。"
                "自测结果仅供修复参考，最终以程序独立验收为准。"
                "本轮最多15次模型决策，请控制读取和自测次数，为提交预留一次调用。"
                "完成后必须单独调用终端，command只写 echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT。"
                "这次调用不要拼接其他命令，不要在标记之前输出测试结果。"
                "自然语言回复不能完成提交；每次操作都必须通过终端工具。"
                "提交前程序会检查完整补丁和修改范围；空补丁或越界修改会被拒绝。"
                "临时自测文件放在/tmp；不要修改未获允许的文档或测试文件。"
                + ("镜像原始源码/testbed保持只读，已有编译依赖可用于/workspace源码自测。"
                   "优先直接导入与运行小测试，不要重装或重新编译依赖。"
                   if image_source_path else "")
                + REQUIREMENT_GROUNDING
            ),
            step_limit=15, cost_limit=2.0,
            wall_time_limit_seconds=300, output_path=trajectory,
        )
        agent_exit = agent.run(task)
    finally:
        if env is not None:
            (output / "submission-checks.json").write_text(
                json.dumps(env.submission_checks, ensure_ascii=False, indent=2), encoding="utf-8",
            )
        if env is not None and env.container_id:
            subprocess.run(
                ["docker", "rm", "-f", env.container_id],
                capture_output=True, timeout=15, check=False,
            )
            env.container_id = None
    removed = cleanup_bytecode_cache(original, workspace)
    if removed:
        cleanup_events.append({"stage": "post_repair", "removed_paths": removed})
    (output / "generated-artifacts.json").write_text(
        json.dumps(cleanup_events, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    # Recompute after removing generated cache, so it never enters an exported patch.
    patch, _ = collect_patch(before, workspace, case.allowed_files)
    _, check = inspect_candidate(original, workspace, case.allowed_files)
    (output / "patch.diff").write_text(patch, encoding="utf-8")
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    for message in agent.messages:
        reported = message.get("extra", {}).get("response", {}).get("usage", {}) or {}
        for key in usage:
            usage[key] += reported.get(key) or 0
    return RepairResult(
        workspace=workspace, trajectory_path=trajectory, agent_exit=agent_exit,
        agent_calls=agent.n_calls, token_usage=TokenUsage(**usage), patch=patch,
        estimated_cost_usd=agent.cost if scripted or agent.cost > 0 else None,
        scope_violations=check.scope_violations, candidate_check=check,
    )
