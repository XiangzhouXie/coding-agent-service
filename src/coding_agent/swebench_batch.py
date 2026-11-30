"""Run a frozen SWE-bench selection through the project's six-node workflow."""

import argparse
import csv
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import time
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

from coding_agent.baseline import ROOT, save_json
from coding_agent.read_only_agent import TRACE_DIRECTORY
from coding_agent.repair import collect_patch, run_repair, snapshot_files
from coding_agent.schemas import AcceptanceReport, CaseSpec, TestResult
from coding_agent.task_input import build_swebench_task, lock_input_protocol, task_input_record
from coding_agent.workflow import run_workflow


def docker_command(arguments, *, timeout=600):
    result = subprocess.run(
        ["docker", *arguments], capture_output=True, timeout=timeout, check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[-2500:])
    return result.stdout


def evaluation_environment(instance_id):
    """Use the validated HTTPS fixture and CA store for this legacy Requests task."""
    if instance_id == "psf__requests-1963":
        return (
            ["--network=bridge", "--env", "HTTPBIN_URL=https://httpbin.org/",
             "--env", "REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt"],
            "cp /etc/ssl/certs/ca-certificates.crt requests/cacert.pem && ",
        )
    return ["--network=none"], ""


class OfficialAcceptance:
    """Apply the candidate to a fresh official image and use upstream grading."""

    def __init__(self, row, directory, source):
        from swebench.harness.utils import make_test_spec

        self.row = row
        self.directory = directory / f"evaluation-{uuid4().hex[:8]}"
        self.source = source
        self.spec = make_test_spec(row)
        self.calls = 0

    def __call__(self, image, workspace, case):
        original, invalid = snapshot_files(self.source)
        patch, violations = collect_patch(original, workspace, case.allowed_files)
        if invalid or violations:
            return TestResult(expected_checks=case.expected_checks, error="invalid_candidate")
        return self.evaluate_patch(image, patch, case)

    def evaluate_patch(self, image, patch, case):
        """Grade a patch in the official image; reference patches stay outside agent workspaces."""
        from swebench.harness.grading import get_eval_report

        self.calls += 1
        directory = self.directory / "acceptance" / f"{self.calls:02d}"
        directory.mkdir(parents=True)
        (directory / "candidate.diff").write_text(patch, encoding="utf-8")
        # The preinstalled image supplies dependencies. Avoid downloading build tools.
        script = self.spec.eval_script.replace(
            "python -m pip install -e .",
            "python -m pip install --no-build-isolation --no-deps -e .",
        )
        (directory / "eval.sh").write_text(script, encoding="utf-8")
        apply = "git apply /evaluation/candidate.diff && " if patch else ""
        network_options, environment_setup = evaluation_environment(self.row["instance_id"])
        name = f"coding-swebench-{uuid4().hex[:12]}"
        command = [
            "docker", "run", "--rm", "--platform", "linux/amd64", "--name", name,
            *network_options, "--memory=3g", "--cpus=2", "--pids-limit=256",
            "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--volume", f"{directory}:/evaluation:ro", image,
            "bash", "-c", f"cd /testbed && {environment_setup}{apply}bash /evaluation/eval.sh",
        ]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=600, check=False)
        except subprocess.TimeoutExpired:
            return TestResult(expected_checks=case.expected_checks, timed_out=True, error="timeout")
        finally:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=20, check=False)
        log = directory / "test_output.txt"
        log.write_text(result.stdout + "\n" + result.stderr, encoding="utf-8")
        prediction = {
            "instance_id": self.row["instance_id"],
            "model_name_or_path": "coding-agent-service",
            "model_patch": patch or "# baseline\n",
        }
        report = get_eval_report(self.spec, prediction, log, include_tests_status=True)
        save_json(directory / "official-report.json", report)
        details = report[self.row["instance_id"]]
        if details.get("infra_failure") or "tests_status" not in details:
            return TestResult(
                expected_checks=case.expected_checks, error="official_evaluation_unavailable",
                stdout=result.stdout, stderr=result.stderr, command=command,
                returncode=result.returncode,
            )
        failures = [
            {"check": test, "group": group, "actual": "failed_or_missing"}
            for group in ("FAIL_TO_PASS", "PASS_TO_PASS")
            for test in details["tests_status"][group]["failure"]
        ]
        passed = sum(
            len(details["tests_status"][group]["success"])
            for group in ("FAIL_TO_PASS", "PASS_TO_PASS")
        )
        if passed + len(failures) != case.expected_checks:
            return TestResult(expected_checks=case.expected_checks, error="unexpected_check_count")
        return TestResult(
            expected_checks=case.expected_checks,
            returncode=1 if failures else 0,
            report=AcceptanceReport(passed=passed, total=case.expected_checks, failures=failures),
            stdout=result.stdout, stderr=result.stderr, command=command,
        )


def prepare_case(row, directory, *, include_hints=False):
    task = build_swebench_task(row, include_hints=include_hints)
    input_record = task_input_record(row, task, include_hints=include_hints)
    metadata_path = directory / "task-metadata.json"
    if metadata_path.exists():
        previous = json.loads(metadata_path.read_text())
        previous_input = previous.get("task_input")
        if ((previous_input is not None and previous_input != input_record)
                or (previous_input is None and include_hints)):
            raise RuntimeError("本题输入信息已改变；请使用新的任务目录，不覆盖已有实验。")
    source = directory / "source"
    if not (source.exists() and (directory / "task-metadata.json").exists()):
        archive = docker_command([
            "run", "--rm", "--platform", "linux/amd64", "--network=none",
            "--memory=1g", "--cap-drop=ALL", row["image"],
            "git", "-C", "/testbed", "archive", row["base_commit"],
        ])
        staging = directory / f"source-staging-{uuid4().hex[:8]}"
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(staging, filter="data")
        if source.exists():
            source.rename(directory / f"source-interrupted-{uuid4().hex[:8]}")
        staging.rename(source)
    materialize_source_links(source, directory / "source-links.json")
    files = tuple(
        path.relative_to(source).as_posix()
        for path in sorted(source.rglob("*.py"))
        if path.is_file() and not path.is_symlink()
        and "tests" not in path.relative_to(source).parts
        and not path.name.startswith("test_")
    )
    if not files:
        raise RuntimeError("没有找到可修改的 Python 源码文件。")
    labels = [row[key] for key in ("FAIL_TO_PASS", "PASS_TO_PASS")]
    total = sum(len(json.loads(value) if isinstance(value, str) else value) for value in labels)
    # Explicitly selected issue inputs only; reference/test patches stay in the driver.
    case = CaseSpec(
        case_id=row["instance_id"], source_dir=source, task=task, allowed_files=files,
        acceptance_script=directory / "task-metadata.json", expected_checks=total,
        synthetic=False,
    )
    save_json(case.acceptance_script, {
        "instance_id": row["instance_id"], "repo": row["repo"],
        "base_commit": row["base_commit"], "image": row["image"],
        "task_input": input_record,
    })
    return case


def materialize_source_links(source, report_path):
    """Represent internal regular-file links as read-only-source file contents."""
    root = source.resolve(strict=True)
    links = []
    for path in sorted(root.rglob("*")):
        if not path.is_symlink():
            continue
        target = path.resolve(strict=True)
        if not target.is_relative_to(root) or not target.is_file():
            raise RuntimeError(f"不支持的源码链接：{path.relative_to(root)}")
        content = target.read_bytes()
        links.append({
            "path": path.relative_to(root).as_posix(), "target": str(path.readlink()),
            "sha256": hashlib.sha256(content).hexdigest(),
        })
        replacement = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        replacement.write_bytes(content)
        replacement.replace(path)
    if links:
        save_json(report_path, {"materialized_internal_file_links": links})


def repair_in_testbed(*args, **kwargs):
    return run_repair(
        *args, **kwargs, repository_path="/workspace", image_source_path="/testbed",
        python_path="/opt/miniconda3/envs/testbed/bin:/opt/miniconda3/bin:/usr/local/bin:/usr/bin:/bin",
    )


def write_reports(root, rows, results):
    report = {
        "kind": "swebench-lite-selected-multi-agent",
        "run_status": "finished" if len(results) == len(rows) else "running",
        "selected": len(rows), "finished": len(results),
        "accepted": sum(bool(result.get("accepted")) for result in results),
        "results": results,
        "protocol": {
            "task_input": json.loads((root / "task-input-protocol.json").read_text())["mode"],
            "grading": "swebench 5.0.2 official test script, log parser and F2P/P2P grading",
            "setup_override": "editable pip install uses --no-build-isolation --no-deps",
            "reference_gate": "official fix must pass before any agent calls for each task",
            "network_fixture": "psf__requests-1963 grading uses bridge, HTTPS HTTPBIN and system CA bundle; repair is offline",
            "feedback": "official failure labels are fed back within at most three repair rounds",
            "scope": "all non-test Python source paths; no gold patch file-location hints",
            "source_view": "internal regular-file symlinks materialized; official grading uses original image",
            "usage": "repair agent tokens only; planner/verifier token accounting not implemented",
            "comparison": "multi-agent only; this run does not measure single-agent improvement",
        },
    }
    save_json(root / "report.json", report)
    manifest_path = root / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest.pop("model_runs_started", None)
    manifest.pop("blocker", None)
    manifest["tasks_finished"] = len(results)
    manifest["status"] = "pilot_finished" if len(rows) < manifest["count"] else (
        "finished" if len(results) == len(rows) else "running"
    )
    save_json(manifest_path, manifest)
    with (root / "results.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=[
            "instance_id", "accepted", "verdict", "attempts", "elapsed_seconds", "failure_reason",
        ])
        writer.writeheader()
        writer.writerows(results)


def main():
    parser = argparse.ArgumentParser(description="Run the frozen SWE-bench Lite selection")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--limit", type=int, help="任务上限；默认遵循 run-control.json，否则为50")
    parser.add_argument("--retry-errors", action="store_true", help="重新运行模型接口错误，保留上次结果")
    parser.add_argument("--include-hints", action="store_true",
                        help="显式加入数据集 hints_text；改变输入条件，须使用独立评测目录")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    limit = args.limit
    if limit is None:
        control = root / "run-control.json"
        limit = json.loads(control.read_text()).get("requested_limit", 50) if control.exists() else 50
    if type(limit) is not int or limit < 1:
        parser.error("任务上限必须为正整数")
    lock_input_protocol(root, include_hints=args.include_hints)
    selection = json.loads((root / "selected-instances.json").read_text())
    manifest_path = root / "manifest.json"
    if not manifest_path.exists():
        save_json(manifest_path, {
            "count": len(selection), "status": "ready", "tasks_finished": 0,
            "instance_ids": [row["instance_id"] for row in selection],
        })
    rows = selection[:limit]
    load_dotenv(ROOT / ".env", override=False)
    if not os.getenv("MODEL_NAME"):
        raise RuntimeError("请先配置 MODEL_NAME。")
    results = []
    for index, row in enumerate(rows, 1):
        directory = root / "tasks" / row["instance_id"]
        directory.mkdir(parents=True, exist_ok=True)
        saved = directory / "result.json"
        if saved.exists():
            previous = json.loads(saved.read_text())
            reason = str(previous.get("failure_reason", ""))
            if args.retry_errors and any(word in reason for word in ("APIError", "余额不足", "模型调用失败")):
                saved.rename(directory / f"previous-result-{uuid4().hex[:8]}.json")
            else:
                results.append(previous)
                write_reports(root, rows, results)
                continue
        started = time.monotonic()
        print(f"[{index}/{len(rows)}] {row['instance_id']} 开始", flush=True)
        existing = subprocess.run(
            ["docker", "image", "inspect", row["image"]], capture_output=True, check=False,
        ).returncode == 0
        try:
            if not existing:
                if shutil.disk_usage(root).free < 8 * 1024**3:
                    raise RuntimeError("可用磁盘不足 8GB，无法安全准备下一题镜像。")
                docker_command(["pull", "--platform", "linux/amd64", row["image"]], timeout=900)
            case = prepare_case(row, directory, include_hints=args.include_hints)
            acceptance = OfficialAcceptance(row, directory, case.source_dir)
            reference = acceptance.evaluate_patch(row["image"], row["patch"], case)
            save_json(acceptance.directory / "reference-validation.json", reference)
            if not reference.accepted:
                raise RuntimeError(
                    "官方修复对照未通过，验收环境尚未验证，停止该题模型调用。"
                    f"详情见 {acceptance.directory / 'reference-validation.json'}"
                )
            run_dir = directory / f"run-{uuid4().hex[:8]}"
            trace_token = TRACE_DIRECTORY.set(directory / "traces")
            try:
                _, summary = run_workflow(
                    row["image"], case=case, run_dir=run_dir,
                    test_runner=acceptance, repair_runner=repair_in_testbed,
                )
            finally:
                TRACE_DIRECTORY.reset(trace_token)
            result = {key: summary[key] for key in (
                "accepted", "verdict", "attempts", "failure_reason",
            )}
        # A failed task is recorded so it cannot disappear from the evaluation denominator.
        except Exception as exc:  # noqa: BLE001
            result = {
                "accepted": False, "verdict": "inconclusive", "attempts": 0,
                "failure_reason": f"{type(exc).__name__}: {exc}",
            }
        finally:
            if not existing:
                subprocess.run(
                    ["docker", "image", "rm", row["image"]], capture_output=True, check=False,
                )
        result.update(instance_id=row["instance_id"], elapsed_seconds=round(time.monotonic()-started, 2))
        save_json(saved, result)
        results.append(result)
        write_reports(root, rows, results)
        print(f"[{index}/{len(rows)}] {row['instance_id']} {result['verdict']}", flush=True)
        if "余额不足" in str(result.get("failure_reason", "")):
            manifest = json.loads((root / "manifest.json").read_text())
            manifest["status"] = "blocked_model_balance"
            manifest["blocker"] = "DeepSeek API returned Insufficient Balance"
            save_json(root / "manifest.json", manifest)
            report = json.loads((root / "report.json").read_text())
            report.update(run_status="blocked_model_balance", incomplete=True)
            save_json(root / "report.json", report)
            print("模型接口余额不足，已保存进度。补充余额后使用 --retry-errors 恢复。", flush=True)
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
