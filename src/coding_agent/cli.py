import argparse
import importlib.metadata
import json
import os
import subprocess
import sys
from pathlib import Path

from pydantic import ValidationError

from coding_agent.baseline import ROOT, load_case, run_baseline, save_json
from coding_agent.schemas import RepairPlan, RepairResult, TestResult
from coding_agent.state import load_saved_state


def verify_saved_run(run_dir: Path) -> int:
    from coding_agent.verification import run_verification

    state = load_saved_state(run_dir)
    run_dir = state["run_dir"]
    repair = RepairResult.model_validate_json((run_dir / "repair.json").read_text(encoding="utf-8"))
    after = TestResult.model_validate_json((run_dir / "after.json").read_text(encoding="utf-8"))
    state["workspace"] = run_dir / "workspace"
    workspace = state["workspace"]
    if not workspace.is_dir() or workspace.resolve() != workspace:
        raise RuntimeError("运行目录中缺少有效的 workspace。")
    if repair.workspace.resolve() != workspace:
        raise RuntimeError("repair.json 指向的工作目录与本次运行不一致。")

    state["repair"] = repair
    state["after"] = after
    state["verification"] = run_verification(
        state["case"], state["repair"], state["after"], model_name=os.getenv("MODEL_NAME", ""),
    )
    result = state["verification"]
    result_path = run_dir / "verification.json"
    save_json(result_path, result)
    print(result.model_dump_json(indent=2))
    print(f"验证报告：{result_path}")
    return 0 if result.verdict == "approved" else 1


def plan_saved_run(run_dir: Path) -> int:
    from coding_agent.planning import run_planning

    state = load_saved_state(run_dir)
    run_dir = state["run_dir"]
    state["before"] = TestResult.model_validate_json((run_dir / "before.json").read_text(encoding="utf-8"))
    state["plan"] = run_planning(state["case"], state["before"], model_name=os.getenv("MODEL_NAME", ""))
    result_path = run_dir / "plan.json"
    save_json(result_path, state["plan"])
    print(state["plan"].model_dump_json(indent=2))
    print(f"修复计划：{result_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Coding Agent 规划、修复与独立验证")
    parser.add_argument("command", choices=["check", "smoke", "run", "verify", "plan", "workflow", "serve"])
    parser.add_argument("--image", default="coding-agent-python:3.11.14",
                        help="本地已有的、包含 Python 和 bash 的 Docker 镜像")
    parser.add_argument("--run-dir", type=Path, help="plan 或 verify 使用的已有运行目录")
    parser.add_argument("--plan", type=Path, help="run 使用的已有修复计划 JSON 文件")
    parser.add_argument("--case", type=Path, help="run 或 workflow 使用的案例配置 JSON 文件")
    parser.add_argument("--host", default="127.0.0.1", help="serve 绑定地址")
    parser.add_argument("--port", default=8001, type=int, help="serve 端口，默认8001")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "runs/service", help="serve 的任务数据目录")
    parser.add_argument("--allow-model", action="store_true", help="serve 显式允许调用付费模型；默认关闭")
    parser.add_argument("--task-timeout", type=float, default=1800, help="serve 单任务总时限，秒")
    args = parser.parse_args()
    if args.command in {"plan", "verify"} and args.run_dir is None:
        parser.error(f"{args.command} 需要 --run-dir")
    if args.plan is not None and args.command != "run":
        parser.error("--plan 只用于 run")
    if args.case is not None and args.command not in {"run", "workflow"}:
        parser.error("--case 只用于 run 或 workflow")
    if args.command == "serve":
        import uvicorn

        from coding_agent.api import ServerSettings, create_app

        settings = ServerSettings(data_dir=args.data_dir, image=args.image, allow_model=args.allow_model,
                                  task_timeout_seconds=args.task_timeout)
        uvicorn.run(create_app(settings), host=args.host, port=args.port)
        return 0
    if args.command == "check":
        print(f"Python: {sys.version.split()[0]}")
        print(f"mini-swe-agent: {importlib.metadata.version('mini-swe-agent')}")
        result = subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"],
                                capture_output=True, text=True, timeout=10, check=False)
        print(f"Docker: {result.stdout.strip() or '不可访问'}")
        return 0 if result.returncode == 0 else 1
    if args.command in {"run", "verify", "plan", "workflow"}:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env", override=False)
    try:
        case = load_case(args.case) if args.case is not None else None
        if args.command == "plan":
            return plan_saved_run(args.run_dir)
        if args.command == "verify":
            return verify_saved_run(args.run_dir)
        if args.command == "workflow":
            from coding_agent.workflow import run_workflow

            output, summary = run_workflow(args.image, case=case)
        else:
            plan = None
            if args.plan is not None:
                plan = RepairPlan.model_validate_json(args.plan.read_text(encoding="utf-8"))
            output, summary = run_baseline(
                args.image, scripted=args.command == "smoke", case=case, plan=plan,
            )
    except ValidationError:
        print("运行停止：无法解析案例配置、修复计划或已有运行的结果文件。", file=sys.stderr)
        return 1
    except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
        print(f"运行停止：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"结果目录：{output}")
    return 0 if summary["accepted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
