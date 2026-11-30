"""Discard only new bytecode cache; keep tracked files and all other guard failures."""

import pytest

from coding_agent.candidate import cleanup_bytecode_cache, inspect_candidate


@pytest.mark.parametrize("code_changed", [False, True])
def test_new_bytecode_is_removed_without_changing_source_or_creating_a_valid_patch(tmp_path, code_changed):
    original = {"code.py": b"value = 1\n"}
    content = b"value = 2\n" if code_changed else original["code.py"]
    (tmp_path / "code.py").write_bytes(content)
    cache = tmp_path / "__pycache__/code.cpython-36.pyc"
    cache.parent.mkdir()
    cache.write_bytes(b"\xff\x00bytecode")
    removed = cleanup_bytecode_cache(original, tmp_path)
    assert removed == ["__pycache__/code.cpython-36.pyc"]
    assert not cache.exists() and (tmp_path / "code.py").read_bytes() == content
    _, check = inspect_candidate(original, tmp_path, ("code.py",))
    assert check.ready_for_submission is code_changed
    assert not check.scope_violations and not check.unsafe_paths


def test_existing_bytecode_and_other_binary_changes_are_still_rejected(tmp_path):
    cache = tmp_path / "__pycache__/tracked.pyc"
    cache.parent.mkdir()
    cache.write_bytes(b"\xffnew")
    original = {"__pycache__/tracked.pyc": b"\xffold"}
    (tmp_path / "other.bin").write_bytes(b"\xffother")
    assert cleanup_bytecode_cache(original, tmp_path) == []
    _, check = inspect_candidate(original, tmp_path, ("code.py",))
    assert check.unsafe_paths == ["__pycache__/tracked.pyc", "other.bin"]


@pytest.mark.parametrize("kind", ["leaf_symlink", "directory_symlink"])
def test_cleanup_does_not_follow_or_delete_links(tmp_path, kind):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "code.pyc").write_bytes(b"\xffoutside")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    cache = workspace / "__pycache__"
    if kind == "directory_symlink":
        cache.symlink_to(outside, target_is_directory=True)
    else:
        cache.mkdir()
        (cache / "code.pyc").symlink_to(outside / "code.pyc")
    assert cleanup_bytecode_cache({}, workspace) == []
    assert (outside / "code.pyc").read_bytes() == b"\xffoutside"
    _, check = inspect_candidate({}, workspace, ("code.py",))
    assert check.unsafe_paths


def test_python_source_inside_cache_directory_is_not_discarded(tmp_path):
    cache = tmp_path / "__pycache__"
    cache.mkdir()
    (cache / "extra.py").write_text("print('not bytecode')\n")
    assert cleanup_bytecode_cache({}, tmp_path) == []
    _, check = inspect_candidate({}, tmp_path, ("code.py",))
    assert check.scope_violations == ["__pycache__/extra.py"]
