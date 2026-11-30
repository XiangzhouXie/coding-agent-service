"""Evidence-bearing critique gets bounded repair; tested candidates stay preserved."""

import hashlib
import json
import subprocess
import sys

import pytest

from coding_agent import baseline, verification, workflow
from coding_agent.checkpoints import save_test_passed_candidate
from coding_agent.execution import grade_report
from coding_agent.repair import collect_patch, snapshot_files
from coding_agent.schemas import RepairPlan, RepairResult, TokenUsage, VerificationResult

FIXED = (
    "from urllib.parse import parse_qs\n"
    "def parse_query(query): return parse_qs(query, keep_blank_values=True)\n"
)


def fixture_runner(image, workspace, case):
    command = [sys.executable, "-B", str(case.acceptance_script), str(workspace)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
    return grade_report(returncode=result.returncode, stdout=result.stdout, stderr=result.stderr,
                        expected_checks=case.expected_checks)


def test_unreproduced_model_concern_stops_repair_and_keeps_unapproved_snapshot(monkeypatch, tmp_path):
    case = baseline.load_practice_case()
    monkeypatch.setattr(baseline, "resolve_image", lambda image: image)
    monkeypatch.setattr(workflow, "run_planning", lambda *args, **kw: RepairPlan(
        target_files=["querykit.py"], steps=["保留空值"], checks=["flag= 保留空字符串"],
    ))
    calls = []

    def repair(case, workspace, image, output, **kwargs):
        calls.append(1)
        (workspace / "querykit.py").write_text(FIXED)
        return RepairResult(workspace=workspace, trajectory_path=output / "trajectory.json", patch="",
                            agent_exit={"exit_status": "Submitted"}, agent_calls=1,
                            token_usage=TokenUsage(), estimated_cost_usd=None)

    raw = {"verdict": "inconclusive", "summary": "可能还有未覆盖的边界。",
           "issues": ["需要进一步核对的边界情况"], "evidence": ["尚无复现结果"],
           "review_status": "completed", "model_verdict": "approved"}
    monkeypatch.setattr(verification, "run_read_only_agent", lambda *args, **kw: json.dumps(raw))
    output, summary = workflow.run_workflow("fixture", case=case, run_dir=tmp_path / "run",
                                          test_runner=fixture_runner, repair_runner=repair)
    assert len(calls) == summary["attempts"] == 1
    assert not summary["accepted"] and summary["delivery_status"] == "review_pending"
    saved = json.loads((output / "verification.json").read_text())
    assert saved["verdict"] == "inconclusive" and saved["model_verdict"] == "inconclusive"
    assert saved["review_status"] == "needs_confirmation"
    assert saved["review_note"] == raw["summary"] and saved["issues"] == raw["issues"]
    snapshot = summary["passed_candidates"][0]
    patch = (output / "test-passed-candidates/01/patch.diff").read_bytes()
    assert hashlib.sha256(patch).hexdigest() == snapshot["patch_sha256"]
    assert snapshot["approval_at_checkpoint"] == "not_reviewed"
    assert not (output / "attempts/02").exists()


@pytest.mark.parametrize("outcome", ["approved", "still_revise", "regression"])
def test_evidenced_review_retries_with_feedback_and_preserves_passed_patch(
    monkeypatch, tmp_path, outcome,
):
    case = baseline.load_practice_case()
    monkeypatch.setattr(baseline, "resolve_image", lambda image: image)
    monkeypatch.setattr(workflow, "run_planning", lambda *args, **kw: RepairPlan(
        target_files=["querykit.py"], steps=["保留全部参数值"], checks=["重复值不截断"],
    ))
    truncated = (
        "from urllib.parse import parse_qs\n"
        "def parse_query(query):\n"
        "    return {k: v[:2] for k, v in parse_qs(query, keep_blank_values=True).items()}\n"
    )
    issue = "querykit.py 的 v[:2] 截断第三个重复参数，删除该截断。"
    evidence = "输入 a=1&a=2&a=3 应返回三个值，当前代码只保留前两个。"
    feedbacks = []

    def repair(case, workspace, image, output, *, plan, feedback):
        feedbacks.append(feedback)
        if len(feedbacks) == 1:
            assert feedback is None
        elif len(feedbacks) == 2:
            assert feedback.failures == []
            assert feedback.issues == [issue]
            assert feedback.review_evidence == [evidence]
            assert "本轮固定验收已通过" in feedback.test_context
        content = truncated
        if len(feedbacks) > 1:
            if outcome == "approved":
                content = FIXED
            elif outcome == "regression":
                content = "def parse_query(query): return {}\n"
        (workspace / "querykit.py").write_text(content)
        return RepairResult(workspace=workspace, trajectory_path=output / "trajectory.json", patch="",
                            agent_exit={"exit_status": "Submitted"}, agent_calls=1,
                            token_usage=TokenUsage(), estimated_cost_usd=None)

    def review(messages, **kwargs):
        if outcome == "approved" and len(feedbacks) == 2:
            return json.dumps({"verdict": "approved", "summary": "重复参数全部保留。",
                               "issues": [], "evidence": ["未再截断 parse_qs 返回值。"]})
        return json.dumps({"verdict": "revise", "summary": "重复参数被截断。",
                           "issues": [issue], "evidence": [evidence],
                           "model_verdict": "approved", "review_status": "needs_confirmation"})

    monkeypatch.setattr(verification, "run_read_only_agent", review)
    output, summary = workflow.run_workflow(
        "fixture", case=case, run_dir=tmp_path / "run",
        test_runner=fixture_runner, repair_runner=repair,
    )
    assert summary["attempts"] == len(feedbacks) == (2 if outcome == "approved" else 3)
    assert summary["accepted"] is (outcome == "approved")
    first = output / "attempts/01"
    saved_review = json.loads((first / "verification.json").read_text())
    assert saved_review["verdict"] == saved_review["model_verdict"] == "revise"
    assert saved_review["review_status"] == "completed"
    checkpoint = summary["passed_candidates"][0]
    preserved = (output / "test-passed-candidates/01/patch.diff").read_bytes()
    assert preserved == (first / "patch.diff").read_bytes()
    assert hashlib.sha256(preserved).hexdigest() == checkpoint["patch_sha256"]
    assert "v[:2]" in preserved.decode()
    final_after = json.loads((output / "after.json").read_text())
    if outcome == "approved":
        assert final_after["returncode"] == 0
        assert "v[:2]" not in (output / "workspace/querykit.py").read_text()
        assert summary["delivery_status"] == "approved"
    else:
        assert "3 轮修复上限" in summary["failure_reason"]
        assert not (output / "attempts/04").exists()
        assert summary["delivery_status"] == (
            "review_pending" if outcome == "still_revise" else "not_accepted"
        )
        if outcome == "regression":
            assert final_after["returncode"] != 0
            assert len(summary["passed_candidates"]) == 1


def test_checkpoint_survives_later_workspace_changes_and_rejects_stale_report(tmp_path):
    case = baseline.load_practice_case()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "querykit.py").write_text(FIXED)
    original, _ = snapshot_files(case.source_dir)
    patch, _ = collect_patch(original, workspace, case.allowed_files)
    repair = RepairResult(workspace=workspace, trajectory_path=tmp_path / "trajectory.json", patch=patch,
                          agent_exit={"exit_status": "Submitted"}, agent_calls=1,
                          token_usage=TokenUsage(), estimated_cost_usd=None)
    after = fixture_runner("fixture", workspace, case)
    checkpoint = save_test_passed_candidate(case, repair, after, tmp_path / "run", 1)
    (workspace / "querykit.py").write_text("def parse_query(query): return {}\n")
    saved = tmp_path / "run/test-passed-candidates/01/patch.diff"
    assert saved.read_text() == patch
    assert hashlib.sha256(saved.read_bytes()).hexdigest() == checkpoint["patch_sha256"]
    with pytest.raises(RuntimeError, match="不一致"):
        save_test_passed_candidate(case, repair, after, tmp_path / "run", 2)
    assert not (tmp_path / "run/test-passed-candidates/02").exists()


@pytest.mark.parametrize("reply", [
    VerificationResult(verdict="approved", summary="仅自报", evidence=[]),
    VerificationResult(verdict="approved", summary="空白依据", evidence=[" "]),
    VerificationResult(verdict="revise", summary="无具体问题", issues=[]),
    VerificationResult(verdict="revise", summary="无依据", issues=["某处可能有问题"]),
    VerificationResult(verdict="revise", summary="空白依据", issues=["某处有问题"], evidence=[" "]),
])
def test_incomplete_review_never_approves(reply):
    assert verification.qualify_final_review(reply).verdict == "inconclusive"
