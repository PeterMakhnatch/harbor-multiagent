from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from harbor.models.metric.type import MetricType


class MetricConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: MetricType = Field(default=MetricType.MEAN)
    kwargs: dict[str, Any] = Field(default_factory=dict)
