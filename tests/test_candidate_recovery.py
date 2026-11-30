"""Submission checks reject invalid candidates, and restoration preserves allowed edits."""

import pytest
from minisweagent.exceptions import InterruptAgentFlow, Submitted

from coding_agent.candidate import inspect_candidate, restore_scope_changes
from coding_agent.recovery import execution_recovery_notes
from coding_agent.repair_environment import CheckedDockerEnvironment
from coding_agent.schemas import RepairResult, TokenUsage


def changed_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "docs").mkdir(parents=True)
    (workspace / "code.py").write_bytes(b"value = 2\n")
    (workspace / "docs/info.txt").write_bytes(b"changed docs\n")
    original = {"code.py": b"value = 1\n", "docs/info.txt": b"original docs\n"}
    return original, workspace


def test_restore_only_scope_changes_and_keep_the_existing_code_patch(tmp_path):
    original, workspace = changed_workspace(tmp_path)
    (workspace / "extra.txt").write_text("temporary text\n")
    patch, check = inspect_candidate(original, workspace, ("code.py",))
    assert check.scope_violations == ["docs/info.txt", "extra.txt"]
    assert not check.ready_for_submission
    restored = restore_scope_changes(original, workspace, ("code.py",), check.scope_violations)
    assert restored == check.scope_violations
    assert (workspace / "docs/info.txt").read_bytes() == original["docs/info.txt"]
    assert not (workspace / "extra.txt").exists()
    assert (workspace / "code.py").read_bytes() == b"value = 2\n"
    new_patch, new_check = inspect_candidate(original, workspace, ("code.py",))
    assert new_check.ready_for_submission
    assert "docs/info.txt" in patch and "docs/info.txt" not in new_patch
    assert original["code.py"] == b"value = 1\n"


@pytest.mark.parametrize("kind", ["symlink", "binary", "fifo"])
def test_unsafe_candidates_are_not_restored_or_retried(tmp_path, kind):
    import os

    original, workspace = changed_workspace(tmp_path)
    target = workspace / "unsafe"
    if kind == "symlink":
        outside = tmp_path / "outside.txt"
        outside.write_text("external content")
        target.symlink_to(outside)
    elif kind == "binary":
        target.write_bytes(b"\xff\x00")
    else:
        os.mkfifo(target)
    patch, check = inspect_candidate(original, workspace, ("code.py",))
    assert "unsafe" in check.unsafe_paths
    with pytest.raises(RuntimeError):
        restore_scope_changes(original, workspace, ("code.py",), check.scope_violations)
    assert (workspace / "docs/info.txt").read_bytes() == b"changed docs\n"
    result = RepairResult(
        workspace=workspace, trajectory_path=tmp_path / "trajectory.json", patch=patch,
        agent_exit={"exit_status": "Submitted"}, agent_calls=1,
        token_usage=TokenUsage(), estimated_cost_usd=None,
        scope_violations=check.scope_violations, candidate_check=check,
    )
    assert execution_recovery_notes(result) == []
    if kind == "symlink":
        assert outside.read_text() == "external content"


def test_restore_rechecks_a_changed_candidate_before_writing(tmp_path):
    original, workspace = changed_workspace(tmp_path)
    (workspace / "unexpected.txt").write_text("another violation")
    with pytest.raises(RuntimeError):
        restore_scope_changes(original, workspace, ("code.py",), ["docs/info.txt"])
    assert (workspace / "docs/info.txt").read_bytes() == b"changed docs\n"


def test_scope_restoration_does_not_overwrite_an_allowed_hardlink_alias(tmp_path):
    import os

    original, workspace = changed_workspace(tmp_path)
    docs = workspace / "docs/info.txt"
    docs.unlink()
    os.link(workspace / "code.py", docs)
    _, check = inspect_candidate(original, workspace, ("code.py",))
    restore_scope_changes(original, workspace, ("code.py",), check.scope_violations)
    assert docs.read_bytes() == original["docs/info.txt"]
    assert (workspace / "code.py").read_bytes() == b"value = 2\n"
    assert not list((workspace / "docs").glob(".scope-restore-*"))


def marker_environment(check):
    # Exercise the real SDK completion hook without creating a Docker container.
    env = object.__new__(CheckedDockerEnvironment)
    env.container_id = None
    env.submission_checks = []
    env.submission_check = lambda: check
    return env


def test_actual_completion_hook_rejects_empty_patch_before_submitted(tmp_path):
    (tmp_path / "code.py").write_text("value = 1\n")
    _, check = inspect_candidate({"code.py": b"value = 1\n"}, tmp_path, ("code.py",))
    env = marker_environment(check)
    with pytest.raises(InterruptAgentFlow) as caught:
        env._check_finished({"output": "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\n", "returncode": 0})
    assert not isinstance(caught.value, Submitted)
    assert caught.value.messages[0]["extra"]["exit_status"] == "SubmissionRejected"
    assert env.submission_checks[0]["has_patch"] is False


def test_actual_completion_hook_accepts_existing_valid_patch_without_new_edits(tmp_path):
    (tmp_path / "code.py").write_text("value = 2\n")
    _, check = inspect_candidate({"code.py": b"value = 1\n"}, tmp_path, ("code.py",))
    env = marker_environment(check)
    with pytest.raises(Submitted):
        env._check_finished({"output": "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\n", "returncode": 0})
    assert env.submission_checks[0]["ready_for_submission"] is True
    env.submission_checks.clear()
    env._check_finished({"output": "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\n", "returncode": 1})
    assert env.submission_checks == []


def test_actual_completion_hook_rejects_out_of_scope_changes(tmp_path):
    original, workspace = changed_workspace(tmp_path)
    _, check = inspect_candidate(original, workspace, ("code.py",))
    env = marker_environment(check)
    with pytest.raises(InterruptAgentFlow) as caught:
        env._check_finished({"output": "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\n", "returncode": 0})
    assert caught.value.messages[0]["extra"]["exit_status"] == "SubmissionRejected"
    assert env.submission_checks[0]["scope_violations"] == ["docs/info.txt"]
