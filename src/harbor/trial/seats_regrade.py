"""Regrade a recorded multi-agent (seat) trial.

A live seat trial verifies in ``main`` with every seat container still up, so
its verifier cannot be re-run as recorded. A seat regrade restores the record
instead: ``seats/`` (each seat's agent logs) and the collected artifacts go into
a fresh separate verifier environment, with ``seats/`` at /logs/seats where the
live verifier read it. No seat container is started and the source trial is
never modified.
"""

import contextlib
import shutil
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import override

from harbor.environments.base import BaseEnvironment
from harbor.models.task.verifier_mode import (
    VerifierEnvironmentDefinition,
    resolve_verifier_environment_definition,
)
from harbor.models.trial.paths import EnvironmentPaths
from harbor.models.trial.result import SeatResult
from harbor.trial.network_policy import TrialNetworkPlan
from harbor.trial.regrade import RegradeError, RegradeTrial
from harbor.utils.path_safety import validate_directory_copy, validate_output_path

SEATS_DIRNAME = "seats"


class SeatsRegradeTrial(RegradeTrial):
    """Re-run the verifier against a completed seat trial's record.

    ``RegradeTrial`` supplies the no-agent restore lifecycle and the artifact
    coverage checks. This adds the seats: their recorded logs are validated,
    copied and uploaded to the verifier, and their results are carried over so
    the fresh rewards stay attributable to each seat's agent.
    """

    @property
    def _source_seats_dir(self) -> Path:
        return self._source_paths.trial_dir / SEATS_DIRNAME

    @property
    def _seats_dir(self) -> Path:
        return self.paths.trial_dir / SEATS_DIRNAME

    @override
    def _init_result(self) -> None:
        super()._init_result()
        source = self._source_result
        if source is not None and source.seat_results is not None:
            self.result.seat_results = [
                self._carried_seat_result(seat) for seat in source.seat_results
            ]

    def _carried_seat_result(self, seat: SeatResult) -> SeatResult:
        """A seat's record, its error graded by this regrade's error policy."""
        carried = seat.model_copy(deep=True)
        exception = carried.exception_info
        if exception is not None:
            carried.exception_info = exception.model_copy(
                update={
                    "policy_override": self.config.override_error_policy.get(
                        exception.exception_type
                    )
                }
            )
        return carried

    @override
    def _validate_regradable(self) -> None:
        if not self.task.config.agents:
            raise RegradeError(
                f"Task '{self.task.name}' declares no [agents.<service>] seats, "
                f"but source trial '{self._source_paths.trial_dir.name}' is a "
                "multi-agent record. Provide a task with the same seats."
            )
        super()._validate_regradable()
        self._validate_verifier_image()
        self._validate_recorded_seats()

    def _validate_verifier_image(self) -> None:
        """The verifier needs its own image.

        Without one a separate verifier is built from the task's environment/,
        whose Compose project is the seats, so every seat container would start.
        """
        definition = resolve_verifier_environment_definition(
            self.task.config, self.task.paths, validate_inputs=False
        )
        if definition is None or not definition.bundled_tests:
            raise RegradeError(
                f"Task '{self.task.name}' would build its separate verifier from "
                "environment/, which starts the seat services. Give the verifier "
                "its own image: tests/Dockerfile, tests/docker-compose.yaml or "
                "[verifier.environment] docker_image."
            )

    def _validate_recorded_seats(self) -> None:
        """Require every mandatory seat and exactly the logs of the recorded roster."""
        source_name = self._source_paths.trial_dir.name
        source = self._source_result
        seat_results = source.seat_results if source is not None else None
        if seat_results is None:
            raise RegradeError(
                f"Source trial '{source_name}' has no seat_results; it is not a "
                "recorded multi-agent trial."
            )
        agents = self.task.config.agents
        required = {
            name
            for name, seat in agents.items()
            if not getattr(seat, "optional", False)
        }
        recorded = {seat.seat for seat in seat_results}
        if (
            not recorded
            or len(recorded) != len(seat_results)
            or not required <= recorded <= agents.keys()
        ):
            raise RegradeError(
                f"Seat mismatch for source trial '{source_name}': the record "
                f"contains {sorted(seat.seat for seat in seat_results)}. "
                f"Expected a nonempty, unique roster containing all required "
                f"seats {sorted(required)} and only declared seats {sorted(agents)}."
            )
        participants = [p.seat for p in self.config.participants]
        if participants and sorted(participants) != sorted(recorded):
            raise RegradeError(
                f"Participants do not match the recorded seats in '{source_name}': "
                f"got {sorted(participants)}, expected {sorted(recorded)}."
            )
        seats_dir = self._source_seats_dir
        if seats_dir.is_symlink() or not seats_dir.is_dir():
            raise RegradeError(
                f"Source trial '{source_name}' has no {SEATS_DIRNAME}/ directory; "
                "the seats' logs were not recorded."
            )
        missing = [
            seat
            for seat in sorted(recorded)
            if (seats_dir / seat).is_symlink() or not (seats_dir / seat).is_dir()
        ]
        if missing:
            raise RegradeError(
                f"Source trial '{source_name}' has no recorded "
                f"{SEATS_DIRNAME}/<seat> directory for {missing}."
            )
        extra = sorted(
            path.name
            for path in seats_dir.iterdir()
            if path.name not in recorded and path.is_dir()
        )
        if extra:
            raise RegradeError(
                f"Source trial '{source_name}' has unrecorded seat directories: {extra}."
            )

    @override
    def _seed_from_source(self) -> None:
        """Copy the record after checking every path, seats included.

        All checks run before the first byte is copied. Links may only point
        inside ``seats/``; the copy follows them, so the verifier gets plain
        files on providers that do not upload links.
        """
        source, target = self._source_seats_dir, self._seats_dir
        self._validate_recorded_outputs([source])
        try:
            validate_output_path(target, self.paths.trial_dir)
            validate_directory_copy(source, target)
        except ValueError as exc:
            raise RegradeError(
                f"Cannot restore {SEATS_DIRNAME}/ from source trial "
                f"'{self._source_paths.trial_dir.name}': {exc}"
            ) from exc
        super()._seed_from_source()
        shutil.copytree(source, target, symlinks=False, dirs_exist_ok=True)

    @override
    @contextlib.asynccontextmanager
    async def _separate_verifier_env(
        self,
        definition: VerifierEnvironmentDefinition,
        *,
        key: str,
        plan: TrialNetworkPlan,
    ) -> AsyncGenerator[BaseEnvironment, None]:
        """The fresh verifier environment, holding the seats at /logs/seats.

        An upload failure leaves through the parent's ``finally``, which stops
        the environment.
        """
        async with super()._separate_verifier_env(
            definition, key=key, plan=plan
        ) as env:
            await env.upload_dir(
                source_dir=self._seats_dir,
                target_dir=(
                    EnvironmentPaths.for_os(env.os).logs_dir / SEATS_DIRNAME
                ).as_posix(),
            )
            yield env
