"""Run one repair and acceptance, optionally with a saved plan."""

import importlib.metadata
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel

from coding_agent.execution import resolve_image, run_tests
from coding_agent.repair import run_repair
from coding_agent.schemas import CaseSpec, RepairPlan, TestResult
from coding_agent.state import WorkflowState

ROOT = Path(__file__).resolve().parents[2]
CASE = ROOT / "cases" / "query_parser"


def load_case(path: Path) -> CaseSpec:
    """Load a CaseSpec JSON, resolving paths relative to the configuration file."""
    path = path.resolve(strict=True)
    case = CaseSpec.model_validate_json(path.read_text(encoding="utf-8"))
    return case.model_copy(update={
        "source_dir": (path.parent / case.source_dir).resolve(),
        "acceptance_script": (path.parent / case.acceptance_script).resolve(),
    })


def load_practice_case() -> CaseSpec:
    """One registered practice case; this is not arbitrary repository support yet."""
    return CaseSpec(
        case_id="synthetic-query-parser", source_dir=CASE / "repo",
        task=(CASE / "task.md").read_text(encoding="utf-8"),
        allowed_files=("querykit.py",), acceptance_script=CASE / "verify.py",
        expected_checks=5, synthetic=True,
    )


def save_json(path: Path, value: BaseModel | dict) -> None:
    payload = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def verify(image: str, repo: Path) -> dict:
    """Compatibility entry point for the original query-parser acceptance check."""
    return run_tests(image, repo, load_practice_case()).model_dump(mode="json")


def new_run_dir() -> Path:
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    return ROOT / "runs" / run_id


def prepare_run(output: Path, case: CaseSpec, image: str, *, test_runner=None) -> WorkflowState:
    if not case.source_dir.is_dir() or not case.acceptance_script.is_file():
        raise RuntimeError("案例源码或验收脚本不存在。")
    image = resolve_image(image)
    repo = output / "workspace"
    shutil.copytree(case.source_dir, repo, symlinks=True)
    # Only the newly created disposable workspace is writable by the non-root user.
    repo.chmod(0o777)
    for item in repo.rglob("*"):
        if item.is_symlink() or not (item.is_dir() or item.is_file()):
            raise RuntimeError("案例包含不支持的链接或特殊文件。")
        item.chmod(0o777 if item.is_dir() else 0o666)
    (output / "task.md").write_text(case.task, encoding="utf-8")
    save_json(output / "case.json", case)
    preflight = (test_runner or run_tests)(image, repo, case)
    save_json(output / "before.json", preflight)
    return WorkflowState(run_dir=output, case=case, workspace=repo, before=preflight, image=image)


def run_baseline(
    image: str, *, scripted: bool, case: CaseSpec | None = None,
    plan: RepairPlan | None = None,
) -> tuple[Path, dict]:
    case = case or load_practice_case()
    output = new_run_dir()
    state = prepare_run(output, case, image)
    repo = state["workspace"]
    image = state["image"]
    if not state["before"].reproduces_failure:
        raise RuntimeError(f"缺陷基线未正常复现，停止运行。诊断：{output}")

    if plan is not None:
        state["plan"] = plan
        save_json(output / "plan.json", plan)

    repair = run_repair(
        state["case"], state["workspace"], image, state["run_dir"],
        scripted=scripted, plan=state.get("plan"),
    )
    save_json(output / "repair.json", repair)
    if (repair.scope_violations or not repair.patch
            or repair.agent_exit.get("exit_status") != "Submitted"):
        after = TestResult(expected_checks=case.expected_checks, error="invalid_candidate")
    else:
        after = run_tests(image, repo, case)
    save_json(output / "after.json", after)
    submitted = repair.agent_exit.get("exit_status") == "Submitted"
    kind = "single-agent-practice-task"
    if scripted:
        kind = "scripted-plumbing-test"
    elif plan is not None:
        kind = "planned-repair-practice-task"
    summary = {
        "kind": kind,
        "case": case.case_id, "mini_swe_agent": importlib.metadata.version("mini-swe-agent"),
        "image_id": image, "agent_exit": repair.agent_exit,
        "agent_calls": repair.agent_calls, "token_usage": repair.token_usage.model_dump(),
        "estimated_cost_usd": repair.estimated_cost_usd,
        "cost_note": "Provider pricing may be unavailable; this is not a hard billing limit.",
        "accepted": bool(submitted and after.accepted and repair.patch
                         and not repair.scope_violations),
        "extra_files": repair.scope_violations,
        "scope_violations": repair.scope_violations,
        "limitation": "练习题的验收，不代表真实仓库修复能力或完整安全隔离。",
    }
    save_json(output / "summary.json", summary)
    return output, summary
