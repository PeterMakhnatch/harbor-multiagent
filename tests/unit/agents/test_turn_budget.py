import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from harbor.agents.options import AgentOptions, InstalledAgentOptions
from harbor.agents.turn_budget import (
    AgentTurnLimitExceededError,
    TurnBudget,
    resolve_max_turns,
)
from harbor.models.trial.error_policy import (
    ErrorPolicy,
    ErrorPolicyOverride,
    policy_for,
)


def test_agent_turn_limit_policy_and_partial_override():
    assert policy_for("AgentTurnLimitExceededError") == ErrorPolicy(
        should_retry=False,
        should_grade=True,
        has_valid_reward=True,
    )
    assert policy_for(
        "AgentTurnLimitExceededError",
        ErrorPolicyOverride(should_grade=False),
    ) == ErrorPolicy(
        should_retry=False,
        should_grade=False,
        has_valid_reward=True,
    )


@pytest.mark.parametrize("options_cls", [AgentOptions, InstalledAgentOptions])
@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, None), (25, 25), ("25", 25), ("00025", 25)],
)
def test_max_turns_options_accept_positive_integers(options_cls, value, expected):
    assert options_cls(max_turns=value).max_turns == expected


@pytest.mark.parametrize("options_cls", [AgentOptions, InstalledAgentOptions])
@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        0,
        -3,
        1.5,
        25.0,
        "0",
        "-5",
        "1.5",
        "abc",
        "",
        " 25 ",
        "+25",
        "２５",
    ],
)
def test_max_turns_options_reject_non_positive_or_non_integer_values(
    options_cls, value
):
    with pytest.raises(ValidationError):
        options_cls(max_turns=value)


@pytest.mark.parametrize("options_cls", [AgentOptions, InstalledAgentOptions])
def test_max_turns_json_schema_is_an_optional_integer(options_cls):
    schema = Draft202012Validator(options_cls.model_json_schema())
    assert schema.is_valid({})
    assert schema.is_valid({"max_turns": None})
    assert schema.is_valid({"max_turns": 1})
    assert not schema.is_valid({"max_turns": 0})
    assert not schema.is_valid({"max_turns": "1"})


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_turns": 0},
        {"max_turns": -1},
        {"max_turns": True},
        {"max_turns": False},
        {"max_turns": 1.5},
        {"max_turns": 2, "turns_used": -1},
        {"max_turns": 2, "turns_used": True},
        {"max_turns": 2, "turns_used": False},
        {"max_turns": 2, "turns_used": 0.5},
    ],
)
def test_turn_budget_rejects_invalid_constructor_values(kwargs):
    with pytest.raises(ValueError):
        TurnBudget(**kwargs)


def test_turn_budget_remaining_exhaustion_and_zero_turn_noop():
    budget = TurnBudget(max_turns=3, turns_used=1)
    assert budget.remaining == 2
    assert not budget.exhausted
    assert budget.consume(0) == 2
    assert budget.turns_used == 1
    assert budget.consume() == 1
    assert budget.turns_used == 2
    assert not budget.exhausted


def test_previously_used_turns_above_limit_have_zero_remaining():
    budget = TurnBudget(max_turns=2, turns_used=3)
    assert budget.remaining == 0
    assert budget.exhausted


def test_turn_budget_exact_boundary_then_overflow_is_atomic():
    budget = TurnBudget(max_turns=2)
    assert budget.consume(2) == 0
    assert budget.turns_used == 2
    assert budget.remaining == 0
    assert budget.exhausted
    assert budget.consume(0) == 0

    with pytest.raises(AgentTurnLimitExceededError) as exc_info:
        budget.consume(1)

    assert exc_info.value.max_turns == 2
    assert exc_info.value.turns_used == 3
    assert str(exc_info.value) == "Agent turn limit exceeded (3/2 turns)"
    assert budget.turns_used == 2
    assert budget.remaining == 0
    assert budget.exhausted


def test_turn_budget_oversized_consume_is_atomic():
    budget = TurnBudget(max_turns=3, turns_used=1)
    with pytest.raises(AgentTurnLimitExceededError) as exc_info:
        budget.consume(3)

    assert exc_info.value.max_turns == 3
    assert exc_info.value.turns_used == 4
    assert budget.turns_used == 1
    assert budget.remaining == 2
    assert not budget.exhausted


@pytest.mark.parametrize("turns", [-1, True, False, 0.5])
def test_turn_budget_rejects_invalid_consumption(turns):
    with pytest.raises(ValueError):
        TurnBudget(max_turns=2).consume(turns)


def test_resolve_max_turns_prefers_options_and_bypasses_invalid_env():
    options = AgentOptions(max_turns=7)
    assert resolve_max_turns(options, env={"HARBOR_MAX_TURNS": "invalid"}) == 7


def test_resolve_max_turns_falls_back_when_option_is_none():
    assert resolve_max_turns(AgentOptions(), env={"HARBOR_MAX_TURNS": "40"}) == 40


@pytest.mark.parametrize(
    ("value", "expected"),
    [("40", 40), ("  40\n", 40), ("", None), (" \t\n", None)],
)
def test_resolve_max_turns_parses_and_strips_env(value, expected):
    assert resolve_max_turns(None, env={"HARBOR_MAX_TURNS": value}) == expected


@pytest.mark.parametrize(
    "value",
    ["0", "-5", "true", "False", "1.5", "abc", "+40", "4_0", "４０"],
)
def test_resolve_max_turns_rejects_malformed_env(value):
    with pytest.raises(ValueError, match="HARBOR_MAX_TURNS"):
        resolve_max_turns(None, env={"HARBOR_MAX_TURNS": value})


def test_resolve_max_turns_supports_a_custom_env_key():
    env = {"HARBOR_MAX_TURNS": "invalid", "CUSTOM_MAX_TURNS": "12"}
    assert resolve_max_turns(None, env=env, env_var="CUSTOM_MAX_TURNS") == 12


def test_resolve_max_turns_does_not_read_process_env(monkeypatch):
    monkeypatch.setenv("HARBOR_MAX_TURNS", "40")
    assert resolve_max_turns(None) is None


@pytest.mark.parametrize("value", [-3, True, "25"])
def test_resolve_max_turns_validates_options_that_bypassed_model_validation(value):
    options = AgentOptions.model_construct(max_turns=value)
    with pytest.raises(ValueError, match="max_turns"):
        resolve_max_turns(options, env={"HARBOR_MAX_TURNS": "40"})
