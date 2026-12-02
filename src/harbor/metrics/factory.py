from typing import Any

from harbor.metrics.base import BaseMetric
from harbor.metrics.max import Max
from harbor.metrics.mean import Mean
from harbor.metrics.min import Min
from harbor.metrics.sum import Sum
from harbor.metrics.uv_script import UvScript
from harbor.models.metric.type import MetricType


class MetricFactory:
    _METRIC_MAP: dict[str, type[BaseMetric[Any]]] = {
        MetricType.SUM: Sum,
        MetricType.MIN: Min,
        MetricType.MAX: Max,
        MetricType.MEAN: Mean,
        MetricType.UV_SCRIPT: UvScript,
    }

    @classmethod
    def create_metric(
        cls,
        metric_type: MetricType | str,
        **kwargs,
    ) -> BaseMetric[Any]:
        """
        Create a metric from a metric type.

        Args:
            metric_type: A registered metric type or its string value.
            **kwargs: Additional keyword arguments to pass to the metric constructor.

        Returns:
            BaseMetric: The created metric.

        Raises:
            ValueError: If the metric type or its constructor arguments are invalid.
        """
        if not isinstance(metric_type, str):
            raise ValueError(
                f"Unsupported metric type: expected a string, got {metric_type!r}"
            )
        try:
            metric_class = cls._METRIC_MAP[metric_type]
        except (KeyError, TypeError):
            raise ValueError(f"Unsupported metric type: {metric_type!r}") from None

        try:
            return metric_class(**kwargs)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Invalid constructor arguments for metric {metric_type!r}: {exc}"
            ) from exc
