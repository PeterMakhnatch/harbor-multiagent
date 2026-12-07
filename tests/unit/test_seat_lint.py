from pathlib import Path
from unittest.mock import Mock

import pytest

from harbor.lint.compose import lint_compose
from harbor.lint.models import COMPOSE_RULES, DEFAULT_RULES, LintFinding, LintRule
from harbor.lint.task import lint_task
from tests.unit.test_lint import configure, task as task
from tests.unit.test_lint_compose import model as model, path as path

pytestmark = pytest.mark.unit


def configure_seats(task: Path, *seats: str) -> None:
    configure(task, agent={}, agents={seat: {} for seat in seats})
    (task / "instruction.md").unlink()
    (task / "instructions").mkdir(exist_ok=True)
    for seat in seats:
        (task / f"instructions/{seat}.md").write_text(f"Instructions for {seat}.\n")


def test_seat_rules_are_discovered_by_default():
    expected = {LintRule.SEAT_SHARED_VOLUME, LintRule.SEAT_SHARED_NAMESPACE}
    assert expected <= DEFAULT_RULES
    assert expected <= COMPOSE_RULES


def test_seat_instructions_replace_root_and_select_environment_compose(
    task, monkeypatch
):
    configure_seats(task, "maya", "raj")
    compose = task / "environment/docker-compose.yaml"
    compose.write_text("services: {}")
    check = Mock(return_value=[])
    monkeypatch.setattr("harbor.lint.task.lint_compose", check)

    assert lint_task(task) == []
    check.assert_called_once_with(
        compose, task_root=task, task_env={}, seats=("maya", "raj")
    )


@pytest.mark.parametrize("content", [None, "", "<!-- canary: secret -->\n"])
def test_seat_instruction_is_required_and_nonempty(task, content):
    configure(task, agent={}, agents={"maya": {}})
    (task / "instruction.md").unlink()
    if content is not None:
        (task / "instructions").mkdir()
        (task / "instructions/maya.md").write_text(content)

    findings = lint_task(task)
    assert [(f.rule, f.path) for f in findings] == [
        (LintRule.INVALID_TASK_FILES, str(task / "instructions/maya.md"))
    ]


@pytest.mark.parametrize("source", ["/logs/seats", "/logs/agent/trajectory.json"])
@pytest.mark.parametrize("service", ["maya", "main", "helper"])
def test_artifact_log_overlap_uses_translated_seat_destination(task, source, service):
    configure_seats(task, "maya")
    configure(
        task,
        agent={},
        agents={"maya": {}},
        artifacts=[{"source": source, "service": service}],
    )

    findings = lint_task(task)
    assert (LintRule.ARTIFACT_LOG_OVERLAP in {f.rule for f in findings}) is (
        service != "maya"
    )


@pytest.mark.parametrize(
    "source,overlaps",
    [
        ("/logs/seats", True),
        ("/logs/seats/maya/output", True),
        ("/logs/seats-extra", False),
    ],
)
def test_main_artifact_seat_log_boundaries(task, source, overlaps):
    configure(task, artifacts=[source])
    assert (
        LintRule.ARTIFACT_LOG_OVERLAP in {f.rule for f in lint_task(task)}
    ) is overlaps


@pytest.mark.parametrize("user", [None, 0, "0", "root", "root:root", "maya", 1000])
def test_seat_user_must_be_explicitly_non_root(model, path, user):
    model["services"]["maya"] = {} if user is None else {"user": user}
    findings = lint_compose(path, seats=("maya",))
    assert [f.rule for f in findings] == (
        [LintRule.ROOT_AGENT]
        if user is None or str(user).split(":")[0] in {"0", "root"}
        else []
    )


def volume(source: str, *, read_only=False, subpath: str | None = None):
    mount = {
        "type": "volume",
        "source": source,
        "target": "/data",
        "read_only": read_only,
    }
    if subpath is not None:
        mount["volume"] = {"subpath": subpath}
    return mount


@pytest.mark.parametrize(
    "other,read_only,shared",
    [
        ("raj", False, True),
        ("raj", True, True),
        ("main", False, True),
        ("main", True, False),
    ],
)
def test_writable_seat_volume_isolation(model, path, other, read_only, shared):
    model["volumes"] = {"shared": {}}
    model["services"]["maya"] = {"user": "maya", "volumes": [volume("shared")]}
    model["services"][other] = {
        "user": "other",
        "volumes": [volume("shared", read_only=read_only)],
    }
    seats = ("maya", "raj") if other == "raj" else ("maya",)

    findings = lint_compose(path, seats=seats)
    seat_findings = [f for f in findings if f.rule == LintRule.SEAT_SHARED_VOLUME]
    assert bool(seat_findings) is shared
    if shared:
        assert seat_findings[0].message.startswith("services.maya.volumes[0]:")


@pytest.mark.parametrize(
    "other_subpath,shared", [("other", False), ("maya/nested", True)]
)
def test_seat_volume_subpaths_must_not_overlap(model, path, other_subpath, shared):
    model["volumes"] = {"shared": {}}
    model["services"].update(
        maya={"user": "maya", "volumes": [volume("shared", subpath="maya")]},
        raj={
            "user": "raj",
            "volumes": [volume("shared", read_only=True, subpath=other_subpath)],
        },
    )
    findings = lint_compose(path, seats=("maya", "raj"))
    assert (LintRule.SEAT_SHARED_VOLUME in {f.rule for f in findings}) is shared


@pytest.mark.parametrize("field", ["network_mode", "pid", "ipc"])
@pytest.mark.parametrize(
    "value,shared",
    [
        ("host", True),
        ("service:main", True),
        ("container:other", True),
        ("private", False),
    ],
)
def test_seat_namespaces_are_isolated(model, path, field, value, shared):
    model["services"]["maya"] = {"user": "maya", field: value}
    findings = lint_compose(path, seats=("maya",))
    assert (LintRule.SEAT_SHARED_NAMESPACE in {f.rule for f in findings}) is shared


@pytest.mark.parametrize("target", ["service:maya", "container:seat-one"])
def test_other_services_cannot_join_seat_namespace(model, path, target):
    model["services"]["maya"] = {"user": "maya", "container_name": "seat-one"}
    model["services"]["main"]["pid"] = target
    findings = lint_compose(path, seats=("maya",))
    assert [f.rule for f in findings] == [LintRule.SEAT_SHARED_NAMESPACE]


def test_root_rule_alone_selects_seat_compose(task, monkeypatch):
    configure_seats(task, "maya")
    compose = task / "environment/docker-compose.yaml"
    compose.write_text("services: {}")
    finding = LintFinding(
        rule=LintRule.ROOT_AGENT, path=str(compose), message="services.maya.user"
    )
    check = Mock(return_value=[finding])
    monkeypatch.setattr("harbor.lint.task.lint_compose", check)

    assert lint_task(task, selected_rules={LintRule.ROOT_AGENT}) == [finding]
    check.assert_called_once_with(compose, task_root=task, task_env={}, seats=("maya",))
