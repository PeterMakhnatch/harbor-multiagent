import math

import pytest
from pydantic import ValidationError

from harbor.analyze.models import build_check_response_model
from harbor.cli.quality_checker.models import (
    CheckReport,
    QualityCheckModel,
    QualityCheckResult,
    Rubric,
    RubricCriterion,
    load_rubric,
)

pytestmark = pytest.mark.unit


def _criterion(name: str = "typos") -> dict[str, str]:
    return {
        "name": name,
        "description": "Whether there are any typos",
        "guidance": "Look for typos. PASS if none; FAIL if present.",
    }


@pytest.mark.parametrize(
    "value", ["", " ", "\t\n", "bad\x00text", "bad\x1btext", "bad\x7ftext"]
)
def test_quality_check_rejects_blank_or_control_character_explanations(value):
    with pytest.raises(ValidationError):
        QualityCheckModel(outcome="pass", explanation=value)


def test_quality_check_preserves_valid_multiline_explanation():
    explanation = (
        "First\u00a0line.\nSecond line with\ttabs, Windows\r\nnewlines, "
        "and \U0001f469\u200d\U0001f4bb."
    )

    check = QualityCheckModel(outcome="pass", explanation=explanation)

    assert check.explanation == explanation
    assert check.model_dump() == {"outcome": "pass", "explanation": explanation}


@pytest.mark.parametrize("field", ["description", "guidance"])
@pytest.mark.parametrize("value", ["", " \n", "bad\x00text"])
def test_rubric_rejects_invalid_human_text(field, value):
    with pytest.raises(ValidationError):
        RubricCriterion.model_validate({**_criterion(), field: value})


@pytest.mark.parametrize("field", ["task_name", "error"])
@pytest.mark.parametrize("value", ["", " \t", "bad\x1btext"])
def test_result_rejects_invalid_optional_text(field, value):
    with pytest.raises(ValidationError):
        QualityCheckResult.model_validate({field: value})


@pytest.mark.parametrize("value", ["line\nbreak", "line\rbreak", "line\tbreak"])
def test_task_name_rejects_multiline_separators(value):
    with pytest.raises(ValidationError):
        QualityCheckResult(task_name=value)


def test_result_preserves_valid_unicode_task_name_and_multiline_error():
    task_name = "Task\u00a0with spaces-and_underscores \U0001f469\u200d\U0001f4bb"
    error = "First failure line.\nSecond line with\ttabs and\r\nnewlines."
    result = QualityCheckResult(task_name=task_name, error=error)

    assert result.task_name == task_name
    assert result.error == error


def test_result_validates_task_name_assignment():
    result = QualityCheckResult()

    with pytest.raises(ValidationError):
        result.task_name = "bad\x00task"


@pytest.mark.parametrize(
    "name",
    [
        "",
        "has space",
        "has-hyphen",
        "has.dot",
        "path/name",
        "9leading_digit",
        "_private",
        "class",
        "model_dump",
        "model_validate",
    ],
)
def test_rejects_unsafe_criterion_and_check_identifiers(name):
    with pytest.raises(ValidationError):
        RubricCriterion.model_validate(_criterion(name))
    with pytest.raises(ValidationError):
        QualityCheckResult(
            checks={name: {"outcome": "pass", "explanation": "Valid explanation"}}
        )


def test_unicode_public_identifiers_work_in_structured_responses():
    rubric = Rubric(criteria=[_criterion("caf\u00e9"), _criterion("\u51c6\u5219")])
    response_model = build_check_response_model(rubric)
    payload = {
        name: {"outcome": "pass", "explanation": "Valid explanation"}
        for name in ("caf\u00e9", "\u51c6\u5219")
    }

    assert response_model.model_validate(payload).model_dump() == payload
    assert QualityCheckResult(checks=payload).checks.keys() == payload.keys()


def test_rejects_duplicate_criteria_instead_of_losing_response_fields():
    with pytest.raises(ValidationError, match="criterion names must be unique"):
        Rubric(criteria=[_criterion("duplicate"), _criterion("duplicate")])


def test_default_rubric_remains_valid():
    rubric = load_rubric()

    assert rubric.criteria
    assert len({criterion.name for criterion in rubric.criteria}) == len(
        rubric.criteria
    )


def test_structured_response_schema_and_output_keep_rubric_fields():
    rubric = Rubric(criteria=[_criterion("typos"), _criterion("pinned_deps")])
    response_model = build_check_response_model(rubric)
    payload = {
        "typos": {"outcome": "pass", "explanation": "No typos."},
        "pinned_deps": {"outcome": "fail", "explanation": "Unpinned."},
    }

    schema = response_model.model_json_schema()
    parsed = response_model.model_validate(payload)

    assert set(schema["properties"]) == {"typos", "pinned_deps"}
    assert parsed.model_dump() == payload


@pytest.mark.parametrize("cost", [0, 0.0, 1, 1.25])
def test_cost_accepts_nonnegative_finite_numbers(cost):
    result = QualityCheckResult(cost_usd=cost)

    assert result.cost_usd == cost
    assert math.isfinite(result.cost_usd)


@pytest.mark.parametrize(
    "cost", [-0.01, float("nan"), float("inf"), float("-inf"), True, False, "1.0"]
)
def test_cost_rejects_negative_nonfinite_boolean_and_string_values(cost):
    with pytest.raises(ValidationError):
        QualityCheckResult(cost_usd=cost)


def test_cost_remains_optional_and_report_total_is_preserved():
    report = CheckReport(
        results=[QualityCheckResult(), QualityCheckResult(cost_usd=0.25)]
    )

    assert report.results[0].cost_usd is None
    assert report.total_cost_usd == 0.25


@pytest.mark.parametrize(
    ("model", "payload"),
    [
        (QualityCheckModel, {"outcome": "pass", "explanation": "Valid"}),
        (RubricCriterion, _criterion()),
        (Rubric, {"criteria": [_criterion()]}),
        (QualityCheckResult, {"task_name": "valid-task"}),
        (CheckReport, {"results": []}),
    ],
)
def test_models_reject_unexpected_fields(model, payload):
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        model.model_validate({**payload, "unexpected": "value"})
