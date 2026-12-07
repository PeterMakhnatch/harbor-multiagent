import json
import keyword
import tomllib
import unicodedata
from enum import Enum
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


def _text(value: str, allowed: str = "\n\r\t") -> str:
    if not value.strip() or any(
        unicodedata.category(char) == "Cc" and char not in allowed for char in value
    ):
        raise ValueError("text must be nonblank and contain no control characters")
    return value


def _identifier(value: str) -> str:
    if not value.isidentifier() or value.startswith("_"):
        raise ValueError("invalid criterion identifier")
    if keyword.iskeyword(value) or hasattr(BaseModel, value):
        raise ValueError("invalid or reserved identifier")
    return value


class CheckOutcome(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    NOT_APPLICABLE = "not_applicable"


class QualityCheckModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    explanation: Annotated[str, AfterValidator(_text)]
    outcome: CheckOutcome


class RubricCriterion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, AfterValidator(_identifier)]
    description: Annotated[str, AfterValidator(_text)]
    guidance: Annotated[str, AfterValidator(_text)]


class Rubric(BaseModel):
    model_config = ConfigDict(extra="forbid")
    criteria: list[RubricCriterion]

    @model_validator(mode="after")
    def validate_unique_names(self):
        if len({c.name for c in self.criteria}) != len(self.criteria):
            raise ValueError("criterion names must be unique")
        return self


class QualityCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)
    checks: dict[Annotated[str, AfterValidator(_identifier)], QualityCheckModel] = (
        Field(default_factory=dict)
    )
    cost_usd: float | None = Field(default=None, strict=True, ge=0, allow_inf_nan=False)
    task_name: Annotated[str, AfterValidator(lambda s: _text(s, ""))] | None = None
    error: Annotated[str, AfterValidator(_text)] | None = None


class CheckReport(BaseModel):
    """Result of checking one or more tasks (one QualityCheckResult per task)."""

    model_config = ConfigDict(extra="forbid")
    results: list[QualityCheckResult]

    @property
    def total_cost_usd(self) -> float | None:
        costs = [r.cost_usd for r in self.results if r.cost_usd is not None]
        return sum(costs) if costs else None


DEFAULT_RUBRIC_PATH = Path(__file__).parent / "default-rubric.toml"


def load_rubric(path: Path | None = None) -> Rubric:
    """Load a rubric from a TOML, YAML, or JSON file. Uses the default rubric if no path is given."""
    rubric_path = path if path is not None else DEFAULT_RUBRIC_PATH
    text = rubric_path.read_text()
    suffix = rubric_path.suffix.lower()

    if suffix == ".toml":
        data = tomllib.loads(text)
    elif suffix in (".yaml", ".yml"):
        data = yaml.safe_load(text)
    elif suffix == ".json":
        data = json.loads(text)
    else:
        raise ValueError(
            f"Unsupported rubric format '{suffix}'. Use .toml, .yaml, .yml, or .json."
        )

    return Rubric.model_validate(data)
