from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from harbor.models.agent.rollout_detail import RolloutDetail
from harbor.models.metric.usage_info import CostUsd, TokenCount


class ModelUsage(BaseModel):
    """Token usage and cost attributed to a single model.

    Field semantics mirror the totals on ``AgentContext``: ``n_input_tokens``
    includes cached tokens.
    """

    model_config = ConfigDict(validate_assignment=True)

    n_input_tokens: TokenCount = 0
    n_cache_tokens: TokenCount = 0
    n_output_tokens: TokenCount = 0
    cost_usd: CostUsd | None = None


class AgentContext(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    n_input_tokens: TokenCount | None = Field(
        default=None, description="The number of input tokens used including cache."
    )
    n_cache_tokens: TokenCount | None = Field(
        default=None, description="The number of cache tokens used."
    )
    n_output_tokens: TokenCount | None = Field(
        default=None, description="The number of output tokens used."
    )
    cost_usd: CostUsd | None = Field(
        default=None, description="The cost in USD for the agent execution."
    )
    model_usage: dict[str, ModelUsage] | None = Field(
        default=None,
        description=(
            "Token usage and cost broken down by model name as reported by the "
            "agent, including subagents. Backfilled from the ATIF trajectory "
            "when the agent does not populate it."
        ),
    )
    rollout_details: list[RolloutDetail] | None = Field(
        default=None,
        description=(
            "Detailed information about each rollout trajectory including token IDs, "
            "loss masks, and logprobs. Each element represents one trajectory. For a "
            "linear chat history, there is only one rollout trajectory."
        ),
    )
    metadata: dict[str, Any] | None = Field(
        default=None, description="Additional metadata about the agent execution."
    )

    def is_empty(self) -> bool:
        return all(value is None for value in self.model_dump().values())
