"""Run the repair agent with plain opening messages and budget reminders."""

from minisweagent.agents.default import DefaultAgent
from minisweagent.exceptions import FormatError, InterruptAgentFlow, LimitsExceeded, TimeExceeded


class BudgetedRepairAgent(DefaultAgent):
    def __init__(self, model, env, *, instance_template: str = "", **kwargs):
        # The SDK config requires this field. The user message uses the task directly.
        super().__init__(model, env, instance_template=instance_template, **kwargs)

    def run(self, task: str = "", **kwargs) -> dict:
        system_text = self.config.system_template
        self.messages = [
            self.model.format_message(role="system", content=system_text),
            self.model.format_message(role="user", content=task),
        ]

        # Keep the context available to the SDK's tool observation formatter.
        self.extra_template_vars["task"] = task
        self.extra_template_vars.update(kwargs)

        while True:
            try:
                self.step()
                self.n_consecutive_format_errors = 0
            except FormatError as exc:
                self.cost += exc.messages[0].get("extra", {}).get("cost", 0.0)
                self.n_consecutive_format_errors += 1
                self.add_messages(*exc.messages)
                limit = self.config.max_consecutive_format_errors
                if 0 < limit <= self.n_consecutive_format_errors:
                    self.add_messages({
                        "role": "exit",
                        "content": "RepeatedFormatError",
                        "extra": {"exit_status": "RepeatedFormatError", "submission": ""},
                    })
            except InterruptAgentFlow as exc:
                self.add_messages(*exc.messages)
            except Exception as exc:
                self.handle_uncaught_exception(exc)
                raise
            finally:
                self.save(self.config.output_path)

            if self.messages[-1].get("role") == "exit":
                return self.messages[-1].get("extra", {})

    def query(self) -> dict:
        remaining = self.config.step_limit - self.n_calls
        if self.config.step_limit > 0 and remaining in {4, 2, 1}:
            instruction = (
                f"运行器提醒：本轮还剩 {remaining} 次模型调用，包含本次。"
                "请停止大范围阅读或运行整套测试，优先完成最小修复。"
                "计划是待核对的建议，若与实际源码或报错矛盾，应调整方案。"
                "独立验收会判断正确性，提交候选不代表测试通过。"
            )
            if remaining == 1:
                instruction += (
                    "这是最后一次调用。若已有可提交的修改，请只调用终端："
                    "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT。"
                    "没有修复时不要声称完成。"
                )
            self.add_messages(self.model.format_message(role="user", content=instruction))
        try:
            return super().query()
        except LimitsExceeded as exc:
            reason = "time" if isinstance(exc, TimeExceeded) else "steps"
            if 0 < self.config.cost_limit <= self.cost:
                reason = "cost"
            exc.messages[-1].setdefault("extra", {})["limit_reason"] = reason
            raise
