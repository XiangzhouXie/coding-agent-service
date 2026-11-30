"""Explain test overlays using filesystem facts; never execute or fetch missing tests."""

import json

import litellm
import pytest

from coding_agent.acceptance_context import acceptance_context
from coding_agent.planning import run_planning
from coding_agent.repair import build_repair_task
from coding_agent.schemas import AcceptanceReport, CaseSpec, RepairFeedback, RepairPlan
from coding_agent.schemas import TestResult as Result


def failure(path="/testbed/tests/test_case.py", function="test_new"):
    return Result(
        expected_checks=1, returncode=1,
        report=AcceptanceReport(passed=0, total=1, failures=[{"check": function}]),
        stderr=(f'FAIL: {function} (CaseTests)\n'
                f'  File "{path}", line 12, in {function}\n'
                'AssertionError: expected behavior is missing\n'),
    )


@pytest.mark.parametrize("prefix", ["/testbed/", "/workspace/", ""])
def test_added_test_method_is_distinguished_from_existing_test_file(tmp_path, prefix):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_case.py").write_text("def test_old():\n    pass\n")
    context = acceptance_context(failure(prefix + "tests/test_case.py"), tmp_path)
    assert '"path": "tests/test_case.py"' in context
    assert '"function": "test_new"' in context
    assert '"status": "not_statically_defined"' in context
    assert "不要反复全仓库搜索" in context


def test_existing_test_and_missing_file_are_reported_separately(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_case.py").write_text("class Tests:\n    def test_new(self): pass\n")
    assert '"status": "statically_defined"' in acceptance_context(failure(), tmp_path)
    (tmp_path / "tests/test_case.py").unlink()
    assert '"status": "file_missing"' in acceptance_context(failure(), tmp_path)


@pytest.mark.parametrize("path", ["/other/tests.py", "/testbed/../outside.py", "tests/link.py"])
def test_log_paths_cannot_make_context_read_external_files(tmp_path, path):
    outside = tmp_path / "outside.py"
    outside.write_text("def test_new(): pass\n")
    workspace = tmp_path / "workspace"
    (workspace / "tests").mkdir(parents=True)
    (workspace / "tests/link.py").symlink_to(outside)
    context = acceptance_context(failure(path), workspace)
    assert '"status": "path_not_mapped"' in context
    assert "statically_defined" not in context


def test_invalid_source_is_not_reported_as_an_absent_test(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_case.py").write_text("def broken(:\n")
    assert '"status": "unable_to_inspect"' in acceptance_context(failure(), tmp_path)


def test_context_flows_through_planning_tools_and_repair_input_without_network(monkeypatch, tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_case.py").write_text("def test_old(): pass\n")
    (tmp_path / "code.py").write_text("def compute(): return None\n")
    case = CaseSpec(
        case_id="test-context", source_dir=tmp_path, task="修复compute的行为",
        allowed_files=("code.py",), acceptance_script=tmp_path.parent / "verify.py",
        expected_checks=1,
    )
    calls = []

    def complete(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            assert "not_statically_defined" in kwargs["messages"][1]["content"]
            message = {"role": "assistant", "tool_calls": [{
                "id": "read-code", "type": "function",
                "function": {"name": "read_file", "arguments": '{"path":"code.py"}'},
            }]}
        else:
            assert "def compute()" in kwargs["messages"][-1]["content"]
            message = {"role": "assistant", "content": json.dumps({
                "target_files": ["code.py"], "steps": ["检查实际返回值"], "checks": ["验证行为"],
            })}
        return litellm.ModelResponse(choices=[{"message": message, "finish_reason": "stop"}])

    monkeypatch.setattr(litellm, "completion", complete)
    before = failure()
    plan = run_planning(case, before, model_name="test/model")
    feedback = RepairFeedback(
        failures=before.report.failures, diagnostics="AssertionError: expected behavior is missing",
        test_context=acceptance_context(before, tmp_path),
    )
    task = build_repair_task(case, plan=plan, feedback=feedback)
    assert "not_statically_defined" in task
    assert "AssertionError: expected behavior is missing" in task
    assert "原计划若与新证据冲突，应调整方案" in task
    assert len(calls) == 2

    invalid_plan = RepairPlan(target_files=["tests/test_case.py"], steps=["改测试"], checks=["检查"])
    with pytest.raises(RuntimeError, match="不允许修改"):
        build_repair_task(case, plan=invalid_plan, feedback=feedback)
