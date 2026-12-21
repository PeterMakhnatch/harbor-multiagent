import stat
from collections.abc import Collection, Iterator, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal

from harbor.models.trajectories.subagent_trajectory_ref import SubagentTrajectoryRef
from harbor.models.trajectories.trajectory import Trajectory


class TrajectoryGraphError(ValueError):
    pass


class TrajectoryCycleError(TrajectoryGraphError):
    pass


class TrajectoryPathError(TrajectoryGraphError):
    pass


class TrajectoryLimitError(TrajectoryGraphError):
    pass


@dataclass(frozen=True, slots=True)
class TrajectoryNode:
    node_id: str
    parent_id: str | None
    depth: int
    source_kind: Literal["root", "embedded", "file"]
    trajectory_path: str | None
    trajectory: Trajectory


@dataclass(frozen=True, slots=True)
class GraphMetricsSummary:
    node_count: int
    max_depth: int
    total_steps: int
    total_prompt_tokens: int | None
    total_cached_tokens: int | None
    total_completion_tokens: int | None
    total_cost_usd: float | None


@dataclass(frozen=True, slots=True)
class TrajectoryGraph:
    root_id: str
    nodes: tuple[TrajectoryNode, ...]
    edges: tuple[tuple[str, str], ...]
    unresolved_refs: tuple[str, ...]
    metrics: GraphMetricsSummary

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "root_id": self.root_id,
            "nodes": [
                {
                    "node_id": node.node_id,
                    "parent_id": node.parent_id,
                    "depth": node.depth,
                    "source_kind": node.source_kind,
                    "trajectory_path": node.trajectory_path,
                }
                for node in self.nodes
            ],
            "edges": [list(edge) for edge in self.edges],
            "unresolved_refs": list(self.unresolved_refs),
            "metrics": asdict(self.metrics),
        }


_Key = Path | tuple[str, str]


def _references(trajectory: Trajectory) -> Iterator[SubagentTrajectoryRef]:
    for step in trajectory.steps:
        if step.observation is not None:
            for result in step.observation.results:
                yield from result.subagent_trajectory_ref or ()


def _require_file(path: Path) -> None:
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise TrajectoryGraphError(f"Trajectory is not a regular file: {path}")
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise TrajectoryGraphError(f"Unable to read trajectory {path}: {exc}") from exc


def _read_trajectory(path: Path) -> Trajectory:
    try:
        return Trajectory.model_validate_json(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise TrajectoryGraphError(f"Invalid trajectory {path}: {exc}") from exc


def _resolve_ref_path(raw: str, directory: Path, base_dir: Path) -> Path:
    posix = PurePosixPath(raw)
    windows = PureWindowsPath(raw)
    if (
        not raw
        or "\x00" in raw
        or "\\" in raw
        or "://" in raw
        or posix.is_absolute()
        or bool(windows.drive)
        or ".." in posix.parts
    ):
        raise TrajectoryPathError(f"Unsafe trajectory path: {raw!r}")
    try:
        path = (directory / raw).resolve()
        if path.is_relative_to(base_dir):
            return path
    except (OSError, RuntimeError, ValueError) as exc:
        raise TrajectoryPathError(f"Unsafe trajectory path {raw!r}: {exc}") from exc
    raise TrajectoryPathError(f"Trajectory path escapes the root directory: {raw!r}")


def _targets(
    node: TrajectoryNode, directory: Path, base_dir: Path
) -> Iterator[tuple[_Key, Trajectory | None]]:
    embedded = {t.trajectory_id: t for t in node.trajectory.subagent_trajectories or ()}
    for ref in _references(node.trajectory):
        path = (
            _resolve_ref_path(ref.trajectory_path, directory, base_dir)
            if ref.trajectory_path is not None
            else None
        )
        ident = ref.trajectory_id
        if ident is not None and (ident in embedded or path is None):
            yield (node.node_id, ident), embedded.get(ident)
        elif path is not None:
            yield path, None


def _new_node_id(
    trajectory: Trajectory,
    parent_id: str | None,
    relative_path: str | None,
    used_ids: Collection[str],
) -> str:
    declared = trajectory.trajectory_id
    if declared and declared not in used_ids:
        return declared
    base = relative_path or f"{parent_id}/{declared or 'embedded'}"
    candidate = base
    suffix = 2
    while candidate in used_ids:
        candidate = f"{base}#{suffix}"
        suffix += 1
    return candidate


def aggregate_graph_metrics(nodes: Sequence[TrajectoryNode]) -> GraphMetricsSummary:
    """Sum reported per-node totals; parent costs may already include subagents."""
    cost: float | None = None
    token_totals: dict[str, int] = {}
    cost_unknown = False
    for node in nodes:
        metrics = node.trajectory.final_metrics
        if metrics is not None:
            for field in (
                "total_prompt_tokens",
                "total_cached_tokens",
                "total_completion_tokens",
            ):
                value = getattr(metrics, field)
                if value is not None:
                    token_totals[field] = token_totals.get(field, 0) + value
            if metrics.total_cost_usd is None:
                cost_unknown = True
            else:
                cost = (cost or 0.0) + metrics.total_cost_usd
            continue
        if not cost_unknown:
            cost_unknown = any(
                m.prompt_tokens or m.cached_tokens or m.completion_tokens
                for step in node.trajectory.steps
                if (m := step.metrics) is not None
            )
    return GraphMetricsSummary(
        node_count=len(nodes),
        max_depth=max((node.depth for node in nodes), default=0),
        total_steps=sum(len(node.trajectory.steps) for node in nodes),
        total_prompt_tokens=token_totals.get("total_prompt_tokens"),
        total_cached_tokens=token_totals.get("total_cached_tokens"),
        total_completion_tokens=token_totals.get("total_completion_tokens"),
        total_cost_usd=None if cost_unknown else cost,
    )


def _finish_dag(
    nodes: dict[str, TrajectoryNode],
    edges: dict[tuple[str, str], None],
    finished: list[str],
    embedded_refs: dict[str, set[str]],
    max_depth: int,
) -> None:
    """Propagate longest depths and embedded-ID ancestry across shared branches."""
    if len(edges) == len(nodes) - 1:
        return
    children: dict[str, list[str]] = {}
    for parent, child in edges:
        children.setdefault(parent, []).append(child)

    # Only IDs used by embedded refs can produce an additional lineage conflict.
    referenced = {ident for refs in embedded_refs.values() for ident in refs}
    observed = (node.trajectory.trajectory_id for node in nodes.values())
    bits = {ident: 1 << i for i, ident in enumerate(referenced.intersection(observed))}
    ancestors: dict[str, int] = {}
    for parent in reversed(finished):
        node = nodes[parent]
        ident = node.trajectory.trajectory_id
        lineage = ancestors.pop(parent, 0) | (
            bits.get(ident, 0) if ident is not None else 0
        )
        if lineage and any(
            lineage & bits.get(ref, 0) for ref in embedded_refs.get(parent, ())
        ):
            raise TrajectoryCycleError(f"Embedded trajectory cycle at {parent!r}")
        depth = node.depth + 1
        for child in children.get(parent, ()):
            if depth > max_depth:
                raise TrajectoryLimitError(
                    f"Maximum trajectory depth {max_depth} exceeded"
                )
            if lineage:
                ancestors[child] = ancestors.get(child, 0) | lineage
            if depth > nodes[child].depth:
                nodes[child] = replace(nodes[child], depth=depth, parent_id=parent)


def resolve_trajectory_graph(
    root_path: Path,
    *,
    root_dir: Path | None = None,
    max_depth: int = 8,
    max_nodes: int = 256,
    strict_missing: bool = False,
) -> TrajectoryGraph:
    """Resolve local references in DFS order. Node depths use the longest root path."""
    if isinstance(max_depth, bool) or not isinstance(max_depth, int) or max_depth < 0:
        raise ValueError("max_depth must be a non-negative integer")
    if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or max_nodes < 1:
        raise ValueError("max_nodes must be a positive integer")
    try:
        base_dir = (root_dir or root_path.parent).resolve()
        root_path = root_path.resolve()
        root_relative = root_path.relative_to(base_dir).as_posix()
    except (OSError, RuntimeError, ValueError) as exc:
        raise TrajectoryPathError(f"Unsafe root trajectory path: {exc}") from exc
    try:
        _require_file(root_path)
        root = _read_trajectory(root_path)
    except FileNotFoundError as exc:
        raise TrajectoryGraphError(f"Trajectory file not found: {root_path}") from exc
    root_id = root.trajectory_id or root_relative
    root_node = TrajectoryNode(root_id, None, 0, "root", root_relative, root)
    nodes = {root_id: root_node}
    node_by_key: dict[_Key, str] = {root_path: root_id}
    edges: dict[tuple[str, str], None] = {}
    unresolved: dict[str, None] = {}
    embedded_refs: dict[str, set[str]] = {}
    active = {root_id}
    finished: list[str] = []
    stack = [
        (root_node, root_path.parent, _targets(root_node, root_path.parent, base_dir))
    ]

    while stack:
        parent, directory, targets = stack[-1]
        target = next(targets, None)
        if target is None:
            finished.append(parent.node_id)
            active.remove(parent.node_id)
            stack.pop()
            continue
        key, child = target
        if isinstance(key, tuple):
            ident = key[1]
            if any(frame[0].trajectory.trajectory_id == ident for frame in stack):
                raise TrajectoryCycleError(f"Embedded trajectory cycle: {ident!r}")
            embedded_refs.setdefault(parent.node_id, set()).add(ident)
            if child is None:
                unresolved[ident] = None
                continue
            source: Path | Trajectory = child
        else:
            source = key
        existing = node_by_key.get(key)
        if existing is not None:
            if existing in active:
                raise TrajectoryCycleError(
                    f"Trajectory cycle: {parent.node_id!r} -> {existing!r}"
                )
            edges[parent.node_id, existing] = None
            continue

        relative = None
        kind: Literal["file", "embedded"] = "embedded"
        if isinstance(key, Path):
            kind = "file"
            relative = key.relative_to(base_dir).as_posix()
            try:
                _require_file(key)
            except FileNotFoundError as exc:
                if strict_missing:
                    raise TrajectoryPathError(
                        f"Trajectory file not found: {relative}"
                    ) from exc
                unresolved[relative] = None
                continue
            directory = key.parent
        depth = parent.depth + 1
        if depth > max_depth or len(nodes) >= max_nodes:
            raise TrajectoryLimitError(
                f"Trajectory exceeds max_depth={max_depth} or max_nodes={max_nodes}"
            )
        child = _read_trajectory(source) if isinstance(source, Path) else source
        node_id = _new_node_id(child, parent.node_id, relative, nodes)
        node = TrajectoryNode(node_id, parent.node_id, depth, kind, relative, child)
        nodes[node_id] = node
        node_by_key[key] = node_id
        edges[parent.node_id, node_id] = None
        active.add(node_id)
        stack.append((node, directory, _targets(node, directory, base_dir)))

    _finish_dag(nodes, edges, finished, embedded_refs, max_depth)
    graph_nodes = tuple(nodes.values())
    return TrajectoryGraph(
        root_id=root_id,
        nodes=graph_nodes,
        edges=tuple(edges),
        unresolved_refs=tuple(unresolved),
        metrics=aggregate_graph_metrics(graph_nodes),
    )
