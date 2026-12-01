"""Helpers for in-progress trials (config.json present, result.json absent)."""

from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from harbor.models.task.id import GitTaskId, LocalTaskId, PackageTaskId
from harbor.models.trial.config import AgentConfig, Participant, TrialConfig
from harbor.models.trial.result import AgentInfo, ModelInfo, SeatResult, TrialResult
from harbor.server.projections import primary_agent_config, result_agent_config
from harbor.viewer.models import SeatStatus, SeatSummary, TrialSummary


def model_info_from_model_name(model_name: str | None) -> ModelInfo | None:
    if not model_name:
        return None
    if "/" in model_name:
        provider, name = model_name.split("/", maxsplit=1)
        return ModelInfo(name=name, provider=provider)
    return ModelInfo(name=model_name, provider=None)


def task_name_from_config(config: TrialConfig) -> str:
    if config.task.name:
        return config.task.name
    return config.task.get_task_id().get_name()


def task_id_from_config(config: TrialConfig) -> LocalTaskId | GitTaskId | PackageTaskId:
    if config.task.name and "/" not in config.task.name:
        return LocalTaskId(path=Path(config.task.name))
    return config.task.get_task_id()


def agent_name_from_config(config: TrialConfig) -> str:
    agent = primary_agent_config(config)
    return agent.name or agent.import_path or "unknown"


def agent_name_from_result(result: TrialResult) -> str:
    agent = result_agent_config(result)
    if agent.import_path:
        return agent.name or agent.import_path
    return result.agent_info.name


def _reasoning_effort(agent: AgentConfig) -> str | None:
    value = agent.kwargs.get("reasoning_effort")
    return value if isinstance(value, str) and value else None


def reasoning_effort_from_config(config: TrialConfig) -> str | None:
    return _reasoning_effort(primary_agent_config(config))


def reasoning_effort_from_result(result: TrialResult) -> str | None:
    return _reasoning_effort(result_agent_config(result))


def _is_seat_log_relative_path(rel: str) -> bool:
    """Whether a seat-relative path is an agent log rather than the trajectory."""
    return rel.startswith("agent/") and rel != "agent/trajectory.json"


def _seat_status(result: SeatResult | None) -> SeatStatus:
    if result is None:
        return "pending"
    if result.exception_info is not None:
        return "error"
    execution = result.agent_execution
    if execution is not None and execution.finished_at is not None:
        return "completed"
    active = execution or result.agent_setup
    return "running" if active and active.finished_at is None else "pending"


def build_seat_summaries(
    participants: Sequence[Participant],
    seat_results: Sequence[SeatResult] | None,
    paths: Iterable[str],
) -> list[SeatSummary]:
    """Summarize each participant's seat; ``paths`` are trial-relative file paths."""
    results = {result.seat: result for result in seat_results or []}
    files: dict[str, list[str]] = {}
    for path in paths:
        root, _, rest = path.partition("/")
        seat, _, rel = rest.partition("/")
        if root == "seats" and rel:
            files.setdefault(seat, []).append(rel)
    summaries = []
    for participant in participants:
        result = results.get(participant.seat)
        info = result.agent_info if result else None
        model = (info.model_info if info else None) or model_info_from_model_name(
            participant.model_name
        )
        error = result.exception_info if result else None
        rels = files.get(participant.seat, [])
        summaries.append(
            SeatSummary(
                name=participant.seat,
                under_test=result.under_test if result else None,
                agent_name=participant.name or participant.import_path,
                reasoning_effort=_reasoning_effort(participant),
                model_provider=model.provider if model else None,
                model_name=model.name if model else None,
                status=_seat_status(result),
                error_type=error.exception_type if error else None,
                n_files=len(rels),
                has_trajectory="agent/trajectory.json" in rels,
                has_logs=any(map(_is_seat_log_relative_path, rels)),
            )
        )
    return summaries


def trial_summary_from_config(name: str, config: TrialConfig) -> TrialSummary:
    model_info = model_info_from_model_name(primary_agent_config(config).model_name)
    return TrialSummary(
        name=name,
        task_name=task_name_from_config(config),
        id=config.job_id,
        source=config.task.source,
        agent_name=agent_name_from_config(config),
        reasoning_effort=reasoning_effort_from_config(config),
        model_provider=model_info.provider if model_info else None,
        model_name=model_info.name if model_info else None,
        reward=None,
        error_type=None,
        started_at=None,
        finished_at=None,
        input_tokens=None,
        cached_input_tokens=None,
        output_tokens=None,
        cost_usd=None,
    )


def partial_trial_result_from_config(
    *,
    job_name: str,
    trial_name: str,
    trial_dir: Path,
    config: TrialConfig,
    config_path: Path,
) -> TrialResult:
    model_info = model_info_from_model_name(primary_agent_config(config).model_name)
    started_at = datetime.fromtimestamp(config_path.stat().st_mtime, tz=timezone.utc)
    return TrialResult(
        id=config.job_id or uuid4(),
        task_name=task_name_from_config(config),
        trial_name=config.trial_name or trial_name,
        trial_uri=trial_dir.resolve().as_uri(),
        task_id=task_id_from_config(config),
        source=config.task.source,
        task_checksum="",
        config=config,
        agent_info=AgentInfo(
            name=agent_name_from_config(config),
            version="",
            model_info=model_info,
        ),
        started_at=started_at,
        finished_at=None,
    )
