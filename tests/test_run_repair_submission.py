"""Run the repair agent with fixed actions and a local disposable environment."""

import json
import shutil
import subprocess

import pytest

from coding_agent.baseline import load_practice_case
from coding_agent.repair import ScriptedModel, run_repair
from coding_agent.repair_environment import CheckedDockerEnvironment

FIXED = (
    "from urllib.parse import parse_qs\n\n"
    "def parse_query(query: str) -> dict[str, list[str]]:\n"
    "    return parse_qs(query, keep_blank_values=True)\n"
)


def local_sdk_setup(monkeypatch, tmp_path):
    practice = load_practice_case()
    source = tmp_path / "source"
    shutil.copytree(practice.source_dir, source)
    workspace = tmp_path / "workspace"
    shutil.copytree(source, workspace)
    case = practice.model_copy(update={"source_dir": source})
    output = tmp_path / "attempt"
    output.mkdir()

    # Only ScriptedModel's fixed cat/Python-edit/echo commands run on this temporary copy.
    def execute(self, action, **kwargs):
        proc = subprocess.run(
            ["bash", "-c", action["command"]], cwd=workspace,
            capture_output=True, text=True, timeout=10, check=False,
        )
        result = {"returncode": proc.returncode, "output": proc.stdout + proc.stderr}
        self._check_finished(result)
        return result

    monkeypatch.setattr(CheckedDockerEnvironment, "_start_container", lambda self: None)
    monkeypatch.setattr(CheckedDockerEnvironment, "execute", execute)
    return case, workspace, output


def test_repair_sends_opening_messages_as_plain_text(monkeypatch, tmp_path):
    case, workspace, output = local_sdk_setup(monkeypatch, tmp_path)
    system_text = "规则示例 {{ example }}"
    task = "修复 querykit.py。保留字面量 {{ value }}。"
    case = case.model_copy(update={"task": task})
    monkeypatch.setattr("coding_agent.repair.TEST_ENVIRONMENT_CONTEXT", system_text)

    result = run_repair(case, workspace, "unused-image", output, scripted=True)
    messages = json.loads(result.trajectory_path.read_text())["messages"]

    assert messages[0]["role"] == "system"
    assert system_text in messages[0]["content"]
    assert messages[1] == {"role": "user", "content": task}
    assert result.agent_exit["exit_status"] == "Submitted"


@pytest.mark.parametrize("already_fixed", [False, True])
def test_real_sdk_submission_check_uses_original_source_not_this_round_start(
    monkeypatch, tmp_path, already_fixed,
):
    case, workspace, output = local_sdk_setup(monkeypatch, tmp_path)
    if already_fixed:
        (workspace / "querykit.py").write_text(FIXED)
    result = run_repair(case, workspace, "unused-image", output, scripted=True)
    assert result.agent_exit["exit_status"] == "Submitted"
    assert result.candidate_check.ready_for_submission
    assert bool(result.patch) is not already_fixed
    assert result.agent_calls == 3
    assert result.token_usage.total_tokens == 0
    assert (workspace / "querykit.py").read_text() == FIXED
    assert (case.source_dir / "querykit.py").read_text() != FIXED
    assert (output / "submission-checks.json").is_file()


def test_real_sdk_rejects_an_existing_scope_violation_even_if_not_edited_this_round(
    monkeypatch, tmp_path,
):
    case, workspace, output = local_sdk_setup(monkeypatch, tmp_path)
    (case.source_dir / "notes.txt").write_text("original docs\n")
    (workspace / "notes.txt").write_text("changed docs\n")
    result = run_repair(case, workspace, "unused-image", output, scripted=True)
    assert result.agent_exit["exit_status"] == "SubmissionRejected"
    assert result.scope_violations == ["notes.txt"]
    assert not result.candidate_check.ready_for_submission
    assert (case.source_dir / "notes.txt").read_text() == "original docs\n"


def test_real_sdk_clears_new_bytecode_before_submission_check(monkeypatch, tmp_path):
    case, workspace, output = local_sdk_setup(monkeypatch, tmp_path)
    cache = workspace / "__pycache__/querykit.cpython-36.pyc"
    cache.parent.mkdir()
    cache.write_bytes(b"\xff\x00temporary bytecode")
    result = run_repair(case, workspace, "unused-image", output, scripted=True)
    assert result.agent_exit["exit_status"] == "Submitted"
    assert result.candidate_check.ready_for_submission
    assert not cache.exists()
    events = json.loads((output / "generated-artifacts.json").read_text())
    assert events == [{"stage": "pre_submit", "removed_paths": ["__pycache__/querykit.cpython-36.pyc"]}]


def test_real_repair_branch_uses_and_records_profile_without_any_provider_call(monkeypatch, tmp_path):
    case, workspace, output = local_sdk_setup(monkeypatch, tmp_path)
    monkeypatch.setenv("MODEL_NAME", "openai/deepseek-flash")
    monkeypatch.setenv("REPAIR_THINKING", "enabled")
    monkeypatch.setenv("REPAIR_MAX_TOKENS", "4096")
    monkeypatch.setenv("REPAIR_REASONING_EFFORT", "high")
    configured = []

    def offline_model(**kwargs):
        configured.append(kwargs)
        return ScriptedModel()

    monkeypatch.setattr("minisweagent.models.litellm_model.LitellmModel", offline_model)
    result = run_repair(case, workspace, "unused-image", output, scripted=False)
    assert result.agent_exit["exit_status"] == "Submitted"
    assert configured[0]["model_kwargs"]["extra_body"]["thinking"]["type"] == "enabled"
    assert configured[0]["model_kwargs"]["max_tokens"] == 4096
    record = json.loads((output / "repair-model-profile.json").read_text())
    assert record["thinking"] == "enabled" and record["max_tokens"] == 4096
    assert "api_key" not in record and "OPENAI_API_KEY" not in record


def test_real_sdk_exposes_self_test_tool_and_separate_output_mount(monkeypatch, tmp_path):
    case, workspace, output = local_sdk_setup(monkeypatch, tmp_path)

    class InspectInstructions(ScriptedModel):
        def query(self, messages, **kwargs):
            assert "/opt/coding-agent-tools/self_test.py" in messages[0]["content"]
            return super().query(messages, **kwargs)

    monkeypatch.setattr("coding_agent.repair.ScriptedModel", InspectInstructions)
    result = run_repair(case, workspace, "unused-image", output, scripted=True)
    assert result.agent_exit["exit_status"] == "Submitted"
    config = json.loads((output / "trajectory.json").read_text())["info"]["config"]["environment"]
    assert config["env"]["CODING_AGENT_SELF_TEST_ROOT"] == "/self-tests"
    assert f"{output / 'self-tests'}:/self-tests:rw" in config["run_args"]
    assert (output / "self-tests").is_dir() and not (workspace / "self-tests").exists()
