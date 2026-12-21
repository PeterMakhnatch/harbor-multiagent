import pytest

from harbor.models.task.config import NetworkMode, TaskConfig, VerifierEnvironmentMode
from harbor.models.trial.config import (
    AgentConfig,
    EnvironmentConfig,
    Participant,
    VerifierConfig,
)
from harbor.trial.network_policy import (
    participant_inference_hosts,
    resolve_seat_trial_network_plan,
)

ALLOWLIST_TOML = (
    '[environment]\nnetwork_mode="allowlist"\nallowed_hosts=["task.example"]\n'
)


def _plan(
    participants,
    *,
    toml=ALLOWLIST_TOML,
    mode=VerifierEnvironmentMode.SHARED,
    agent=None,
    environment=None,
    verifier=None,
):
    return resolve_seat_trial_network_plan(
        TaskConfig.model_validate_toml(toml),
        agent or AgentConfig(),
        participants,
        environment or EnvironmentConfig(),
        verifier or VerifierConfig(),
        verifier_mode=mode,
    )


def test_participant_inference_hosts_covers_every_key_and_normalizes_duplicates():
    participant = Participant(
        seat="A",
        kwargs={
            "api_base": "https://api-base.example/v1",
            "base_url": "http://base-url.example:8080/v1",
            "endpoint": "https://endpoint.example/v1",
        },
        env={
            "OPENAI_BASE_URL": "https://openai.example/v1",
            "ANTHROPIC_BASE_URL": "https://anthropic.example/v1",
            "LITELLM_API_BASE": "https://litellm.example/v1",
            "OPENROUTER_BASE_URL": "https://openrouter.example/v1",
        },
    )
    assert participant_inference_hosts(participant) == [
        "api-base.example",
        "base-url.example",
        "endpoint.example",
        "openai.example",
        "anthropic.example",
        "litellm.example",
        "openrouter.example",
    ]

    participant.env["OPENAI_BASE_URL"] = "HTTPS://API-BASE.EXAMPLE.:443/duplicate"
    assert participant_inference_hosts(participant) == [
        "api-base.example",
        "base-url.example",
        "endpoint.example",
        "anthropic.example",
        "litellm.example",
        "openrouter.example",
    ]


@pytest.mark.parametrize(
    "endpoint",
    [
        None,
        "",
        123,
        "inference.example/v1",
        "ftp://inference.example/v1",
        "https://*.example.com/v1",
        "https://inference.example:not-a-port/v1",
        "https://inference.example:65536/v1",
    ],
)
def test_participant_inference_hosts_rejects_invalid_endpoints(endpoint):
    participant = Participant(seat="A", kwargs={"api_base": endpoint})
    assert participant_inference_hosts(participant) == []


def test_seat_plan_preserves_shared_base_fields_and_isolates_hosts():
    plan = _plan(
        [
            Participant(seat="A", kwargs={"api_base": "https://a.example/v1"}),
            Participant(seat="B", env={"OPENAI_BASE_URL": "https://b.example/v1"}),
        ],
        agent=AgentConfig(extra_allowed_hosts=["agent.example"]),
        environment=EnvironmentConfig(extra_allowed_hosts=["environment.example"]),
    )

    assert plan.agent_env_baseline.allowed_hosts == [
        "task.example",
        "environment.example",
    ]
    assert plan.verifier_env_baseline is None
    assert plan.verifier_phase == plan.agent_env_baseline
    assert plan.verifier_phase_baseline == plan.agent_env_baseline
    assert plan.notices == ()
    assert plan.seat_agent_phases["A"].allowed_hosts == [
        "task.example",
        "environment.example",
        "agent.example",
        "a.example",
    ]
    assert plan.seat_agent_phases["B"].allowed_hosts == [
        "task.example",
        "environment.example",
        "agent.example",
        "b.example",
    ]


def test_duplicate_seats_are_rejected():
    with pytest.raises(ValueError, match="more than one participant"):
        _plan([Participant(seat="A"), Participant(seat="A")])


def test_public_mode_stays_public_and_preserves_notices():
    plan = _plan(
        [Participant(seat="A", kwargs={"api_base": "https://a.example/v1"})],
        toml='[environment]\nnetwork_mode="public"\n',
        agent=AgentConfig(extra_allowed_hosts=["agent-manual.example"]),
        environment=EnvironmentConfig(
            extra_allowed_hosts=["environment-manual.example"],
        ),
        verifier=VerifierConfig(extra_allowed_hosts=["verifier-manual.example"]),
    )

    assert plan.seat_agent_phases["A"].network_mode == NetworkMode.PUBLIC
    assert plan.seat_agent_phases["A"].allowed_hosts == []
    assert plan.verifier_phase.network_mode == NetworkMode.PUBLIC
    assert len(plan.notices) == 3
    assert all(
        "effective network policy is public" in notice for notice in plan.notices
    )


def test_separate_verifier_baseline_excludes_agent_inference_hosts():
    plan = _plan(
        [Participant(seat="A", kwargs={"api_base": "https://a.example/v1"})],
        toml=(
            '[environment]\nnetwork_mode="no-network"\n'
            '[verifier]\nenvironment_mode="separate"\n'
            '[verifier.environment]\nnetwork_mode="allowlist"\n'
            'allowed_hosts=["verifier-base.example"]\n'
        ),
        mode=VerifierEnvironmentMode.SEPARATE,
        verifier=VerifierConfig(extra_allowed_hosts=["verifier-manual.example"]),
    )

    assert plan.agent_env_baseline.network_mode == NetworkMode.NO_NETWORK
    assert plan.seat_agent_phases["A"].allowed_hosts == ["a.example"]
    assert plan.verifier_env_baseline is not None
    assert plan.verifier_env_baseline.allowed_hosts == [
        "verifier-base.example",
        "verifier-manual.example",
    ]
    assert plan.verifier_phase == plan.verifier_env_baseline
    assert plan.verifier_phase_baseline == plan.verifier_env_baseline
