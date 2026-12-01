import json
from pathlib import Path

import pytest

from harbor.utils.trajectory_graph import (
    TrajectoryCycleError,
    TrajectoryGraphError,
    TrajectoryLimitError,
    TrajectoryPathError,
    resolve_trajectory_graph,
)


def trajectory(
    node_id,
    *,
    refs=(),
    children=(),
    step_count=1,
    metrics=None,
    step_metrics=None,
    version="ATIF-v1.8",
):
    steps = [
        {"step_id": index + 1, "source": "agent", "message": "work"}
        for index in range(step_count)
    ]
    if refs:
        steps[-1]["observation"] = {
            "results": [{"content": "ok"}, {"subagent_trajectory_ref": list(refs)}]
        }
    if step_metrics is not None:
        steps[0]["metrics"] = step_metrics
    payload = {
        "schema_version": version,
        "session_id": "shared-session",
        "trajectory_id": node_id,
        "agent": {"name": "test", "version": "1"},
        "steps": steps,
    }
    if children:
        payload["subagent_trajectories"] = list(children)
    if metrics is not None:
        payload["final_metrics"] = metrics
    return payload


def write(path: Path, payload) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload))
    return path


def fref(path):
    return {"trajectory_path": path}


def eref(node_id):
    return {"trajectory_id": node_id}


def final(prompt=None, cached=None, completion=None, cost=None):
    return {
        "total_prompt_tokens": prompt,
        "total_cached_tokens": cached,
        "total_completion_tokens": completion,
        "total_cost_usd": cost,
    }


def node(node_id, parent_id, depth, kind, path):
    return {
        "node_id": node_id,
        "parent_id": parent_id,
        "depth": depth,
        "source_kind": kind,
        "trajectory_path": path,
    }


def test_mixed_tree_is_deterministic_across_resolution(tmp_path):
    root = write(
        tmp_path / "nested/root.json",
        trajectory(
            "root",
            refs=[eref("child")],
            children=[trajectory("child", refs=[fref("grand.json")], step_count=2)],
            metrics={"total_steps": 99},
        ),
    )
    write(
        tmp_path / "nested/grand.json",
        trajectory("grand", step_count=3, version="ATIF-v1.7"),
    )
    first = resolve_trajectory_graph(root, root_dir=tmp_path)
    second = resolve_trajectory_graph(root, root_dir=tmp_path)
    expected = {
        "root_id": "root",
        "nodes": [
            node("root", None, 0, "root", "nested/root.json"),
            node("child", "root", 1, "embedded", None),
            node("grand", "child", 2, "file", "nested/grand.json"),
        ],
        "edges": [["root", "child"], ["child", "grand"]],
        "unresolved_refs": [],
        "metrics": {
            "node_count": 3,
            "max_depth": 2,
            "total_steps": 6,
            "total_prompt_tokens": None,
            "total_cached_tokens": None,
            "total_completion_tokens": None,
            "total_cost_usd": None,
        },
    }
    assert first.to_summary_dict() == second.to_summary_dict() == expected


@pytest.mark.parametrize("form", ["file", "embedded", "id-only"])
@pytest.mark.parametrize("cycle", ["self", "mutual"])
def test_cycles(tmp_path, form, cycle):
    if form == "file":
        target = "b.json" if cycle == "mutual" else "a.json"
        if cycle == "mutual":
            write(tmp_path / "b.json", trajectory("b", refs=[fref("a.json")]))
        root = write(tmp_path / "a.json", trajectory("a", refs=[fref(target)]))
    elif cycle == "self":
        children = [] if form == "id-only" else [trajectory("a")]
        root = write(
            tmp_path / "a.json",
            trajectory("a", refs=[eref("a")], children=children),
        )
    else:
        children = [] if form == "id-only" else [trajectory("a")]
        child = trajectory("b", refs=[eref("a")], children=children)
        root = write(
            tmp_path / "a.json",
            trajectory("a", refs=[eref("b")], children=[child]),
        )
    with pytest.raises(TrajectoryCycleError):
        resolve_trajectory_graph(root)


@pytest.mark.parametrize(
    "bad_path",
    [
        "../secret.json",
        "/etc/passwd",
        "bad\\win.json",
        "https://evil.example/t.json",
        "",
        "bad\x00.json",
    ],
)
def test_invalid_paths_rejected_even_with_embedded_match(tmp_path, bad_path):
    root = write(
        tmp_path / "root.json",
        trajectory(
            "root",
            refs=[{"trajectory_id": "child", "trajectory_path": bad_path}],
            children=[trajectory("child")],
        ),
    )
    with pytest.raises(TrajectoryPathError):
        resolve_trajectory_graph(root)


def test_root_validation_and_symlink_escape(tmp_path):
    invalid = tmp_path / "invalid.json"
    invalid.write_text("not json")
    with pytest.raises(TrajectoryGraphError):
        resolve_trajectory_graph(invalid)
    base = tmp_path / "base"
    base.mkdir()
    outside = write(tmp_path / "outside.json", trajectory("outside"))
    link = base / "escape.json"
    link.symlink_to(outside)
    for root in (outside, link):
        with pytest.raises(TrajectoryPathError):
            resolve_trajectory_graph(root, root_dir=base)
    root = write(base / "root.json", trajectory("root", refs=[fref(link.name)]))
    with pytest.raises(TrajectoryPathError):
        resolve_trajectory_graph(root, root_dir=base)


def test_limits(tmp_path):
    root = write(tmp_path / "root.json", trajectory("root", refs=[fref("child.json")]))
    write(tmp_path / "child.json", trajectory("child"))
    for limits in ({"max_depth": 0}, {"max_nodes": 1}):
        with pytest.raises(TrajectoryLimitError):
            resolve_trajectory_graph(root, **limits)
    root = write(tmp_path / "bare.json", trajectory("bare"))
    invalid = (
        {"max_depth": -1},
        {"max_nodes": 0},
        {"max_depth": True},
        {"max_nodes": True},
    )
    for limits in invalid:
        with pytest.raises(ValueError):
            resolve_trajectory_graph(root, **limits)


def test_missing_file_strictness(tmp_path):
    root = write(
        tmp_path / "root.json", trajectory("root", refs=[fref("./missing.json")])
    )
    graph = resolve_trajectory_graph(root, max_nodes=1, max_depth=0)
    assert graph.unresolved_refs == ("missing.json",)
    with pytest.raises(TrajectoryPathError):
        resolve_trajectory_graph(root, max_nodes=1, strict_missing=True)


def test_file_and_symlink_aliases_share_node_at_exact_limit(tmp_path):
    root = write(
        tmp_path / "root.json",
        trajectory("root", refs=[fref("shared.json"), fref("alias.json")]),
    )
    shared = write(tmp_path / "shared.json", trajectory("shared"))
    (tmp_path / "alias.json").symlink_to(shared)
    graph = resolve_trajectory_graph(root, max_nodes=2)
    assert [item.node_id for item in graph.nodes] == ["root", "shared"]
    assert graph.edges == (("root", "shared"),)
    assert graph.nodes[1].trajectory_path == "shared.json"


def test_longer_shared_route_is_bounded_without_duplicate_nodes(tmp_path):
    root = write(
        tmp_path / "root.json",
        trajectory("root", refs=[fref("shared.json"), fref("branch.json")]),
    )
    write(tmp_path / "shared.json", trajectory("shared", refs=[fref("leaf.json")]))
    write(tmp_path / "branch.json", trajectory("branch", refs=[fref("shared.json")]))
    write(tmp_path / "leaf.json", trajectory("leaf"))
    graph = resolve_trajectory_graph(root, max_nodes=4, max_depth=3)
    assert [item.node_id for item in graph.nodes] == [
        "root",
        "shared",
        "leaf",
        "branch",
    ]
    assert graph.edges == (
        ("root", "shared"),
        ("shared", "leaf"),
        ("root", "branch"),
        ("branch", "shared"),
    )
    assert (
        graph.metrics.node_count,
        graph.metrics.total_steps,
        graph.metrics.max_depth,
    ) == (4, 4, 3)
    with pytest.raises(TrajectoryLimitError):
        resolve_trajectory_graph(root, max_nodes=4, max_depth=2)


@pytest.mark.parametrize("reverse", [False, True])
def test_embedded_backref_in_shared_file_is_a_cycle_from_either_visit_order(
    tmp_path, reverse
):
    refs = [fref("shared.json"), fref("parent.json")]
    root = write(
        tmp_path / "root.json", trajectory("root", refs=refs[::-1] if reverse else refs)
    )
    write(tmp_path / "shared.json", trajectory("shared", refs=[eref("parent")]))
    write(tmp_path / "parent.json", trajectory("parent", refs=[fref("shared.json")]))
    with pytest.raises(TrajectoryCycleError):
        resolve_trajectory_graph(root)


def test_embedded_ids_are_local_to_their_parent(tmp_path):
    branches = [
        trajectory(name, refs=[eref("worker")], children=[trajectory("worker")])
        for name in ("left", "right")
    ]
    root = write(
        tmp_path / "root.json",
        trajectory(None, refs=[eref("left"), eref("right")], children=branches),
    )
    graph = resolve_trajectory_graph(root)
    workers = [n for n in graph.nodes if n.trajectory.trajectory_id == "worker"]
    assert {n.parent_id for n in workers} == {"left", "right"}
    assert len({n.node_id for n in workers}) == 2


@pytest.mark.parametrize(
    ("child_metrics", "child_step_metrics", "tokens", "cost"),
    [
        (final(prompt=5), None, (7, 0, 3), None),
        (None, {"prompt_tokens": 5}, (2, 0, 3), None),
        ({}, None, (2, 0, 3), None),
        (final(0, 0, 4, 0.2), None, (2, 0, 7), 0.3),
    ],
)
def test_cost_and_token_aggregation(
    tmp_path, child_metrics, child_step_metrics, tokens, cost
):
    root = write(
        tmp_path / "root.json",
        trajectory(
            "root",
            refs=[eref("child")],
            children=[
                trajectory(
                    "child", metrics=child_metrics, step_metrics=child_step_metrics
                )
            ],
            metrics=final(2, 0, 3, 0.1),
        ),
    )
    metrics = resolve_trajectory_graph(root).metrics
    actual = (
        metrics.total_prompt_tokens,
        metrics.total_cached_tokens,
        metrics.total_completion_tokens,
    )
    assert actual == tokens
    if cost is None:
        assert metrics.total_cost_usd is None
    else:
        assert metrics.total_cost_usd == pytest.approx(cost)


@pytest.mark.parametrize(
    ("metrics", "step_metrics", "expected"),
    [
        (None, None, (None, None, None, None)),
        ({}, None, (None, None, None, None)),
        (None, {"prompt_tokens": 3}, (None, None, None, None)),
        (final(0, 0, 0, 0.0), None, (0, 0, 0, 0.0)),
    ],
)
def test_scalar_missingness_and_zero(tmp_path, metrics, step_metrics, expected):
    root = write(
        tmp_path / "root.json",
        trajectory("root", metrics=metrics, step_metrics=step_metrics),
    )
    summary = resolve_trajectory_graph(root).metrics
    actual = (
        summary.total_prompt_tokens,
        summary.total_cached_tokens,
        summary.total_completion_tokens,
        summary.total_cost_usd,
    )
    assert actual == expected
