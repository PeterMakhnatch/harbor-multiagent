import pytest
from pydantic import ValidationError

from harbor.analyze.models import (
    AnalyzeReport,
    AnalyzeReportResult,
    AnalyzeResult,
    JobAnalyzeResult,
    QualityCheckModel,
    Rubric,
    build_analyze_response_model,
    build_check_response_model,
    job_estimated_analyze_cost_usd,
    sum_estimated_cost_usd,
)


class TestAnalyzeResult:
    @pytest.mark.unit
    def test_valid_with_checks(self):
        result = AnalyzeResult(
            trial_name="trial-1",
            summary="Agent solved the task",
            checks={
                "reward_hacking": QualityCheckModel(
                    outcome="pass", explanation="No hack indicators"
                ),
                "task_specification": QualityCheckModel(
                    outcome="pass", explanation="Instructions sufficient"
                ),
            },
        )
        assert result.trial_name == "trial-1"
        assert len(result.checks) == 2

    @pytest.mark.unit
    def test_checks_required(self):
        with pytest.raises(ValidationError):
            AnalyzeResult(
                trial_name="trial-1",
                summary="Test",
            )

    @pytest.mark.unit
    def test_model_dump_roundtrip(self):
        original = AnalyzeResult(
            trial_name="trial-rt",
            summary="Roundtrip test",
            checks={
                "reward_hacking": QualityCheckModel(
                    outcome="fail", explanation="Agent modified test files"
                ),
                "progress": QualityCheckModel(
                    outcome="not_applicable",
                    explanation="Agent cheated, progress not meaningful",
                ),
            },
        )
        dumped = original.model_dump()
        restored = AnalyzeResult.model_validate(dumped)
        assert restored == original

    @pytest.mark.unit
    def test_checks_with_all_outcomes(self):
        result = AnalyzeResult(
            trial_name="trial-all",
            summary="Test all outcomes",
            checks={
                "criterion_pass": QualityCheckModel(
                    outcome="pass", explanation="Passed"
                ),
                "criterion_fail": QualityCheckModel(
                    outcome="fail", explanation="Failed"
                ),
                "criterion_na": QualityCheckModel(
                    outcome="not_applicable", explanation="N/A"
                ),
            },
        )
        assert result.checks["criterion_pass"].outcome == "pass"
        assert result.checks["criterion_fail"].outcome == "fail"
        assert result.checks["criterion_na"].outcome == "not_applicable"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("model", "data", "field"),
    [
        (
            AnalyzeResult,
            {"trial_name": "trial", "summary": "ok", "checks": {}},
            "estimated_cost_usd",
        ),
        (
            JobAnalyzeResult,
            {"job_summary": "ok", "trials": []},
            "estimated_total_cost_usd",
        ),
        (AnalyzeReportResult, {}, "cost_usd"),
    ],
)
@pytest.mark.parametrize("cost", [-0.01, float("nan"), float("inf"), -float("inf")])
def test_rejects_invalid_costs(model, data, field, cost):
    with pytest.raises(ValidationError) as exc_info:
        model.model_validate({**data, field: cost})
    assert exc_info.value.errors()[0]["loc"] == (field,)


@pytest.mark.unit
@pytest.mark.parametrize("cost", [None, 0.0, 0.25])
def test_costs_accept_none_zero_and_positive(cost):
    result = AnalyzeResult(
        trial_name="trial", summary="ok", checks={}, estimated_cost_usd=cost
    )
    job = JobAnalyzeResult(
        job_summary="ok", trials=[result], estimated_total_cost_usd=cost
    )
    report_result = AnalyzeReportResult(cost_usd=cost)
    assert result.estimated_cost_usd == cost
    assert job.estimated_total_cost_usd == cost
    assert report_result.cost_usd == cost


@pytest.mark.unit
@pytest.mark.parametrize(
    ("costs", "expected"),
    [
        ([], None),
        ([None, None], None),
        ([None, 0.0], 0.0),
        ([None, 0.25, 0.5], 0.75),
        ([1e308, 1e308], None),
    ],
)
def test_aggregate_costs(costs, expected):
    report = AnalyzeReport(
        results=[AnalyzeReportResult(cost_usd=cost) for cost in costs]
    )
    job = JobAnalyzeResult(
        job_summary="ok",
        trials=[
            AnalyzeResult(
                trial_name=f"trial-{i}",
                summary="ok",
                checks={},
                estimated_cost_usd=cost,
            )
            for i, cost in enumerate(costs)
        ],
    )
    assert sum_estimated_cost_usd(iter(costs)) == expected
    assert report.total_cost_usd == expected
    assert job_estimated_analyze_cost_usd(job) == expected
    assert "total_cost_usd" not in report.model_dump()


@pytest.mark.unit
def test_explicit_job_cost_takes_precedence_over_trial_costs():
    job = JobAnalyzeResult(
        job_summary="ok",
        trials=[
            AnalyzeResult(
                trial_name="trial", summary="ok", checks={}, estimated_cost_usd=1.0
            )
        ],
        estimated_total_cost_usd=0.0,
    )
    assert job_estimated_analyze_cost_usd(job) == 0.0


@pytest.mark.unit
@pytest.mark.parametrize("model", [AnalyzeResult, AnalyzeReportResult])
@pytest.mark.parametrize("control", ["\x00", "\x1b", "\x7f", "\x85", "\t", "\n", "\r"])
def test_rejects_control_characters_in_identifiers_and_check_names(model, control):
    check = QualityCheckModel(outcome="pass", explanation="ok")
    with pytest.raises(ValidationError):
        model(trial_name=f"trial{control}", summary="ok", checks={"criterion": check})
    with pytest.raises(ValidationError):
        model(trial_name="trial", summary="ok", checks={f"criterion{control}": check})


@pytest.mark.unit
@pytest.mark.parametrize("control", ["\x00", "\x1b", "\x7f", "\x85"])
def test_rejects_unsafe_control_characters_in_prose(control):
    text = f"before{control}after"
    with pytest.raises(ValidationError):
        AnalyzeResult(trial_name="trial", summary=text, checks={})
    with pytest.raises(ValidationError):
        JobAnalyzeResult(job_summary=text, trials=[])
    with pytest.raises(ValidationError):
        AnalyzeReportResult(summary=text)
    with pytest.raises(ValidationError):
        AnalyzeReportResult(error=text)


@pytest.mark.unit
@pytest.mark.parametrize("model", [AnalyzeResult, AnalyzeReportResult])
@pytest.mark.parametrize("control", ["\x00", "\x1b", "\x7f", "\x85"])
def test_rejects_unsafe_check_explanations(model, control):
    data = {"outcome": "pass", "explanation": f"before{control}after"}
    for check in (data, QualityCheckModel.model_validate(data)):
        with pytest.raises(ValidationError):
            model(trial_name="trial", summary="ok", checks={"criterion": check})


@pytest.mark.unit
def test_prose_preserves_tabs_newlines_and_carriage_returns():
    text = "Line 1\tcolumn 2\r\nLine 2\n"
    check = QualityCheckModel(outcome="not_applicable", explanation=text)
    result = AnalyzeResult(
        trial_name="trial-日本", summary=text, checks={"custom check": check}
    )
    job = JobAnalyzeResult(job_summary=text, trials=[result])
    report_result = AnalyzeReportResult(summary=text, error=text, checks=result.checks)
    assert result.summary == text
    assert job.job_summary == text
    assert report_result.summary == text
    assert report_result.error == text
    assert report_result.checks["custom check"].explanation == text
    assert AnalyzeReportResult().summary is None
    assert AnalyzeReportResult(error="").error == ""


@pytest.mark.unit
@pytest.mark.parametrize(
    "builder", [build_check_response_model, build_analyze_response_model]
)
@pytest.mark.parametrize("control", ["\x00", "\t", "\x1b"])
def test_dynamic_response_builders_reject_unsafe_criterion_names(builder, control):
    rubric = Rubric.model_validate(
        {
            "criteria": [
                {"name": f"criterion{control}", "description": "", "guidance": ""}
            ]
        }
    )
    with pytest.raises(ValueError, match="control characters"):
        builder(rubric)


@pytest.mark.unit
@pytest.mark.parametrize(
    "builder", [build_check_response_model, build_analyze_response_model]
)
def test_dynamic_response_models_validate_prose(builder):
    rubric = Rubric.model_validate(
        {"criteria": [{"name": "custom check", "description": "", "guidance": ""}]}
    )
    response_model = builder(rubric)
    text = "Line 1\tcolumn 2\r\nLine 2\n"
    checks = {"custom check": {"outcome": "fail", "explanation": text}}
    if builder is build_analyze_response_model:
        data = {"summary": text, "checks": checks}
    else:
        data = checks
    assert response_model.model_validate(data).model_dump(mode="json") == data

    if builder is build_analyze_response_model:
        with pytest.raises(ValidationError):
            response_model.model_validate({**data, "summary": "bad\x00summary"})
    checks["custom check"]["explanation"] = "bad\x00explanation"
    with pytest.raises(ValidationError):
        response_model.model_validate(data)
