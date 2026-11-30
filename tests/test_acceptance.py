"""Check that acceptance rejects the bug and accepts the intended behavior."""

import json
import subprocess
import sys

from coding_agent.baseline import CASE


def test_original_case_reproduces_failure():
    result = subprocess.run([sys.executable, str(CASE / "verify.py"), str(CASE / "repo")],
                            capture_output=True, text=True, check=False)
    report = json.loads(result.stdout)
    assert result.returncode == 1
    assert report["passed"] == 1
    assert len(report["failures"]) == 4


def test_acceptance_accepts_fix(tmp_path):
    (tmp_path / "querykit.py").write_text(
        "from urllib.parse import parse_qs\n"
        "def parse_query(query):\n"
        "    return parse_qs(query, keep_blank_values=True)\n"
    )
    result = subprocess.run([sys.executable, str(CASE / "verify.py"), str(tmp_path)],
                            capture_output=True, text=True, check=False)
    report = json.loads(result.stdout)
    assert result.returncode == 0
    assert report["passed"] == report["total"] == 5


def test_returning_success_without_report_is_not_a_valid_verification(tmp_path):
    (tmp_path / "querykit.py").write_text("import os\nos._exit(0)\n")
    result = subprocess.run([sys.executable, str(CASE / "verify.py"), str(tmp_path)],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0
    assert not result.stdout.strip()  # The runner also requires the actual acceptance report.
