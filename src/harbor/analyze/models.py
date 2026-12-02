import math
import unicodedata
from collections.abc import Iterable
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, Field, create_model

from harbor.cli.quality_checker.models import (
    QualityCheckModel,
    QualityCheckResult,
    Rubric,
    load_rubric,
)


def _validate_identifier(value: str) -> str:
    if any(unicodedata.category(char) == "Cc" for char in value):
        raise ValueError("Identifiers must not contain control characters")
    return value


def _validate_prose(value: str) -> str:
    if any(
        unicodedata.category(char) == "Cc" and char not in "\t\n\r" for char in value
    ):
        raise ValueError("Text must not contain unsafe control characters")
    return value


def _validate_check(value: QualityCheckModel) -> QualityCheckModel:
    _validate_prose(value.explanation)
    return value


_Identifier = Annotated[str, AfterValidator(_validate_identifier)]
_Prose = Annotated[str, AfterValidator(_validate_prose)]
_Check = Annotated[QualityCheckModel, AfterValidator(_validate_check)]
_Cost = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class AnalyzeResult(BaseModel):
    """Result of analyzing a single trial.

    Contains a prose summary and rubric-driven checks.
    Default rubric evaluates reward_hacking and task_specification.
    Custom rubrics can add or replace criteria.
    """

    trial_name: _Identifier
    summary: _Prose
    checks: dict[_Identifier, _Check]
    estimated_cost_usd: _Cost | None = None

    def get_check_outcome(self, name: str) -> str:
        """Get the outcome string for a check, handling enum values."""
        check = self.checks.get(name)
        if check is None:
            return ""
        outcome = check.outcome
        return outcome.value if hasattr(outcome, "value") else str(outcome)

    def format_checks_text(self) -> str:
        """Format checks as plain text for aggregation prompts."""
        lines = []
        for name, check in self.checks.items():
            outcome = (
                check.outcome.value
                if hasattr(check.outcome, "value")
                else str(check.outcome)
            )
            lines.append(f"    {name}: {outcome} — {check.explanation}")
        return "\n".join(lines)


class JobAnalyzeResult(BaseModel):
    """Result of analyzing all trials in a job directory.

    Contains per-trial results and an aggregate job-level summary.
    """

    job_summary: _Prose
    trials: list[AnalyzeResult]
    estimated_total_cost_usd: _Cost | None = None


def sum_estimated_cost_usd(values: Iterable[float | None]) -> float | None:
    """Sum recorded estimates; return None if absent or not representable."""
    costs = (value for value in values if value is not None)
    first = next(costs, None)
    if first is None:
        return None
    total = sum(costs, first)
    return total if math.isfinite(total) else None


def job_estimated_analyze_cost_usd(job_result: JobAnalyzeResult) -> float | None:
    """Estimated analyze cost for a job, including aggregation when recorded."""
    if job_result.estimated_total_cost_usd is not None:
        return job_result.estimated_total_cost_usd
    return sum_estimated_cost_usd(
        trial.estimated_cost_usd for trial in job_result.trials
    )


def build_criteria_guidance(rubric: Rubric) -> str:
    """Build criteria guidance text from rubric."""
    return "\n".join(f"- {c.name}: {c.guidance}" for c in rubric.criteria)


def _check_response_fields(rubric: Rubric) -> dict[str, Any]:
    return {_validate_identifier(c.name): (_Check, ...) for c in rubric.criteria}


def build_check_response_model(rubric: Rubric) -> type[BaseModel]:
    """Build a Pydantic model for check structured output from rubric criteria."""
    return create_model(
        "QualityCheckResponse", __base__=BaseModel, **_check_response_fields(rubric)
    )


def build_analyze_response_model(rubric: Rubric) -> type[BaseModel]:
    """Build a Pydantic model for analyze output (summary + per-criterion checks)."""
    checks_model = create_model("AnalyzeResultChecks", **_check_response_fields(rubric))
    return create_model(
        "AnalyzeResultResponse",
        summary=(_Prose, ...),
        checks=(checks_model, ...),
    )


class AnalyzeReportResult(BaseModel):
    """One trial's analysis within a report (or an error if it failed)."""

    trial_name: _Identifier | None = None
    summary: _Prose | None = None
    checks: dict[_Identifier, _Check] = Field(default_factory=dict)
    cost_usd: _Cost | None = None
    error: _Prose | None = None


class AnalyzeReport(BaseModel):
    """Result of analyzing one or more trials (one AnalyzeReportResult per trial)."""

    results: list[AnalyzeReportResult]

    @property
    def total_cost_usd(self) -> float | None:
        return sum_estimated_cost_usd(r.cost_usd for r in self.results)


__all__ = [
    "AnalyzeReport",
    "AnalyzeReportResult",
    "AnalyzeResult",
    "JobAnalyzeResult",
    "job_estimated_analyze_cost_usd",
    "sum_estimated_cost_usd",
    "QualityCheckModel",
    "QualityCheckResult",
    "Rubric",
    "build_analyze_response_model",
    "build_check_response_model",
    "build_criteria_guidance",
    "load_rubric",
]
