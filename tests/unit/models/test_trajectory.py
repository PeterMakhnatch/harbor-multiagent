"""Tests for the root Trajectory model.

Covers:
- subagent_trajectories (self-referencing embedded trajectories)
- File-ref vs. embedded SubagentTrajectoryRef forms (RFC Section II)
- Full round-trip through to_json_dict() / model_validate()
"""

import json

import pytest
from pydantic import ValidationError

from harbor.models.trajectories import (
    Agent,
    Observation,
    ObservationResult,
    Step,
    SubagentTrajectoryRef,
    ToolCall,
    Trajectory,
)


def _agent() -> Agent:
    return Agent(name="test-agent", version="1.0")


def _user_step(step_id: int = 1, message: str = "hi") -> Step:
    return Step(step_id=step_id, source="user", message=message)


class TestSubagentTrajectoriesEmbedded:
    """Tests for the embedded subagent_trajectories array."""

    def test_subagent_trajectories_embedded_as_full_trajectories(self):
        parent = Trajectory(
            session_id="parent",
            agent=_agent(),
            steps=[_user_step()],
            subagent_trajectories=[
                Trajectory(
                    session_id="sub-1-session",
                    trajectory_id="sub-1",
                    agent=Agent(name="sub-agent-1", version="1.0"),
                    steps=[
                        _user_step(step_id=1, message="sub task"),
                        Step(step_id=2, source="agent", message="sub done"),
                    ],
                ),
                Trajectory(
                    session_id="sub-2-session",
                    trajectory_id="sub-2",
                    agent=Agent(name="sub-agent-2", version="1.0"),
                    steps=[_user_step()],
                ),
            ],
        )
        assert parent.subagent_trajectories is not None
        assert len(parent.subagent_trajectories) == 2
        assert parent.subagent_trajectories[0].trajectory_id == "sub-1"
        assert parent.subagent_trajectories[0].steps[0].step_id == 1
        assert parent.subagent_trajectories[0].steps[1].step_id == 2

    def test_subagent_trajectory_inherits_step_id_validation(self):
        # Non-sequential step_ids inside an embedded subagent must still be
        # rejected — the same validators run recursively.
        with pytest.raises(ValidationError) as exc_info:
            Trajectory(
                session_id="parent",
                agent=_agent(),
                steps=[_user_step()],
                subagent_trajectories=[
                    Trajectory(
                        session_id="bad-sub",
                        trajectory_id="bad-sub",
                        agent=_agent(),
                        steps=[
                            _user_step(step_id=1),
                            Step(step_id=3, source="agent", message="skip"),
                        ],
                    )
                ],
            )
        assert "step_id" in str(exc_info.value)

    def test_subagent_trajectories_defaults_to_none(self):
        t = Trajectory(
            session_id="s1",
            agent=_agent(),
            steps=[_user_step()],
        )
        assert t.subagent_trajectories is None

    def test_embedded_subagent_missing_trajectory_id_rejected(self):
        # Every embedded subagent must carry a trajectory_id so refs can
        # resolve against it; session_id alone is not enough post-v1.7.
        with pytest.raises(ValidationError) as exc_info:
            Trajectory(
                session_id="parent",
                agent=_agent(),
                steps=[_user_step()],
                subagent_trajectories=[
                    Trajectory(
                        session_id="sub-no-traj-id",
                        agent=_agent(),
                        steps=[_user_step()],
                    )
                ],
            )
        assert "trajectory_id" in str(exc_info.value)

    def test_embedded_subagent_duplicate_trajectory_id_rejected(self):
        # trajectory_ids must be unique across the subagent_trajectories list
        # so embedded-ref resolution is unambiguous.
        with pytest.raises(ValidationError) as exc_info:
            Trajectory(
                session_id="parent",
                agent=_agent(),
                steps=[_user_step()],
                subagent_trajectories=[
                    Trajectory(
                        session_id="s-a",
                        trajectory_id="dup",
                        agent=_agent(),
                        steps=[_user_step()],
                    ),
                    Trajectory(
                        session_id="s-b",
                        trajectory_id="dup",
                        agent=_agent(),
                        steps=[_user_step()],
                    ),
                ],
            )
        assert "not unique" in str(exc_info.value)

    def test_embedded_subagent_may_omit_session_id(self):
        # session_id is run-scoped and optional post-v1.7. Embedded
        # subagents that inherit the parent's run identity MAY omit it
        # entirely, as long as trajectory_id is set.
        parent = Trajectory(
            session_id="parent-run",
            agent=_agent(),
            steps=[_user_step()],
            subagent_trajectories=[
                Trajectory(
                    trajectory_id="sub-no-session",
                    agent=_agent(),
                    steps=[_user_step()],
                ),
            ],
        )
        assert parent.subagent_trajectories is not None
        assert parent.subagent_trajectories[0].session_id is None
        assert parent.subagent_trajectories[0].trajectory_id == "sub-no-session"

    def test_embedded_subagents_may_share_session_id(self):
        # session_id is run-scoped: two subagents belonging to the same
        # logical run MAY share the parent's (or each other's) session_id,
        # as long as their trajectory_ids differ.
        parent = Trajectory(
            session_id="shared-run",
            agent=_agent(),
            steps=[_user_step()],
            subagent_trajectories=[
                Trajectory(
                    session_id="shared-run",
                    trajectory_id="sub-a",
                    agent=_agent(),
                    steps=[_user_step()],
                ),
                Trajectory(
                    session_id="shared-run",
                    trajectory_id="sub-b",
                    agent=_agent(),
                    steps=[_user_step()],
                ),
            ],
        )
        assert parent.subagent_trajectories is not None
        sub_session_ids = [st.session_id for st in parent.subagent_trajectories]
        assert sub_session_ids == ["shared-run", "shared-run"]
        sub_traj_ids = [st.trajectory_id for st in parent.subagent_trajectories]
        assert sub_traj_ids == ["sub-a", "sub-b"]

    def test_root_trajectory_may_omit_session_id(self):
        # Root trajectories MAY omit session_id post-v1.7 (producers are
        # encouraged to set it, but it's no longer required). The schema
        # should still validate.
        t = Trajectory(
            trajectory_id="root-only-traj-id",
            agent=_agent(),
            steps=[_user_step()],
        )
        assert t.session_id is None
        assert t.trajectory_id == "root-only-traj-id"


class TestTrajectoryJsonSerialization:
    """Tests for full-schema round-trips through to_json_dict / model_validate."""

    def test_trajectory_json_roundtrip(self):
        # End-to-end: build a trajectory exercising every optional field on
        # Step / ToolCall / ObservationResult / Trajectory (including
        # embedded subagents) and round-trip through to_json_dict() ->
        # model_validate() to assert values survive the JSON boundary.
        t = Trajectory(
            session_id="rt",
            agent=_agent(),
            steps=[
                _user_step(step_id=1, message="q"),
                Step(
                    step_id=2,
                    source="agent",
                    message="",
                    llm_call_count=0,
                    tool_calls=[
                        ToolCall(
                            tool_call_id="c1",
                            function_name="dispatch",
                            arguments={},
                            extra={"retries": 0},
                        )
                    ],
                    observation=Observation(
                        results=[
                            ObservationResult(
                                source_call_id="c1",
                                content="ok",
                                extra={"retrieval_score": 0.9},
                            )
                        ]
                    ),
                ),
            ],
            subagent_trajectories=[
                Trajectory(
                    session_id="sub-session",
                    trajectory_id="sub",
                    agent=Agent(name="sub-agent", version="1.0"),
                    steps=[_user_step()],
                )
            ],
        )
        as_dict = t.to_json_dict()
        rebuilt = Trajectory.model_validate(as_dict)
        assert rebuilt.schema_version == t.schema_version
        assert rebuilt.steps[1].llm_call_count == 0
        assert rebuilt.steps[1].tool_calls is not None
        assert rebuilt.steps[1].tool_calls[0].extra == {"retries": 0}
        assert rebuilt.steps[1].observation is not None
        assert rebuilt.steps[1].observation.results[0].extra == {"retrieval_score": 0.9}
        assert rebuilt.subagent_trajectories is not None
        assert rebuilt.subagent_trajectories[0].trajectory_id == "sub"


class TestSubagentTrajectoryRefForms:
    """Tests for the two subagent-reference forms (RFC Section II).

    A `SubagentTrajectoryRef` can either point at an external trajectory
    file via `trajectory_path` (file-ref form) or be resolved to a
    trajectory embedded in the root's `subagent_trajectories` array when
    `trajectory_path` is None (embedded form). Both forms may coexist in
    the same parent trajectory.
    """

    def test_file_ref_form_still_validates(self):
        # File-ref form: ObservationResult points to an external subagent
        # trajectory file via trajectory_path. content may be omitted.
        t = Trajectory(
            session_id="parent",
            agent=_agent(),
            steps=[
                _user_step(step_id=1, message="delegate this"),
                Step(
                    step_id=2,
                    source="agent",
                    message="delegating",
                    tool_calls=[
                        ToolCall(
                            tool_call_id="call_delegate_1",
                            function_name="delegate_to_subagent",
                            arguments={},
                        )
                    ],
                    observation=Observation(
                        results=[
                            ObservationResult(
                                source_call_id="call_delegate_1",
                                subagent_trajectory_ref=[
                                    SubagentTrajectoryRef(
                                        trajectory_id="subagent-ABC123",
                                        trajectory_path="s3://trajectories/subagent-ABC123.json",
                                        extra={"summary": "done"},
                                    )
                                ],
                            )
                        ]
                    ),
                ),
            ],
        )
        obs = t.steps[1].observation
        assert obs is not None
        ref_list = obs.results[0].subagent_trajectory_ref
        assert ref_list is not None
        assert ref_list[0].trajectory_path == "s3://trajectories/subagent-ABC123.json"
        assert obs.results[0].content is None

    def test_mixed_file_ref_and_embedded_forms_coexist(self):
        # file-ref and embedded forms MAY be mixed in the same parent.
        t = Trajectory(
            session_id="parent",
            agent=_agent(),
            steps=[
                _user_step(step_id=1, message="delegate to two subagents"),
                Step(
                    step_id=2,
                    source="agent",
                    message="delegating to both",
                    tool_calls=[
                        ToolCall(
                            tool_call_id="call_external",
                            function_name="delegate",
                            arguments={},
                        ),
                        ToolCall(
                            tool_call_id="call_embedded",
                            function_name="delegate",
                            arguments={},
                        ),
                    ],
                    observation=Observation(
                        results=[
                            # External ref via trajectory_path.
                            ObservationResult(
                                source_call_id="call_external",
                                subagent_trajectory_ref=[
                                    SubagentTrajectoryRef(
                                        trajectory_id="sub-external",
                                        trajectory_path="s3://trajectories/sub-external.json",
                                    )
                                ],
                            ),
                            # Embedded ref: trajectory_path=None, resolved
                            # by matching trajectory_id in subagent_trajectories.
                            ObservationResult(
                                source_call_id="call_embedded",
                                subagent_trajectory_ref=[
                                    SubagentTrajectoryRef(
                                        trajectory_id="sub-embedded",
                                        trajectory_path=None,
                                    )
                                ],
                            ),
                        ]
                    ),
                ),
            ],
            subagent_trajectories=[
                Trajectory(
                    session_id="sub-embedded-session",
                    trajectory_id="sub-embedded",
                    agent=Agent(name="sub-agent", version="1.0"),
                    steps=[_user_step()],
                )
            ],
        )
        obs = t.steps[1].observation
        assert obs is not None
        external_ref = obs.results[0].subagent_trajectory_ref
        embedded_ref = obs.results[1].subagent_trajectory_ref
        assert external_ref is not None
        assert embedded_ref is not None
        assert external_ref[0].trajectory_path is not None
        assert embedded_ref[0].trajectory_path is None

        # Resolvability: the embedded ref's trajectory_id must appear in
        # the root's subagent_trajectories array. This mirrors how a
        # consumer would resolve the reference per RFC Section II.
        assert t.subagent_trajectories is not None
        embedded_ids = {st.trajectory_id for st in t.subagent_trajectories}
        assert embedded_ref[0].trajectory_id in embedded_ids

    def test_file_ref_with_session_id_informational_validates(self):
        # A ref that sets `trajectory_path` (so it's resolvable) MAY also
        # carry `session_id` as informational metadata. This covers the
        # common case of a pre-v1.7 ref that already had both fields, as
        # well as new producers that want to record the subagent's run
        # identity for debug / correlation.
        ref = SubagentTrajectoryRef(
            session_id="parent-run-042",
            trajectory_path="s3://trajectories/sub.json",
        )
        assert ref.trajectory_id is None
        assert ref.trajectory_path == "s3://trajectories/sub.json"
        assert ref.session_id == "parent-run-042"

    def test_session_id_only_ref_rejected(self):
        # `session_id` is informational only, NOT a resolution key. A ref
        # with only `session_id` set (no `trajectory_id`, no
        # `trajectory_path`) is unresolvable and must be rejected —
        # regardless of whether a pre-v1.7 producer relied on the legacy
        # session_id-matching convention.
        with pytest.raises(ValidationError) as exc_info:
            SubagentTrajectoryRef(session_id="legacy-sub-only")
        err = str(exc_info.value)
        assert "trajectory_id" in err
        assert "trajectory_path" in err

    def test_ref_requires_resolution_key(self):
        # A completely empty ref has no way to be resolved and must be
        # rejected.
        with pytest.raises(ValidationError) as exc_info:
            SubagentTrajectoryRef()
        err = str(exc_info.value)
        assert "trajectory_id" in err
        assert "trajectory_path" in err

    def test_trajectory_id_only_ref_validates(self):
        # Embedded form: `trajectory_id` alone is sufficient — the ref
        # resolves against the parent's `subagent_trajectories` array.
        ref = SubagentTrajectoryRef(trajectory_id="sub-embedded")
        assert ref.trajectory_id == "sub-embedded"
        assert ref.trajectory_path is None
        assert ref.session_id is None


def _trajectory_data(trajectory_id="root", **fields):
    return {
        "trajectory_id": trajectory_id,
        "agent": {"name": "test-agent", "version": "1.0"},
        "steps": [{"step_id": 1, "source": "user", "message": "hi"}],
        **fields,
    }


def _raw_chain(depth, container=list):
    node = _trajectory_data(f"level-{depth}")
    for level in reversed(range(depth)):
        node = _trajectory_data(
            f"level-{level}", subagent_trajectories=container([node])
        )
    return node


@pytest.mark.parametrize("container", [list, tuple])
def test_embedded_depth_boundary(container):
    trajectory = Trajectory.model_validate(_raw_chain(16, container))
    rebuilt = Trajectory.model_validate_json(trajectory.model_dump_json())
    for _ in range(16):
        assert rebuilt.subagent_trajectories is not None
        rebuilt = rebuilt.subagent_trajectories[0]
    assert rebuilt.trajectory_id == "level-16"
    assert rebuilt.subagent_trajectories is None


@pytest.mark.parametrize("depth", [17, 2000])
def test_raw_embedded_depth_exceeds_limit(depth):
    with pytest.raises(ValidationError, match="maximum depth 16"):
        Trajectory.model_validate(_raw_chain(depth))


def test_json_embedded_depth_exceeds_limit():
    with pytest.raises(ValidationError, match="maximum depth 16"):
        Trajectory.model_validate_json(json.dumps(_raw_chain(17)))


@pytest.mark.parametrize("container", [list, iter])
def test_prebuilt_embedded_child_exceeds_depth_limit(container):
    child = Trajectory.model_validate(_raw_chain(16))
    with pytest.raises(ValidationError, match="maximum depth 16"):
        Trajectory.model_validate(
            _trajectory_data(subagent_trajectories=container([child]))
        )


def test_shared_embedded_subtree_checked_at_deepest_location():
    shared = Trajectory.model_validate(_raw_chain(15))
    bridge = Trajectory.model_validate(
        _trajectory_data("bridge", subagent_trajectories=[shared])
    )
    with pytest.raises(ValidationError, match="maximum depth 16"):
        Trajectory.model_validate(
            _trajectory_data(subagent_trajectories=[shared, bridge])
        )


def test_shared_embedded_subtree_on_distinct_branches_is_valid():
    shared = Trajectory.model_validate(_raw_chain(14))
    branches = [
        Trajectory.model_validate(
            _trajectory_data(name, subagent_trajectories=[shared])
        )
        for name in ("left", "right")
    ]
    root = Trajectory.model_validate(_trajectory_data(subagent_trajectories=branches))
    assert root.subagent_trajectories == branches


def test_cyclic_raw_embedded_input_rejected():
    root = _trajectory_data()
    root["subagent_trajectories"] = [root]
    with pytest.raises(ValidationError, match="cycle"):
        Trajectory.model_validate(root)


def test_cyclic_prebuilt_embedded_input_rejected():
    root = Trajectory.model_validate(_trajectory_data())
    root.subagent_trajectories = [root]
    with pytest.raises(ValidationError, match="cycle"):
        Trajectory.model_validate(root)
    with pytest.raises(ValidationError, match="cycle"):
        Trajectory.model_validate(_trajectory_data(subagent_trajectories=[root]))


@pytest.mark.parametrize(
    ("model", "field"),
    [
        (Trajectory, "trajectory_id"),
        (Trajectory, "session_id"),
        (Trajectory, "continued_trajectory_ref"),
        (SubagentTrajectoryRef, "trajectory_id"),
        (SubagentTrajectoryRef, "session_id"),
        (SubagentTrajectoryRef, "trajectory_path"),
    ],
)
@pytest.mark.parametrize(
    "value",
    [
        "",
        " \u2003 ",
        "run\x00id",
        "run\nid",
        "run\x1fid",
        "run\x7fid",
        "..",
        "../run",
        "run/../sub",
        "run/..",
        r"..\run",
        r"run\..\sub",
        r"run\..",
        r"C:..\run",
    ],
)
def test_invalid_trajectory_identifier_or_reference(model, field, value):
    data = (
        _trajectory_data()
        if model is Trajectory
        else {"trajectory_id": "root", "trajectory_path": "trajectory.json"}
    )
    data[field] = value
    with pytest.raises(ValidationError) as exc_info:
        model.model_validate(data)
    assert exc_info.value.errors()[0]["loc"] == (field,)


@pytest.mark.parametrize(
    "path",
    [
        "trajectory.cont-1.json",
        "./sub/trajectory..json",
        r"sub\trajectory.json",
        "/tmp/trajectory.json",
        "s3://trajectories/sub.json",
        "https://example.com/sub.json?signature=a/../b",
        "https://example.com/sub.json?signature=%2E%2E%2F%00#%2e%2e",
        "file:///tmp/space%20name.json",
        "local/%2e%2e/sub.json",
        "db://trajectories/run-id",
        "db:run-id:r1",
    ],
)
def test_valid_trajectory_references_preserved(path):
    trajectory = Trajectory.model_validate(
        _trajectory_data(continued_trajectory_ref=path)
    )
    ref = SubagentTrajectoryRef(trajectory_path=path)
    assert trajectory.continued_trajectory_ref == path
    assert ref.trajectory_path == path


@pytest.mark.parametrize(
    "path",
    [
        r"C:..\trajectory.json",
        "s3://trajectories/../sub.json",
        "https://example.com/sub/..?version=1",
        "https://example.com/%2e%2e/sub.json",
        "s3://trajectories/%2E%2E%5Csub.json",
        "file:///tmp/%2e%2e/sub.json",
    ],
)
def test_reference_path_traversal_rejected(path):
    with pytest.raises(ValidationError, match="parent traversal"):
        Trajectory.model_validate(_trajectory_data(continued_trajectory_ref=path))
    with pytest.raises(ValidationError, match="parent traversal"):
        SubagentTrajectoryRef(trajectory_path=path)


@pytest.mark.parametrize(
    "path",
    ["https://example.com/sub%00.json", "file:///tmp/sub%7f.json"],
)
def test_reference_url_paths_reject_encoded_control_characters(path):
    with pytest.raises(ValidationError, match="control characters"):
        Trajectory.model_validate(_trajectory_data(continued_trajectory_ref=path))
    with pytest.raises(ValidationError, match="control characters"):
        SubagentTrajectoryRef(trajectory_path=path)


@pytest.mark.parametrize("path", ["https:///sub.json", "s3://", "gs:// /sub.json"])
def test_reference_remote_urls_require_hostname(path):
    with pytest.raises(ValidationError, match="hostname"):
        Trajectory.model_validate(_trajectory_data(continued_trajectory_ref=path))
    with pytest.raises(ValidationError, match="hostname"):
        SubagentTrajectoryRef(trajectory_path=path)


def test_opaque_trajectory_ids_are_not_url_decoded():
    identifier = "run/%2e%2e/sub%00"
    trajectory = Trajectory.model_validate(
        _trajectory_data(trajectory_id=identifier, session_id=identifier)
    )
    ref = SubagentTrajectoryRef(trajectory_id=identifier, session_id=identifier)
    assert trajectory.trajectory_id == trajectory.session_id == identifier
    assert ref.trajectory_id == ref.session_id == identifier


@pytest.mark.parametrize("version", [f"ATIF-v1.{n}" for n in range(9)])
def test_schema_versions_preserve_display_identifiers_and_optional_ids(version):
    display_id = "  run/worker..name: résumé;  "
    data = _trajectory_data(
        schema_version=version,
        trajectory_id=display_id,
        session_id=display_id,
    )
    trajectory = Trajectory.model_validate(data)
    trajectory = Trajectory.model_validate_json(trajectory.model_dump_json())
    assert trajectory.schema_version == version
    assert trajectory.trajectory_id == trajectory.session_id == display_id
    ref = SubagentTrajectoryRef(trajectory_id=display_id, session_id=display_id)
    assert ref.trajectory_id == ref.session_id == display_id
    assert ref.trajectory_path is None
    data.pop("trajectory_id")
    data.pop("session_id")
    trajectory = Trajectory.model_validate(data)
    assert trajectory.trajectory_id is None
    assert trajectory.session_id is None
    assert trajectory.continued_trajectory_ref is None


def test_unknown_schema_version_rejected():
    with pytest.raises(ValidationError, match="schema_version"):
        Trajectory.model_validate(_trajectory_data(schema_version="ATIF-v1.9"))
