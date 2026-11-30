"""Execute one persisted task in a child process; HTTP never runs the agent loop."""

import argparse
import json
import logging
import os
from pathlib import Path

from coding_agent.baseline import ROOT
from coding_agent.read_only_agent import TRACE_DIRECTORY
from coding_agent.repair import run_repair
from coding_agent.schemas import RepairPlan, VerificationResult
from coding_agent.task_registry import registered_case
from coding_agent.task_store import TaskStore
from coding_agent.workflow import run_workflow

logger = logging.getLogger(__name__)


def smoke_plan(case, before, **kwargs):
    return RepairPlan(target_files=list(case.allowed_files),
                      steps=["固定动作演示：使用 parse_qs 并保留空值。"],
                      checks=["由独立程序验收五项练习检查。"])


def smoke_repair(*args, **kwargs):
    return run_repair(*args, scripted=True, **kwargs)


def smoke_verification(case, repair, after, **kwargs):
    # This is explicitly a deterministic stand-in, never described as model review.
    if (after.accepted and repair.patch and not repair.scope_violations
            and repair.agent_exit.get("exit_status") == "Submitted"):
        return VerificationResult(verdict="approved", summary="固定动作演示验收通过；未调用审查模型。",
                                  evidence=["独立程序验收通过。"])
    return VerificationResult(verdict="revise", summary="固定动作演示验收未通过。")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def collect_usage(run_dir: Path, trace_dir: Path, mode: str) -> dict:
    usage = {key: 0 for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
    replies, missing = 0, False
    if mode == "model":
        records = []
        for path in trace_dir.glob("*.json"):
            records.extend(step.get("usage") for step in read_json(path))
        for path in run_dir.glob("attempts/*/trajectory.json"):
            trajectory = read_json(path)
            records.extend(m["extra"]["response"].get("usage")
                           for m in trajectory.get("messages", [])
                           if m.get("role") == "assistant" and "response" in m.get("extra", {}))
        for record in records:
            if not record:
                missing = True
                continue
            replies += 1
            for key in usage:
                usage[key] += record.get(key, 0) or 0
    return {**usage, "recorded_responses": replies, "missing_recorded_usage": missing,
            "note": "仅统计已保存的模型响应；接口异常时用量可能不完整，不代表账单。"}


def build_result(task: dict, run_dir: Path, trace_dir: Path, summary: dict) -> dict:
    after = read_json(run_dir / "after.json")
    tests = None
    if after:
        tests = {key: after.get(key) for key in ("returncode", "timed_out", "error", "report")}
    return {
        "accepted": summary.get("accepted", False),
        "summary": {key: summary.get(key) for key in
                    ("case", "accepted", "verdict", "attempts", "failure_reason", "delivery_status")},
        "patch": (run_dir / "patch.diff").read_text() if (run_dir / "patch.diff").is_file() else "",
        "tests": tests, "verification": read_json(run_dir / "verification.json"),
        "usage": collect_usage(run_dir, trace_dir, task["mode"]),
    }


def execute_task(store: TaskStore, task_id: str):
    task = store.get(task_id)
    if task is None or task["status"] != "running":
        raise RuntimeError("Task was not claimed by the queue worker")
    if task["mode"] == "model":
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env", override=False)
    # This identifies only this job's containers for timeout/shutdown cleanup.
    os.environ["CODING_AGENT_TASK_ID"] = task_id
    os.environ.setdefault("MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT", "1")
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    directory = store.directory(task_id)
    directory.mkdir(parents=True, exist_ok=True)
    run_dir, trace_dir = directory / "run", directory / "traces"
    token = TRACE_DIRECTORY.set(trace_dir)

    def progress(event):
        if store.get(task_id)["status"] != "running":
            raise KeyboardInterrupt
        store.progress(task_id, **event)

    try:
        case = registered_case(task["case_id"])
        options = {}
        if task["mode"] == "smoke":
            if case.case_id != "synthetic-query-parser":
                raise RuntimeError("Smoke mode only supports the registered query-parser practice")
            options = {"planning_runner": smoke_plan, "repair_runner": smoke_repair,
                       "verification_runner": smoke_verification}
        _, summary = run_workflow(
            task["image"], case=case, run_dir=run_dir,
            on_event=progress, **options,
        )
        result = build_result(task, run_dir, trace_dir, summary)
        status = ("succeeded" if summary["accepted"] else
                  "review_pending" if summary["delivery_status"] == "review_pending" else "failed")
        store.finish(task_id, status, result=result,
                     error_code="workflow_not_accepted" if status == "failed" else None,
                     error_message=summary.get("failure_reason"))
    except KeyboardInterrupt:
        store.finish(task_id, "interrupted", error_code="service_stopped",
                     error_message="服务停止，当前任务已中断；未自动重跑。")
    except Exception as exc:
        logger.exception("Task execution failed")
        store.finish(task_id, "failed", error_code="execution_error",
                     error_message=f"任务执行异常（{type(exc).__name__}），详情已保存在本地 worker.log。")
    finally:
        TRACE_DIRECTORY.reset(token)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--task-id", required=True)
    args = parser.parse_args()
    execute_task(TaskStore(args.data_dir), args.task_id)


if __name__ == "__main__":
    main()
