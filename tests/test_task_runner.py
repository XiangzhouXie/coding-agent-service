"""Stage notifications and result usage use the same saved workflow artifacts."""

import json

import pytest

from coding_agent.execution import container_limits
from coding_agent.task_runner import collect_usage


def test_smoke_usage_is_explicitly_zero_and_model_usage_sums_all_saved_roles(tmp_path):
    run, trace = tmp_path / "run", tmp_path / "traces"
    (run / "attempts/01").mkdir(parents=True)
    trace.mkdir()
    (trace / "planner.json").write_text(json.dumps([{"usage": {
        "prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12,
    }}]))
    (run / "attempts/01/trajectory.json").write_text(json.dumps({"messages": [
        {"role": "assistant", "extra": {"response": {"usage": {
            "prompt_tokens": 20, "completion_tokens": 3, "total_tokens": 23,
        }}}},
    ]}))
    usage = collect_usage(run, trace, "model")
    assert usage["total_tokens"] == 35 and usage["recorded_responses"] == 2
    assert collect_usage(run, trace, "smoke")["total_tokens"] == 0


def test_missing_response_usage_is_not_claimed_complete(tmp_path):
    trace = tmp_path / "traces"
    trace.mkdir()
    (trace / "failed.json").write_text('[{"usage":null}]')
    assert collect_usage(tmp_path / "run", trace, "model")["missing_recorded_usage"]


def test_only_backend_job_processes_add_container_owner_label(monkeypatch):
    monkeypatch.delenv("CODING_AGENT_TASK_ID", raising=False)
    assert "--label" not in container_limits()
    task_id = "tsk_" + "b" * 32
    monkeypatch.setenv("CODING_AGENT_TASK_ID", task_id)
    assert container_limits()[-2:] == ["--label", f"coding-agent.task-id={task_id}"]
    monkeypatch.setenv("CODING_AGENT_TASK_ID", "arbitrary-filter")
    with pytest.raises(ValueError):
        container_limits()
