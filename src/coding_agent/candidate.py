"""Inspect candidate boundaries and restore only ordinary out-of-scope text changes."""

from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile

from coding_agent.repair import collect_patch, snapshot_files
from coding_agent.schemas import CandidateCheck


def cleanup_bytecode_cache(original: dict[str, bytes], workspace: Path) -> list[str]:
    """Remove only new regular .pyc files directly under __pycache__ in this workspace."""
    current, invalid = snapshot_files(workspace)
    if invalid:
        return []
    root = workspace.resolve(strict=True)
    removed = []
    for name in sorted(current):
        relative = PurePosixPath(name)
        if (name in original or relative.parent.name != "__pycache__"
                or relative.suffix != ".pyc"):
            continue
        target = root / relative
        if target.is_symlink() or not target.is_file() or not target.resolve().is_relative_to(root):
            continue
        target.unlink()
        removed.append(name)
    return removed


def inspect_candidate(
    original: dict[str, bytes], workspace: Path, allowed_files: tuple[str, ...],
) -> tuple[str, CandidateCheck]:
    current, invalid = snapshot_files(workspace)
    patch, violations = collect_patch(original, workspace, allowed_files)
    unsafe = set(invalid)
    for name in violations:
        for files in (original, current):
            if name in files:
                try:
                    files[name].decode("utf-8")
                except UnicodeDecodeError:
                    unsafe.add(name)
    return patch, CandidateCheck(
        has_patch=bool(patch), scope_violations=violations, unsafe_paths=sorted(unsafe),
    )


def submission_notes(check: CandidateCheck) -> list[str]:
    notes = []
    if check.unsafe_paths:
        notes.append("候选含不支持的链接、特殊文件或非UTF-8变更：" + ", ".join(check.unsafe_paths[:20]))
    if check.scope_violations:
        notes.append("候选超出允许修改范围：" + ", ".join(check.scope_violations[:20]))
    if not check.has_patch:
        notes.append("相对原始源码没有有效代码补丁；命令执行完毕不代表修改已经写入。")
    return notes


def restore_scope_changes(
    original: dict[str, bytes], workspace: Path, allowed_files: tuple[str, ...],
    expected_violations: list[str],
) -> list[str]:
    """Undo text violations in the disposable workspace; never touch allowed code or source."""
    _, check = inspect_candidate(original, workspace, allowed_files)
    if (check.unsafe_paths or set(check.scope_violations) != set(expected_violations)
            or len(expected_violations) > 20):
        raise RuntimeError("范围恢复前检查不一致或含不支持的变更。")
    root = workspace.resolve(strict=True)
    targets = []
    for name in expected_violations:
        relative = PurePosixPath(name)
        target = root / relative
        if (relative.is_absolute() or ".." in relative.parts or "\\" in name
                or name in allowed_files or target.is_symlink()
                or not target.resolve().is_relative_to(root)):
            raise RuntimeError("范围恢复仅允许工作区内的普通越界文件。")
        if target.exists() and not target.is_file():
            raise RuntimeError("范围恢复不处理目录或特殊文件。")
        targets.append((name, target))
    for name, target in targets:
        if name in original:
            target.parent.mkdir(parents=True, exist_ok=True)
            # Replace this path rather than writing through a possible hard-link alias.
            # The workspace uses 0666 files so the non-root repair container can read them.
            temporary = None
            try:
                with NamedTemporaryFile(dir=target.parent, prefix=".scope-restore-", delete=False) as f:
                    temporary = Path(f.name)
                    f.write(original[name])
                temporary.chmod(0o666)
                temporary.replace(target)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        else:
            target.unlink(missing_ok=True)
    _, restored = inspect_candidate(original, workspace, allowed_files)
    if restored.scope_violations or restored.unsafe_paths:
        raise RuntimeError("越界文件恢复后检查未通过。")
    return [name for name, _ in targets]
