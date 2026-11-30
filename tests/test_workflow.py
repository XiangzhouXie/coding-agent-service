"""Exercise graph routing with real fixture checks and deterministic model replies."""

import json
import subprocess
import sys

import pytest

from coding_agent import baseline, verification, workflow
from coding_agent.execution import grade_report
from coding_agent.schemas import RepairPlan, RepairResult, TokenUsage


@pytest.mark.parametrize(
    ("fix_on_round", "expected_attempts", "accepted"),
    [(1, 1, True), (2, 2, True), (4, 3, False)],
)
def test_workflow_accepts_or_retries_with_test_evidence(
    monkeypatch, tmp_path, fix_on_round, expected_attempts, accepted,
):
    case = baseline.load_practice_case()
    run_dir = tmp_path / "run"
    plan = RepairPlan(
        target_files=["querykit.py"], steps=["保留参数的所有值"], checks=["保留空值"],
    )
    attempts = []

    def run_fixture_tests(image, workspace, case):
        command = [sys.executable, "-B", str(case.acceptance_script), str(workspace)]
        result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=10)
        return grade_report(
            returncode=result.returncode, stdout=result.stdout, stderr=result.stderr,
            expected_checks=case.expected_checks, command=command,
        )

    def make_plan(case, before, *, model_name):
        assert before.reproduces_failure and before.report.passed == 1
        return plan

    def repair_candidate(case, workspace, image, output, *, plan, feedback):
        assert plan.target_files == ["querykit.py"]
        attempts.append(feedback)
        attempt = len(attempts)
        if attempt == 1:
            assert feedback is None
        else:
            assert feedback.attempt == attempt - 1
            assert [entry.attempt for entry in feedback.history] == list(range(1, attempt - 1))
            assert "验收测试由程序在独立环境执行" in feedback.test_context
            assert "工作区核对结果" in feedback.test_context
            assert feedback.failures == [{
                "query": "flag=&name=x",
                "expected": {"flag": [""], "name": ["x"]},
                "actual": {"name": ["x"]},
            }]
            assert feedback.issues == ["解析时忽略了空值，需要保留空字符串参数。"]
            assert feedback.review_evidence == ["失败输入flag=&name=x要求保留flag。"]
        options = ", keep_blank_values=True" if attempt >= fix_on_round else ""
        (workspace / "querykit.py").write_text(
            "from urllib.parse import parse_qs\n\n"
            f"def parse_query(query):\n    return parse_qs(query{options})\n",
            encoding="utf-8",
        )
        return RepairResult(
            workspace=workspace, trajectory_path=output / "trajectory.json",
            agent_exit={"exit_status": "Submitted"}, agent_calls=1,
            token_usage=TokenUsage(), estimated_cost_usd=None, patch="",
        )

    review_calls = []

    def approve_candidate(messages, *, workspace, model_name, result_model, max_calls=9):
        review_calls.append(max_calls)
        if max_calls == 3:
            assert "原始任务" in messages[1]["content"]
            assert "固定验收报告" in messages[1]["content"]
            return json.dumps({
                "verdict": "revise", "summary": "空参数被丢弃。",
                "issues": ["解析时忽略了空值，需要保留空字符串参数。"],
                "evidence": ["失败输入flag=&name=x要求保留flag。"],
            })
        assert "keep_blank_values=True" in messages[1]["content"]
        return json.dumps({
            "verdict": "approved", "summary": "满足案例要求。", "evidence": ["固定验收通过。"],
        })

    monkeypatch.setattr(workflow, "new_run_dir", lambda: run_dir)
    monkeypatch.setattr(baseline, "resolve_image", lambda image: image)
    monkeypatch.setattr(baseline, "run_tests", run_fixture_tests)
    monkeypatch.setattr(workflow, "run_tests", run_fixture_tests)
    monkeypatch.setattr(workflow, "run_planning", make_plan)
    monkeypatch.setattr(workflow, "run_repair", repair_candidate)
    monkeypatch.setattr(verification, "run_read_only_agent", approve_candidate)

    events = []
    output, summary = workflow.run_workflow("test-image", case=case, on_event=events.append)
    assert output == run_dir
    assert summary["accepted"] is accepted
    assert summary["attempts"] == expected_attempts == len(attempts)
    assert review_calls.count(9) == int(accepted)
    assert review_calls.count(3) == min(expected_attempts - int(accepted), 2)
    started = [(e["stage"], e["attempt"]) for e in events if e["event"] == "started"]
    expected = [("prepare", 0), ("plan", 0)]
    for attempt in range(1, expected_attempts + 1):
        expected += [("repair", attempt), ("verify", attempt)]
        if attempt < expected_attempts:
            expected.append(("feedback", attempt))
    expected.append(("finalize", expected_attempts))
    assert started == expected
    assert len(events) == 2 * len(started)
    if not accepted:
        assert "3 轮修复上限" in summary["failure_reason"]

    for index in range(1, expected_attempts + 1):
        attempt = output / "attempts" / f"{index:02d}"
        assert (attempt / "verification.json").is_file()
        assert (attempt / "feedback.json").is_file() is (index < expected_attempts)
        if index < expected_attempts:
            feedback = json.loads((attempt / "feedback.json").read_text())
            assert feedback["attempt"] == index
            assert [entry["attempt"] for entry in feedback["history"]] == list(range(1, index))
        patch = (attempt / "patch.diff").read_text()
        assert "-    return {key: values[0]" in patch
    assert json.loads((output / "summary.json").read_text()) == summary
