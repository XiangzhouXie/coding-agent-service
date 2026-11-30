"""The model sees the remaining budget, but limits and real submission still apply."""

import pytest
from minisweagent.exceptions import LimitsExceeded, TimeExceeded

from coding_agent.repair_agent import BudgetedRepairAgent


class RecordingModel:
    def __init__(self):
        self.inputs = []

    def format_message(self, **kwargs):
        return kwargs

    def query(self, messages):
        self.inputs.append(list(messages))
        return {"role": "assistant", "content": "still working", "extra": {}}


def test_budget_reminders_do_not_add_calls_or_fake_submission():
    model = RecordingModel()
    agent = BudgetedRepairAgent(
        model, object(), system_template="rules", instance_template="task", step_limit=15,
    )
    for _ in range(15):
        reply = agent.query()
        assert "exit_status" not in reply["extra"]
    reminders = [m["content"] for m in agent.messages if m["role"] == "user"]
    assert len(reminders) == 3
    assert "还剩 4 次" in reminders[0]
    assert "这是最后一次调用" in reminders[-1]
    assert "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in model.inputs[-1][-1]["content"]
    with pytest.raises(LimitsExceeded) as caught:
        agent.query()
    assert caught.value.messages[-1]["extra"]["limit_reason"] == "steps"
    assert agent.n_calls == len(model.inputs) == 15


def test_cost_and_time_limits_are_not_reported_as_step_exhaustion():
    model = RecordingModel()
    agent = BudgetedRepairAgent(
        model, object(), system_template="rules", instance_template="task", cost_limit=1,
    )
    agent.cost = 1
    with pytest.raises(LimitsExceeded) as cost_error:
        agent.query()
    assert cost_error.value.messages[-1]["extra"]["limit_reason"] == "cost"
    agent.cost = 0
    agent.config.wall_time_limit_seconds = 1
    agent._start_time -= 5
    with pytest.raises(TimeExceeded) as time_error:
        agent.query()
    assert time_error.value.messages[-1]["extra"]["limit_reason"] == "time"
    assert model.inputs == []
