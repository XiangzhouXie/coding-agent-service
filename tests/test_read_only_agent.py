"""Check bounded file reading and recovery from non-JSON final replies."""

import json

import httpx
import litellm
import pytest
from openai import APIError

from coding_agent.read_only_agent import (
    ReadOnlyAgentError,
    execute_read_only_tool,
    list_files,
    read_file,
    run_read_only_agent,
    search_file,
)
from coding_agent.schemas import RepairPlan


def test_read_only_agent_requests_json_after_prose(monkeypatch, tmp_path):
    replies = iter(["I have finished reviewing.", '{"verdict": "inconclusive"}'])

    def complete(**kwargs):
        return litellm.ModelResponse(choices=[{
            "message": {"role": "assistant", "content": next(replies)},
            "finish_reason": "stop",
        }])

    monkeypatch.setattr(litellm, "completion", complete)
    messages = [{"role": "system", "content": "Return a JSON object."}]
    result = run_read_only_agent(messages, workspace=tmp_path, model_name="test/model")
    assert json.loads(result) == {"verdict": "inconclusive"}
    assert "JSON" in messages[-1]["content"]


def test_read_only_agent_reserves_last_call_for_final_result(monkeypatch, tmp_path):
    (tmp_path / "source.py").write_text("answer = 42\n")
    calls = []

    def complete(**kwargs):
        calls.append(kwargs)
        if kwargs.get("tool_choice") == "none":
            return litellm.ModelResponse(choices=[{
                "message": {"role": "assistant", "content": '{"summary": "done"}'},
                "finish_reason": "stop",
            }])
        return litellm.ModelResponse(choices=[{
            "message": {
                "role": "assistant", "content": None,
                "tool_calls": [{
                    "id": f"read-{len(calls)}", "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path": "source.py"}'},
                }],
            },
            "finish_reason": "tool_calls",
        }])

    monkeypatch.setattr(litellm, "completion", complete)
    result = run_read_only_agent(
        [{"role": "system", "content": "Read the source, then return JSON."}],
        workspace=tmp_path, model_name="test/model",
    )
    assert json.loads(result) == {"summary": "done"}
    assert len(calls) == 8
    assert calls[-1]["response_format"] == {"type": "json_object"}


def test_balance_error_is_reported_without_more_requests(monkeypatch, tmp_path):
    calls = []

    def complete(**kwargs):
        calls.append(kwargs)
        raise APIError(
            "Insufficient Balance", request=httpx.Request("POST", "https://example.invalid"),
            body=None,
        )

    monkeypatch.setattr(litellm, "completion", complete)
    with pytest.raises(ReadOnlyAgentError, match="余额不足"):
        run_read_only_agent([], workspace=tmp_path, model_name="test/model")
    assert len(calls) == 1


def test_tool_reads_are_paged_but_direct_reads_keep_full_content(tmp_path):
    text = "".join(f"line {number}\n" for number in range(1, 501))
    (tmp_path / "source.py").write_text(text)
    assert read_file(tmp_path, "source.py") == text
    first = execute_read_only_tool(tmp_path, "read_file", '{"path": "source.py"}')
    later = execute_read_only_tool(
        tmp_path, "read_file", '{"path": "source.py", "start_line": 201}',
    )
    assert "line 200\n" in first and "line 201\n" not in first
    assert "line 201\n" in later and "line 400\n" in later and "line 401\n" not in later
    oversized = execute_read_only_tool(tmp_path, "read_file", '{"path": "source.py", "end_line": 500}')
    assert "line 200\n" in oversized and "line 201\n" not in oversized
    assert "next_start_line=201" in oversized


@pytest.mark.parametrize(("start", "end"), [(90, 330), (100, 300)])
def test_observed_reviewer_ranges_return_a_bounded_page_instead_of_wasting_a_tool_call(
    tmp_path, start, end,
):
    (tmp_path / "code.py").write_text("".join(f"source {n}\n" for n in range(1, 501)))
    page = execute_read_only_tool(tmp_path, "read_file", json.dumps({
        "path": "code.py", "start_line": start, "end_line": end,
    }))
    assert f"lines {start}-{start + 199}\n" in page
    assert f"source {start + 199}\n" in page and f"source {start + 200}\n" not in page
    assert f"next_start_line={start + 200}" in page


def test_character_bound_continuation_has_no_silently_skipped_complete_lines(tmp_path):
    lines = [f"{n:04d}:" + "x" * 95 + "\n" for n in range(1, 151)]
    (tmp_path / "wide.py").write_text("".join(lines))
    page = execute_read_only_tool(tmp_path, "read_file", '{"path":"wide.py"}')
    assert "lines 1-79\n" in page and "next_start_line=80" in page
    assert lines[78] in page and lines[79] not in page
    rest = execute_read_only_tool(tmp_path, "read_file", '{"path":"wide.py","start_line":80}')
    assert lines[79] in rest and lines[-1] in rest and "next_start_line=null" in rest


def test_single_long_line_is_explicitly_partial_and_eof_does_not_invent_a_range(tmp_path):
    (tmp_path / "long.py").write_text("x" * 9000 + "\ntail\n")
    page = execute_read_only_tool(tmp_path, "read_file", '{"path":"long.py"}')
    assert "line 1 (partial)" in page and "remaining characters omitted" in page
    assert "x" * 8000 in page and "x" * 8001 not in page
    eof = execute_read_only_tool(tmp_path, "read_file", '{"path":"long.py","start_line":3}')
    assert "no content" in eof and "next_start_line=null" in eof


@pytest.mark.parametrize(("start", "end"), [(0, 10), (True, 10), (1, False), (4, 3), ("1", 10)])
def test_paging_tolerance_does_not_allow_invalid_numbers_or_paths(tmp_path, start, end):
    (tmp_path / "code.py").write_text("safe\n")
    with pytest.raises(ValueError):
        execute_read_only_tool(tmp_path, "read_file", json.dumps({
            "path": "code.py", "start_line": start, "end_line": end,
        }))
    with pytest.raises(ValueError):
        execute_read_only_tool(tmp_path, "read_file", '{"path":"../outside.py","end_line":999}')


def test_directory_pagination_and_external_links(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    for index in range(105):
        (root / f"file-{index:03d}.py").write_text("pass\n")
    first = json.loads(list_files(root))
    second = json.loads(list_files(root, offset=first["next_offset"]))
    assert len(first["entries"]) == 100 and len(second["entries"]) == 5
    assert second["next_offset"] is None
    (root / "outside").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        list_files(root, "outside")


def test_schema_errors_are_sent_back_within_the_same_budget(monkeypatch, tmp_path):
    replies = iter(['{"target_files": ["code.py"]}', json.dumps({
        "target_files": ["code.py"], "steps": ["修复"], "checks": ["检查空值"],
    })])

    def complete(**kwargs):
        return litellm.ModelResponse(choices=[{
            "message": {"role": "assistant", "content": next(replies)}, "finish_reason": "stop",
        }])

    monkeypatch.setattr(litellm, "completion", complete)
    messages = [{"role": "system", "content": "Return RepairPlan JSON."}]
    result = run_read_only_agent(
        messages, workspace=tmp_path, model_name="test/model", result_model=RepairPlan,
    )
    assert RepairPlan.model_validate_json(result).target_files == ["code.py"]
    assert "steps" in messages[-1]["content"] and "checks" in messages[-1]["content"]


def test_invalid_last_json_is_not_reported_as_a_tool_budget_error(monkeypatch, tmp_path):
    def complete(**kwargs):
        return litellm.ModelResponse(choices=[{
            "message": {"role": "assistant", "content": '{"steps": []"}'}, "finish_reason": "stop",
        }])

    monkeypatch.setattr(litellm, "completion", complete)
    with pytest.raises(ReadOnlyAgentError, match="JSON 输出无效"):
        run_read_only_agent([], workspace=tmp_path, model_name="test/model")


def test_search_locates_lines_without_returning_whole_file(tmp_path):
    (tmp_path / "source.py").write_text("noise\n" * 250 + "def target(): pass\n")
    result = json.loads(search_file(tmp_path, "source.py", "def target"))
    assert result == {"matches": [{"line": 251, "text": "def target(): pass"}]}
    with pytest.raises(ValueError):
        search_file(tmp_path, "../outside.py", "target")


def test_three_call_budget_keeps_tools_and_reserves_result_calls(monkeypatch, tmp_path):
    (tmp_path / "source.py").write_text("value = 1\n")
    calls = []

    def complete(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            assert "tool_choice" not in kwargs
            message = {"role": "assistant", "tool_calls": [{
                "id": "read", "type": "function",
                "function": {"name": "read_file", "arguments": '{"path":"source.py"}'},
            }]}
        else:
            assert kwargs["tool_choice"] == "none"
            assert "value = 1" in str(kwargs["messages"])
            message = {"role": "assistant", "content": '{"summary":"done"}'}
        return litellm.ModelResponse(choices=[{"message": message, "finish_reason": "stop"}])

    monkeypatch.setattr(litellm, "completion", complete)
    result = run_read_only_agent([], workspace=tmp_path, model_name="test/model", max_calls=3)
    assert json.loads(result) == {"summary": "done"} and len(calls) == 2


@pytest.mark.parametrize("limit", [0, 10, True])
def test_invalid_read_only_budgets_do_not_call_provider(monkeypatch, tmp_path, limit):
    def forbidden(**kwargs):
        raise AssertionError("invalid budget must not call provider")

    monkeypatch.setattr(litellm, "completion", forbidden)
    with pytest.raises(ReadOnlyAgentError, match="max_calls"):
        run_read_only_agent([], workspace=tmp_path, model_name="test/model", max_calls=limit)


def test_diagnostic_json_retries_cannot_exceed_three_requests(monkeypatch, tmp_path):
    calls = []

    def complete(**kwargs):
        calls.append(kwargs)
        return litellm.ModelResponse(choices=[{
            "message": {"role": "assistant", "content": "bad JSON"}, "finish_reason": "stop",
        }])

    monkeypatch.setattr(litellm, "completion", complete)
    with pytest.raises(ReadOnlyAgentError, match="JSON 输出无效"):
        run_read_only_agent([], workspace=tmp_path, model_name="test/model", max_calls=3)
    assert len(calls) == 3
