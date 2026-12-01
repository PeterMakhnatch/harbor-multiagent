from pathlib import Path
from unittest.mock import Mock

import pytest

from harbor.models.trial.paths import TrialPaths
from harbor.verifier.verifier import (
    RewardFileEmptyError,
    Verifier,
    VerifierOutputParseError,
)


@pytest.fixture
def verifier(tmp_path: Path) -> Verifier:
    trial_paths = TrialPaths(trial_dir=tmp_path / "trial")
    trial_paths.verifier_dir.mkdir(parents=True)
    return Verifier(task=Mock(), trial_paths=trial_paths, environment=Mock())


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('{"reward": 1}', {"reward": 1}),
        (f'{{"reward": {10**400}}}', {"reward": 10**400}),
        ('{"reward": 1.25}', {"reward": 1.25}),
        (
            '{"reward": 1, "accuracy": 0.75, "passed": 0}',
            {"reward": 1, "accuracy": 0.75, "passed": 0},
        ),
    ],
)
def test_valid_reward_json(verifier: Verifier, body: str, expected: dict):
    verifier.trial_paths.reward_json_path.write_text(body)

    assert verifier._parse_reward_json() == expected


@pytest.mark.parametrize(("body", "expected"), [("1", 1.0), (" \t-2.5\n", -2.5)])
def test_valid_reward_text(verifier: Verifier, body: str, expected: float):
    verifier.trial_paths.reward_text_path.write_text(body)

    assert verifier._parse_reward_text() == {"reward": expected}


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ('{"reward": true}', VerifierOutputParseError),
        ('{"reward": false}', VerifierOutputParseError),
        ("1.0", VerifierOutputParseError),
        ("[1.0]", VerifierOutputParseError),
        ('"reward"', VerifierOutputParseError),
        ("null", VerifierOutputParseError),
        ("true", VerifierOutputParseError),
        ("false", VerifierOutputParseError),
        ('{"": 1.0}', VerifierOutputParseError),
        ('{"   ": 1.0}', VerifierOutputParseError),
        ('{"reward": NaN}', VerifierOutputParseError),
        ('{"reward": Infinity}', VerifierOutputParseError),
        ('{"reward": -Infinity}', VerifierOutputParseError),
        ('{"reward": 1e309}', VerifierOutputParseError),
        ('{"reward": "1.0"}', VerifierOutputParseError),
        ('{"reward": null}', VerifierOutputParseError),
        ('{"reward": 1.0, "later": "invalid"}', VerifierOutputParseError),
        ('{"reward":', VerifierOutputParseError),
        ("{}", RewardFileEmptyError),
        ("", RewardFileEmptyError),
        (" \n\t", RewardFileEmptyError),
    ],
)
def test_invalid_reward_json(verifier: Verifier, body: str, error: type[Exception]):
    verifier.trial_paths.reward_json_path.write_text(body)

    with pytest.raises(error):
        verifier._parse_reward_json()


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ("not-a-number", VerifierOutputParseError),
        ("nan", VerifierOutputParseError),
        ("inf", VerifierOutputParseError),
        ("-inf", VerifierOutputParseError),
        ("1e309", VerifierOutputParseError),
        ("", RewardFileEmptyError),
        (" \n\t", RewardFileEmptyError),
    ],
)
def test_invalid_reward_text(verifier: Verifier, body: str, error: type[Exception]):
    verifier.trial_paths.reward_text_path.write_text(body)

    with pytest.raises(error):
        verifier._parse_reward_text()


@pytest.mark.parametrize("extension", ["json", "txt"])
def test_invalid_utf8_reward_file(verifier: Verifier, extension: str):
    if extension == "json":
        path, parse = verifier.trial_paths.reward_json_path, verifier._parse_reward_json
    else:
        path, parse = verifier.trial_paths.reward_text_path, verifier._parse_reward_text
    path.write_bytes(b"\xff")

    with pytest.raises(VerifierOutputParseError):
        parse()
