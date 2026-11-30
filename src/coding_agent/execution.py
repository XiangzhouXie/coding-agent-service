"""Docker execution and independent acceptance; no LLM calls."""

import json
import os
import re
import subprocess
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from coding_agent.schemas import AcceptanceReport, CaseSpec, TestResult


def resolve_image(image: str) -> str:
    result = subprocess.run(
        ["docker", "image", "inspect", image, "--format", "{{.Id}}"],
        capture_output=True, text=True, timeout=10, check=False,
    )
    if result.returncode or not result.stdout.strip():
        raise RuntimeError("Docker 不可用或镜像不存在；请先准备一个包含 Python 和 bash 的镜像。")
    return result.stdout.strip()


def container_limits() -> list[str]:
    arguments = [
        "--network=none", "--read-only", "--cpus=1", "--memory=512m",
        "--pids-limit=64", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--user=65534:65534", "--tmpfs=/tmp:rw,nosuid,size=64m",
    ]
    task_id = os.environ.get("CODING_AGENT_TASK_ID")
    if task_id:
        if not re.fullmatch(r"tsk_[0-9a-f]{32}", task_id):
            raise ValueError("Invalid container task owner")
        arguments.extend(["--label", f"coding-agent.task-id={task_id}"])
    return arguments


def grade_report(
    *, returncode: int, stdout: str, stderr: str, expected_checks: int,
    command: list[str] | None = None,
) -> TestResult:
    """Reject missing/malformed reports, even when the process exits with zero."""
    report = None
    error = None
    try:
        report = AcceptanceReport.model_validate(json.loads(stdout))
    except (ValueError, ValidationError):
        error = "invalid_report"
    if report is not None and report.total != expected_checks:
        error = "unexpected_check_count"
    return TestResult(
        command=command or [], expected_checks=expected_checks, returncode=returncode,
        report=report, stdout=stdout, stderr=stderr, error=error,
    )


def _text(value: str | bytes | None) -> str:
    return value.decode(errors="replace") if isinstance(value, bytes) else value or ""


def run_tests(image: str, repo: Path, case: CaseSpec, *, timeout: int = 30) -> TestResult:
    """Run trusted checks in a fresh container with read-only mounts."""
    name = f"coding-verify-{uuid4().hex[:12]}"
    command = [
        "docker", "run", "--rm", "--name", name, *container_limits(),
        "--volume", f"{repo}:/repo:ro",
        "--volume", f"{case.acceptance_script}:/checks/verify.py:ro",
        "--entrypoint", "python", image, "-B", "/checks/verify.py", "/repo",
    ]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, check=False,
        )
        return grade_report(
            command=command, returncode=result.returncode, stdout=result.stdout,
            stderr=result.stderr, expected_checks=case.expected_checks,
        )
    except subprocess.TimeoutExpired as exc:
        return TestResult(
            command=command, expected_checks=case.expected_checks,
            stdout=_text(exc.stdout), stderr=_text(exc.stderr),
            timed_out=True, error="timeout",
        )
    finally:
        # A client timeout must also stop the container it started.
        subprocess.run(
            ["docker", "rm", "-f", name], capture_output=True, timeout=10, check=False,
        )
