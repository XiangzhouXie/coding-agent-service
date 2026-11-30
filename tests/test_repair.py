"""Check the actual exported patch and candidate edit boundaries without a model."""

import subprocess

from coding_agent.repair import collect_patch, snapshot_files


def test_exported_patch_applies_even_without_trailing_newline(tmp_path):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "code.py").write_bytes(b"answer = 2")
    original = {"code.py": b"answer = 1"}
    patch, violations = collect_patch(original, candidate, ("code.py",))
    patch_file = tmp_path / "patch.diff"
    patch_file.write_text(patch)
    original_dir = tmp_path / "original"
    original_dir.mkdir()
    (original_dir / "code.py").write_bytes(original["code.py"])
    result = subprocess.run(
        ["git", "apply", str(patch_file)], cwd=original_dir,
        capture_output=True, text=True, check=False,
    )
    assert not violations
    assert result.returncode == 0, result.stderr
    assert (original_dir / "code.py").read_bytes() == b"answer = 2"


def test_protected_file_changes_and_new_files_are_reported(tmp_path):
    (tmp_path / "code.py").write_text("answer = 1\n")
    (tmp_path / "checks.py").write_text("assert False\n")
    before, invalid = snapshot_files(tmp_path)
    assert not invalid
    (tmp_path / "code.py").write_text("answer = 2\n")
    (tmp_path / "checks.py").write_text("assert True\n")
    (tmp_path / "extra.py").write_text("pass\n")
    _, violations = collect_patch(before, tmp_path, ("code.py",))
    assert violations == ["checks.py", "extra.py"]


def test_symlink_candidate_is_rejected_without_reading_its_target(tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("private external content\n")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "code.py").symlink_to(outside)
    patch, violations = collect_patch({"code.py": b"answer = 1\n"}, workspace, ("code.py",))
    assert violations == ["code.py"]
    assert "private external content" not in patch
