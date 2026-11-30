"""Verify explicit profile budgets and the real SDK/LiteLLM HTTP message round-trip."""

import json

import httpx
import litellm
import pytest
from minisweagent.models.litellm_model import LitellmModel

from coding_agent.model_profile import RepairModelProfile
from coding_agent.read_only_agent import run_read_only_agent


def test_default_request_exactly_preserves_non_thinking_baseline():
    profile = RepairModelProfile.from_env({})
    assert profile.request_kwargs("openai/deepseek-flash") == {
        "timeout": 60, "max_tokens": 2048, "max_retries": 0,
        "extra_body": {"thinking": {"type": "disabled"}},
    }


def test_enabled_profile_has_an_explicit_different_budget_and_override():
    profile = RepairModelProfile.from_env({"REPAIR_THINKING": "enabled"})
    kwargs = profile.request_kwargs("openai/deepseek-flash")
    assert kwargs["max_tokens"] == 8192
    assert kwargs["reasoning_effort"] == "high"
    assert kwargs["extra_body"]["thinking"]["type"] == "enabled"
    overridden = RepairModelProfile.from_env({
        "REPAIR_THINKING": "enabled", "REPAIR_REASONING_EFFORT": "low", "REPAIR_MAX_TOKENS": "4096",
    })
    assert overridden.max_tokens == 4096 and overridden.reasoning_effort == "low"


@pytest.mark.parametrize("values", [
    {"REPAIR_THINKING": "maybe"}, {"REPAIR_REASONING_EFFORT": "ultra"},
    {"REPAIR_MAX_TOKENS": "not-an-integer"}, {"REPAIR_MAX_TOKENS": "0"},
    {"REPAIR_MAX_TOKENS": "32769"},
])
def test_invalid_profiles_fail_before_provider_calls(values):
    with pytest.raises(RuntimeError, match="Repair推理配置无效"):
        RepairModelProfile.from_env(values)


def test_enabled_provider_scope_is_explicit_and_disabled_other_providers_stay_unchanged():
    enabled = RepairModelProfile.from_env({"REPAIR_THINKING": "enabled"})
    with pytest.raises(RuntimeError, match="只适配"):
        enabled.request_kwargs("openai/other-model")
    assert RepairModelProfile.from_env({}).request_kwargs("openai/other-model") == {
        "timeout": 60, "max_tokens": 2048, "max_retries": 0,
    }


def test_real_sdk_and_litellm_http_payload_preserves_all_previous_reasoning(monkeypatch):
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    monkeypatch.setenv("MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT", "1")
    requests = []

    def offline_send(self, request, **kwargs):
        assert request.url.host == "offline.deepseek.invalid"
        body = json.loads(request.content)
        requests.append(body)
        index = len(requests)
        return httpx.Response(200, request=request, json={
            "id": f"offline-{index}", "object": "chat.completion", "created": 0,
            "model": "deepseek-flash",
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": "", "reasoning_content": f"synthetic-step-{index}",
                "tool_calls": [{"id": f"call-{index}", "type": "function", "function": {
                    "name": "bash", "arguments": '{"command":"pwd"}',
                }}],
            }}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
        })

    # No network transport runs: this intercepts the actual outgoing SDK request.
    monkeypatch.setattr(httpx.Client, "send", offline_send)
    kwargs = RepairModelProfile.from_env({"REPAIR_THINKING": "enabled"}).request_kwargs(
        "openai/deepseek-flash",
    )
    kwargs.update(api_key="offline-not-a-real-key", api_base="https://offline.deepseek.invalid/v1")
    model = LitellmModel(model_name="openai/deepseek-flash", cost_tracking="ignore_errors", model_kwargs=kwargs)
    messages = [
        {"role": "system", "content": "Use the test tool."},
        {"role": "user", "content": "Task."},
        {"role": "assistant", "content": "Earlier non-tool reply.", "reasoning_content": "synthetic-earlier"},
        {"role": "user", "content": "Continue."},
    ]
    for index in range(1, 4):
        reply = model.query(messages)
        assert reply["reasoning_content"] == f"synthetic-step-{index}"
        assert reply["extra"]["actions"][0]["command"] == "pwd"
        messages.append(reply)
        messages.extend(model.format_observation_messages(reply, [{
            "output": "offline observation", "returncode": 0, "exception_info": "",
        }]))
    assert len(requests) == 3
    for index, body in enumerate(requests):
        assert body["thinking"] == {"type": "enabled"}
        assert body["reasoning_effort"] == "high" and body["max_tokens"] == 8192
        assistants = [m for m in body["messages"] if m["role"] == "assistant"]
        assert [m["reasoning_content"] for m in assistants] == [
            "synthetic-earlier", *[f"synthetic-step-{i}" for i in range(1, index + 1)],
        ]
        assert all("extra" not in m for m in body["messages"])


def test_repair_profile_does_not_enable_thinking_for_read_only_roles(monkeypatch, tmp_path):
    monkeypatch.setenv("REPAIR_THINKING", "enabled")
    calls = []

    def complete(**kwargs):
        calls.append(kwargs)
        return litellm.ModelResponse(choices=[{
            "message": {"role": "assistant", "content": '{"summary":"offline"}'}, "finish_reason": "stop",
        }])

    monkeypatch.setattr(litellm, "completion", complete)
    run_read_only_agent([], workspace=tmp_path, model_name="openai/deepseek-flash", max_calls=1)
    assert calls[0]["extra_body"]["thinking"]["type"] == "disabled"
