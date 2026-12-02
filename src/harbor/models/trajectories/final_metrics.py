"""Final metrics model for ATIF trajectories."""

from pydantic import BaseModel, Field

from harbor.models.trajectories.metrics import CostUsd, ExtraMetrics, MetricCount


class FinalMetrics(BaseModel):
    """Aggregate statistics for the entire trajectory."""

    total_prompt_tokens: MetricCount | None = Field(
        default=None,
        description="Sum of all prompt tokens across all steps, including cached tokens",
    )
    total_completion_tokens: MetricCount | None = Field(
        default=None,
        description="Sum of all completion tokens across all steps",
    )
    total_cached_tokens: MetricCount | None = Field(
        default=None,
        description="Sum of all cached tokens across all steps",
    )
    total_cost_usd: CostUsd | None = Field(
        default=None,
        description="Total real monetary cost for the entire trajectory, including cost for subagents, if any",
    )
    total_steps: MetricCount | None = Field(
        default=None,
        description=(
            "Total number of steps. If not equivalent to the number of steps in the "
            "trajectory, must be documented in the root-level notes field."
        ),
    )
    extra: ExtraMetrics | None = Field(
        default=None,
        description="Custom aggregate metrics",
    )

    model_config = {"extra": "forbid"}
