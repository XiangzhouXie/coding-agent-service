"""Input provenance, unchanged default tasks, and actual role handoff without model calls."""

import hashlib
import io
import json
import shutil
import sys
import tarfile

import pytest

from coding_agent import planning, swebench_batch, verification
from coding_agent.repair import build_repair_task, collect_patch, snapshot_files
from coding_agent.schemas import AcceptanceReport, RepairResult, TokenUsage
from coding_agent.schemas import TestResult as Result
from coding_agent.task_input import build_swebench_task, lock_input_protocol, task_input_record


def sample():
    return {
        "instance_id": "sample__repo-1", "base_commit": "fixed-commit", "repo": "sample/repo",
        "image": "local-image", "problem_statement": "Transform must preserve the caller's data.",
        "hints_text": "Keep metadata unchanged even when visible text matches.",
        "patch": "PRIVATE_REFERENCE_PATCH", "test_patch": "PRIVATE_TEST_PATCH",
        "FAIL_TO_PASS": ["PRIVATE_TEST_NAME"], "PASS_TO_PASS": [],
    }


@pytest.mark.parametrize("instance", ["sample__repo-1", "psf__requests-1963"])
def test_task_uses_separate_workspace_and_does_not_expose_private_or_optional_fields(instance):
    row = sample() | {"instance_id": instance}
    prior = (
        "修复以下 GitHub Issue。源码固定于 fixed-commit。\n"
        "工作目录是 /workspace，未包含 .git；镜像原始源码/testbed只读保留编译依赖。"
        "Python 环境已配置好。"
        "只修改允许的 Python 源码，保留现有行为。\n\n" + row["problem_statement"]
    )
    if instance == "psf__requests-1963":
        prior += (
            "\n本题的HTTP集成测试由独立验收环境执行。修复容器断网，"
            "请用离线单测或内存mock自测，避免重复访问外部HTTP服务。"
        )
    assert build_swebench_task(row) == prior
    assert row["hints_text"] not in prior
    for include_hints in [False, True]:
        task = build_swebench_task(row, include_hints=include_hints)
        assert all(row[key] not in task for key in ["patch", "test_patch"])
        assert row["FAIL_TO_PASS"][0] not in task


@pytest.mark.parametrize("hints", [None, "", "  ", "Keep metadata unchanged."])
def test_record_reports_actual_inclusion_and_hash_not_just_requested_flag(hints):
    row = sample() | {"hints_text": hints}
    task = build_swebench_task(row, include_hints=True)
    record = task_input_record(row, task, include_hints=True)
    assert record["mode"] == "issue_with_hints"
    assert record["hints_included"] == bool(hints and hints.strip())
    assert record["fields_used"] == ["problem_statement", *(["hints_text"] if hints and hints.strip() else [])]
    assert record["task_sha256"] == hashlib.sha256(task.encode()).hexdigest()


@pytest.mark.parametrize("initial", [False, True])
def test_protocol_is_stable_and_cannot_be_switched_in_place(tmp_path, initial):
    lock_input_protocol(tmp_path, include_hints=initial)
    before = (tmp_path / "task-input-protocol.json").read_bytes()
    lock_input_protocol(tmp_path, include_hints=initial)
    with pytest.raises(RuntimeError, match="输入协议已固定"):
        lock_input_protocol(tmp_path, include_hints=not initial)
    assert (tmp_path / "task-input-protocol.json").read_bytes() == before


def test_protocol_rejects_changes_to_enabled_hint_content(tmp_path):
    selection = tmp_path / "selected-instances.json"
    selection.write_text(json.dumps([sample()]))
    lock_input_protocol(tmp_path, include_hints=True)
    selection.write_text(json.dumps([sample() | {"hints_text": "Changed instructions"}]))
    with pytest.raises(RuntimeError, match="输入协议已固定"):
        lock_input_protocol(tmp_path, include_hints=True)


def test_existing_unrecorded_experiment_cannot_gain_hints(tmp_path):
    tasks = tmp_path / "tasks" / "previous"
    tasks.mkdir(parents=True)
    (tasks / "result.json").write_text('{"accepted":false}')
    with pytest.raises(RuntimeError, match="新评测目录"):
        lock_input_protocol(tmp_path, include_hints=True)
    assert not (tmp_path / "task-input-protocol.json").exists()
    assert (tasks / "result.json").read_text() == '{"accepted":false}'


def test_batch_rejects_mixed_inputs_before_docker_or_model_calls(monkeypatch, tmp_path):
    (tmp_path / "selected-instances.json").write_text(json.dumps([sample()]))
    lock_input_protocol(tmp_path)
    monkeypatch.setattr(sys, "argv", ["batch", "--root", str(tmp_path), "--include-hints"])

    def unexpected(*args, **kwargs):
        pytest.fail("Protocol mismatch must fail before any Docker or model operation")

    monkeypatch.setattr(swebench_batch, "docker_command", unexpected)
    monkeypatch.setattr(swebench_batch, "run_workflow", unexpected)
    with pytest.raises(RuntimeError, match="输入协议已固定"):
        swebench_batch.main()
    assert not (tmp_path / "tasks").exists()


@pytest.mark.parametrize("include_hints", [False, True])
def test_selected_input_reaches_planner_repair_and_verifier_and_is_recorded(
    monkeypatch, tmp_path, include_hints,
):
    row = sample()
    archive = io.BytesIO()
    content = b"def transform(value):\n    return value\n"
    with tarfile.open(fileobj=archive, mode="w") as bundle:
        info = tarfile.TarInfo("code.py")
        info.size = len(content)
        bundle.addfile(info, io.BytesIO(content))
    monkeypatch.setattr(swebench_batch, "docker_command", lambda *args, **kwargs: archive.getvalue())
    case = swebench_batch.prepare_case(row, tmp_path, include_hints=include_hints)
    metadata = json.loads(case.acceptance_script.read_text())
    assert metadata["task_input"]["hints_included"] is include_hints
    assert metadata["task_input"]["task_sha256"] == hashlib.sha256(case.task.encode()).hexdigest()
    captured = []

    def fake_planner(messages, **kwargs):
        captured.append(messages)
        return json.dumps({"target_files": ["code.py"], "steps": ["Inspect metadata"],
                           "checks": ["Source: task; input: matching text; expect original metadata."]})

    monkeypatch.setattr(planning, "run_read_only_agent", fake_planner)
    before = Result(expected_checks=1, returncode=1,
                    report=AcceptanceReport(passed=0, total=1, failures=[{"check": "public-check"}]))
    plan = planning.run_planning(case, before, model_name="offline/model")
    repair_task = build_repair_task(case, plan=plan)
    workspace = tmp_path / "candidate"
    shutil.copytree(case.source_dir, workspace)
    original, _ = snapshot_files(case.source_dir)
    (workspace / "code.py").write_text("def transform(value):\n    return dict(value)\n")
    patch, _ = collect_patch(original, workspace, case.allowed_files)
    repair = RepairResult(workspace=workspace, trajectory_path=tmp_path / "trajectory.json",
                          agent_exit={"exit_status": "Submitted"}, agent_calls=1,
                          token_usage=TokenUsage(), estimated_cost_usd=None, patch=patch)
    after = Result(expected_checks=1, returncode=0,
                   report=AcceptanceReport(passed=1, total=1, failures=[]))

    def fake_review(messages, **kwargs):
        captured.append(messages)
        return '{"verdict":"approved","summary":"fixture","issues":[],"evidence":["fixture report"]}'

    monkeypatch.setattr(verification, "run_read_only_agent", fake_review)
    assert verification.run_verification(case, repair, after, model_name="offline/model").verdict == "approved"
    texts = [repair_task, *[m[1]["content"] for m in captured]]
    assert len(captured) == 2
    for text in texts:
        assert row["problem_statement"] in text
        assert (row["hints_text"] in text) is include_hints
        assert all(row[key] not in text for key in ["patch", "test_patch"])
        assert row["FAIL_TO_PASS"][0] not in text
    saved = case.acceptance_script.read_bytes()
    with pytest.raises(RuntimeError, match="输入信息已改变"):
        swebench_batch.prepare_case(row, tmp_path, include_hints=not include_hints)
    assert case.acceptance_script.read_bytes() == saved
