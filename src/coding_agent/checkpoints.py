"""Preserve a reconstructible patch once independent fixed tests have passed."""

import hashlib
import json
from pathlib import Path

from coding_agent.repair import collect_patch, snapshot_files
from coding_agent.schemas import CaseSpec, RepairResult, TestResult


def save_test_passed_candidate(
    case: CaseSpec, repair: RepairResult, after: TestResult, run_dir: Path, attempt: int,
) -> dict:
    if (not after.accepted or after.expected_checks != case.expected_checks
            or repair.agent_exit.get("exit_status") != "Submitted"
            or not repair.patch or repair.scope_violations):
        raise RuntimeError("只有合法提交并通过固定验收的候选才能建立快照。")
    original, invalid = snapshot_files(case.source_dir)
    patch, violations = collect_patch(original, repair.workspace, case.allowed_files)
    if invalid or violations or patch != repair.patch:
        raise RuntimeError("候选与验收补丁不一致，不能建立快照。")
    fingerprint = hashlib.sha256()
    for name, content in sorted(original.items()):
        fingerprint.update(json.dumps([name, hashlib.sha256(content).hexdigest()]).encode())
    directory = run_dir / "test-passed-candidates" / f"{attempt:02d}"
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "patch.diff").write_text(patch, encoding="utf-8")
    for name, value in [("repair.json", repair), ("after.json", after)]:
        (directory / name).write_text(value.model_dump_json(indent=2), encoding="utf-8")
    manifest = {
        "attempt": attempt, "directory": str(directory), "case_id": case.case_id,
        "patch_sha256": hashlib.sha256(patch.encode()).hexdigest(),
        "source_sha256": fingerprint.hexdigest(), "fixed_tests_passed": True,
        "approval_at_checkpoint": "not_reviewed",
        "reconstruction": "Apply patch.diff to original source matching source_sha256; workspace is mutable.",
    }
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
