"""Exercise real pytest processes, output isolation, timeouts, and scope checks."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from coding_agent.candidate import inspect_candidate
from coding_agent.repair import snapshot_files

RUNNER = Path(__file__).parents[1] / "src/coding_agent/runtime/self_test.py"


def invoke(tmp_path, code, *arguments):
    workspace, outputs = tmp_path / "workspace", tmp_path / "outputs"
    workspace.mkdir()
    outputs.mkdir()
    (workspace / "logic.py").write_text("VALUE = 2\n")
    test = workspace / "test_logic.py"
    test.write_text(code)
    before, _ = snapshot_files(workspace)
    result = subprocess.run(
        [sys.executable, str(RUNNER), *arguments, "test_logic.py", "--", "-q"],
        cwd=workspace, capture_output=True, text=True, timeout=8, check=False,
        env={**os.environ, "CODING_AGENT_WORKSPACE": str(workspace),
             "CODING_AGENT_SELF_TEST_ROOT": str(outputs), "PYTHONPATH": str(workspace),
             "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
    )
    directory = next(outputs.glob("run-*"))
    record = json.loads((directory / "result.json").read_text())
    return workspace, before, result, directory, record


def test_pytest_reads_edited_code_and_writes_images_and_caches_outside_workspace(tmp_path):
    code = (
        "from pathlib import Path\nimport os\nfrom logic import VALUE\n"
        "def test_image(tmp_path):\n"
        "    assert VALUE == 2\n"
        "    output = Path('result_images/test_logic')\n"
        "    output.mkdir(parents=True)\n"
        "    (output / 'image.png').write_bytes(b'\\x89PNG\\r\\n\\x1a\\n')\n"
        "    Path(os.environ['MPLCONFIGDIR']).mkdir()\n"
        "    assert not str(tmp_path).startswith(os.environ['CODING_AGENT_WORKSPACE'])\n"
    )
    workspace, before, result, directory, record = invoke(tmp_path, code)
    assert result.returncode == record["returncode"] == 0, result.stdout + result.stderr
    assert (directory / "result_images/test_logic/image.png").is_file()
    assert (directory / "pytest-cache").is_dir()
    assert "1 passed" in (directory / "stdout.txt").read_text()
    assert snapshot_files(workspace) == (before, [])
    assert record["trusted_acceptance"] is False


def test_failure_is_recorded_and_not_converted_into_a_pass(tmp_path):
    _, _, result, directory, record = invoke(tmp_path, "def test_fail(): assert False\n")
    assert result.returncode == record["returncode"] == 1
    assert not record["timed_out"]
    assert "1 failed" in (directory / "stdout.txt").read_text()


def test_timeout_kills_test_children_and_preserves_diagnostics(tmp_path):
    code = (
        "import subprocess, sys, time\nfrom pathlib import Path\n"
        "def test_slow():\n"
        "    subprocess.Popen([sys.executable, '-c', \"import time; from pathlib import Path; "
        "time.sleep(1.7); Path('orphan').write_text('leak')\"])\n"
        "    Path('child-started').write_text('yes')\n"
        "    time.sleep(4)\n"
    )
    _, _, result, directory, record = invoke(tmp_path, code, "--timeout", "1")
    assert result.returncode == record["returncode"] == 124
    assert record["timed_out"] and (directory / "child-started").exists()
    time.sleep(1.9)
    assert not (directory / "orphan").exists()


def test_explicit_binary_workspace_write_still_fails_scope_check(tmp_path):
    code = (
        "import os\nfrom pathlib import Path\n"
        "def test_write():\n"
        "    (Path(os.environ['CODING_AGENT_WORKSPACE']) / 'bad.png').write_bytes(b'\\x89PNG')\n"
    )
    workspace, before, result, _, _ = invoke(tmp_path, code)
    assert result.returncode == 0  # Self-test success cannot override submission policy.
    _, check = inspect_candidate(before, workspace, ("logic.py",))
    assert check.unsafe_paths == check.scope_violations == ["bad.png"]
    assert not check.ready_for_submission


@pytest.mark.parametrize("symlink", [False, True])
def test_targets_outside_workspace_cannot_run(tmp_path, symlink):
    workspace, outputs = tmp_path / "workspace", tmp_path / "outputs"
    workspace.mkdir()
    outputs.mkdir()
    outside = tmp_path / "test_outside.py"
    outside.write_text("def test_external(): assert False\n")
    target = str(outside)
    if symlink:
        (workspace / "test_link.py").symlink_to(outside)
        target = "test_link.py"
    result = subprocess.run(
        [sys.executable, str(RUNNER), target], capture_output=True, text=True, timeout=5,
        env={**os.environ, "CODING_AGENT_WORKSPACE": str(workspace),
             "CODING_AGENT_SELF_TEST_ROOT": str(outputs)}, check=False,
    )
    assert result.returncode == 2 and "inside the workspace" in result.stderr
    assert not list(outputs.iterdir())
