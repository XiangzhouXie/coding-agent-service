"""Explicit Repair-only inference settings; the default preserves the old request."""

import os
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, Field, ValidationError


class RepairModelProfile(BaseModel):
    thinking: Literal["disabled", "enabled"] = "disabled"
    reasoning_effort: Literal["low", "high", "max"] = "high"
    # This application bounds an experimental response, not the provider's API limit.
    max_tokens: int = Field(default=2048, ge=1, le=32768, strict=True)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "RepairModelProfile":
        values = os.environ if environ is None else environ
        thinking = values.get("REPAIR_THINKING", "disabled").strip().lower()
        default_tokens = "8192" if thinking == "enabled" else "2048"
        try:
            return cls(
                thinking=thinking,
                reasoning_effort=values.get("REPAIR_REASONING_EFFORT", "high").strip().lower(),
                max_tokens=int(values.get("REPAIR_MAX_TOKENS", default_tokens)),
            )
        except (ValueError, ValidationError) as exc:
            raise RuntimeError(
                "Repair推理配置无效：REPAIR_THINKING为disabled/enabled，"
                "REPAIR_REASONING_EFFORT为low/high/max，REPAIR_MAX_TOKENS为1..32768整数。"
            ) from exc

    def request_kwargs(self, model_name: str) -> dict:
        deepseek_route = model_name.startswith("openai/deepseek")
        if self.thinking == "enabled" and not deepseek_route:
            raise RuntimeError("本项目的Repair思考配置目前只适配openai/deepseek路由。")
        kwargs = {"timeout": 60, "max_tokens": self.max_tokens, "max_retries": 0}
        if deepseek_route:
            kwargs["extra_body"] = {"thinking": {"type": self.thinking}}
            if self.thinking == "enabled":
                kwargs["reasoning_effort"] = self.reasoning_effort
                # This LiteLLM version doesn't recognize DeepSeek Flash's reasoning
                # capability on the OpenAI-compatible route; explicitly pass it on.
                kwargs["allowed_openai_params"] = ["reasoning_effort"]
        return kwargs
