"""The six-node LangGraph workflow for one known defect."""

import os
import subprocess
from pathlib import Path
from typing import Literal

from langgraph.graph import END, START, StateGraph
from openai import OpenAIError

from coding_agent.baseline import load_practice_case, new_run_dir, prepare_run, save_json
from coding_agent.candidate import cleanup_bytecode_cache, inspect_candidate, restore_scope_changes
from coding_agent.checkpoints import save_test_passed_candidate
from coding_agent.execution import run_tests
from coding_agent.feedback import build_repair_feedback
from coding_agent.planning import run_planning
from coding_agent.recovery import execution_recovery_notes
from coding_agent.repair import run_repair, snapshot_files
from coding_agent.schemas import CaseSpec, TestResult
from coding_agent.state import WorkflowState
from coding_agent.verification import run_verification

MAX_REPAIR_ATTEMPTS = 3


def attempt_dir(state: WorkflowState, attempt: int) -> Path:
    return state["run_dir"] / "attempts" / f"{attempt:02d}"


def build_workflow(image: str, model_name: str, *, test_runner=None, repair_runner=None,
                   planning_runner=None, verification_runner=None, on_event=None):
    def prepare(state: WorkflowState) -> dict:
        try:
            prepared = prepare_run(
                state["run_dir"], state["case"], image, test_runner=test_runner,
            )
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            return {"error": f"准备任务失败：{exc}"}
        if not prepared["before"].reproduces_failure:
            prepared["error"] = "基线测试未正常复现缺陷。"
        return prepared

    def plan(state: WorkflowState) -> dict:
        try:
            result = (planning_runner or run_planning)(
                state["case"], state["before"], model_name=model_name,
            )
        except (RuntimeError, OSError) as exc:
            return {"error": f"生成修复计划失败：{exc}"}
        save_json(state["run_dir"] / "plan.json", result)
        return {"plan": result}

    def repair(state: WorkflowState) -> dict:
        attempt = state.get("attempt", 0) + 1
        round_dir = attempt_dir(state, attempt)
        round_dir.mkdir(parents=True)
        case = state["case"]
        workspace = state["workspace"]
        try:
            original, invalid = snapshot_files(case.source_dir)
            if invalid:
                raise RuntimeError("原始代码目录包含不支持的文件。")
            result = (repair_runner or run_repair)(
                case, workspace, state["image"], round_dir,
                plan=state["plan"], feedback=state.get("feedback"),
            )
            removed = cleanup_bytecode_cache(original, workspace)
            if removed:
                save_json(round_dir / "generated-artifacts-workflow.json", {"removed_paths": removed})
            # run_repair 记录本轮增量，验收和交付需要相对原始代码的完整补丁。
            patch, check = inspect_candidate(original, workspace, case.allowed_files)
        except OpenAIError as exc:
            if "insufficient balance" in str(exc).lower():
                return {"attempt": attempt, "error": "修复模型调用失败：模型接口余额不足。"}
            return {"attempt": attempt, "error": f"修复模型调用失败（{type(exc).__name__}）。"}
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            return {"attempt": attempt, "error": f"执行修复失败：{exc}"}

        result = result.model_copy(update={
            "patch": patch,
            "scope_violations": check.scope_violations, "candidate_check": check,
        })
        (round_dir / "patch.diff").write_text(patch, encoding="utf-8")
        save_json(round_dir / "repair.json", result)
        save_json(round_dir / "candidate-check.json", check)
        return {"attempt": attempt, "repair": result}

    def verify(state: WorkflowState) -> dict:
        case = state["case"]
        repair_result = state["repair"]
        round_dir = attempt_dir(state, state["attempt"])
        passed_candidates = list(state.get("passed_candidates", []))
        try:
            if (repair_result.scope_violations or not repair_result.patch
                    or repair_result.agent_exit.get("exit_status") != "Submitted"):
                after = TestResult(expected_checks=case.expected_checks, error="invalid_candidate")
            else:
                after = (test_runner or run_tests)(state["image"], state["workspace"], case)
            save_json(round_dir / "after.json", after)
            if after.accepted:
                passed_candidates.append(save_test_passed_candidate(
                    case, repair_result, after, state["run_dir"], state["attempt"],
                ))
            result = (verification_runner or run_verification)(
                case, repair_result, after, model_name=model_name,
                diagnose_failures=state["attempt"] < MAX_REPAIR_ATTEMPTS,
            )
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            return {"error": f"执行验收失败：{exc}", "passed_candidates": passed_candidates}
        save_json(round_dir / "verification.json", result)
        return {"after": after, "verification": result, "passed_candidates": passed_candidates}

    def feedback(state: WorkflowState) -> dict:
        repair_result = state["repair"]
        extra_notes = []
        try:
            if repair_result.scope_violations and execution_recovery_notes(repair_result):
                original, invalid = snapshot_files(state["case"].source_dir)
                if invalid:
                    raise RuntimeError("原始源码包含不支持的文件。")
                restored = restore_scope_changes(
                    original, state["workspace"], state["case"].allowed_files,
                    repair_result.scope_violations,
                )
                save_json(attempt_dir(state, state["attempt"]) / "scope-restoration.json", {
                    "restored_paths": restored, "source": str(state["case"].source_dir),
                    "allowed_code_edits_preserved": True,
                })
                extra_notes.append("程序已从原始源码恢复越界文件：" + ", ".join(restored)
                                   + "；允许的源码改动已保留，请核对后重新提交。")
            result = build_repair_feedback(
                state["after"], state["verification"], workspace=state["workspace"],
                attempt=state["attempt"], previous=state.get("feedback"), repair=repair_result,
                extra_execution_notes=extra_notes,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            return {"error": f"准备返修失败：{exc}"}
        save_json(attempt_dir(state, state["attempt"]) / "feedback.json", result)
        return {"feedback": result}

    def finalize(state: WorkflowState) -> dict:
        run_dir = state["run_dir"]
        run_dir.mkdir(parents=True, exist_ok=True)
        error = state.get("error")
        attempt = state.get("attempt", 0)
        # 中途失败时，State 可能还保留上轮结果。只交付本轮完整验收的候选。
        review = state.get("verification") if error is None else None
        accepted = review is not None and review.verdict == "approved" and state["after"].accepted
        reason = error
        if review is not None and not accepted:
            reason = review.summary
            if (attempt >= MAX_REPAIR_ATTEMPTS
                    and (review.verdict == "revise" or execution_recovery_notes(state["repair"]))):
                reason = f"达到 {MAX_REPAIR_ATTEMPTS} 轮修复上限。{reason}"
        if review is not None:
            repair_result = state["repair"]
            (run_dir / "patch.diff").write_text(repair_result.patch, encoding="utf-8")
            save_json(run_dir / "repair.json", repair_result)
            save_json(run_dir / "after.json", state["after"])
            save_json(run_dir / "verification.json", review)
        summary = {
            "kind": "langgraph-workflow",
            "case": state["case"].case_id,
            "accepted": accepted,
            "verdict": review.verdict if review else "inconclusive",
            "attempts": attempt,
            "failure_reason": reason,
            "delivery_status": ("approved" if accepted else "error" if error else
                                "review_pending" if review is not None and state["after"].accepted
                                else "not_accepted"),
            "passed_candidates": state.get("passed_candidates", []),
        }
        save_json(run_dir / "summary.json", summary)
        return {"summary": summary}

    def next_if_ready(state: WorkflowState) -> Literal["continue", "stop"]:
        return "stop" if state.get("error") else "continue"

    def after_verify(state: WorkflowState) -> Literal["feedback", "finalize"]:
        repair_result = state["repair"]
        if state.get("error") or state["attempt"] >= MAX_REPAIR_ATTEMPTS:
            return "finalize"
        if repair_result.candidate_check and repair_result.candidate_check.unsafe_paths:
            return "finalize"
        if execution_recovery_notes(repair_result):
            return "feedback"
        if (state["verification"].verdict == "revise" and not repair_result.scope_violations
                and repair_result.agent_exit.get("exit_status") == "Submitted"):
            return "feedback"
        return "finalize"

    def observed(name, function):
        def execute(state: WorkflowState) -> dict:
            attempt = state.get("attempt", 0) + (name == "repair")
            if on_event:
                on_event({"stage": name, "event": "started", "attempt": attempt})
            result = function(state)
            if on_event:
                on_event({"stage": name, "event": "finished",
                          "attempt": result.get("attempt", attempt)})
            return result
        return execute

    graph = StateGraph(WorkflowState)
    for name, function in [("prepare", prepare), ("plan", plan), ("repair", repair),
                           ("verify", verify), ("feedback", feedback), ("finalize", finalize)]:
        graph.add_node(name, observed(name, function))
    graph.add_edge(START, "prepare")
    graph.add_conditional_edges("prepare", next_if_ready, {"continue": "plan", "stop": "finalize"})
    graph.add_conditional_edges("plan", next_if_ready, {"continue": "repair", "stop": "finalize"})
    graph.add_conditional_edges("repair", next_if_ready, {"continue": "verify", "stop": "finalize"})
    graph.add_conditional_edges("verify", after_verify)
    graph.add_conditional_edges("feedback", next_if_ready, {"continue": "repair", "stop": "finalize"})
    graph.add_edge("finalize", END)
    return graph.compile()


def run_workflow(
    image: str, *, case: CaseSpec | None = None, run_dir: Path | None = None,
    test_runner=None, repair_runner=None,
    planning_runner=None, verification_runner=None, on_event=None,
) -> tuple[Path, dict]:
    run_dir = run_dir or new_run_dir()
    state = WorkflowState(run_dir=run_dir, case=case or load_practice_case())
    graph = build_workflow(
        image, model_name=os.getenv("MODEL_NAME", ""),
        test_runner=test_runner, repair_runner=repair_runner,
        planning_runner=planning_runner, verification_runner=verification_runner,
        on_event=on_event,
    )
    result = graph.invoke(state)
    return run_dir, result["summary"]
