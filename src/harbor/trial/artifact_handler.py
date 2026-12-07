import asyncio
import json
import logging
import shutil
import tempfile
from collections.abc import Collection, Sequence
from pathlib import Path, PurePath, PurePosixPath

from harbor.environments.base import BaseEnvironment, EnvironmentPath
from harbor.environments.tar_transfer import copy_via_tar
from harbor.models.task.artifacts import (
    artifact_is_covered_by,
    artifact_seat_namespace,
    effective_artifact_service,
    is_convention_entry,
    source_host_path,
    source_relative_path,
    with_convention_entry,
)
from harbor.models.task.config import TaskOS
from harbor.models.trial.artifact_manifest import (
    ArtifactManifest,
    ArtifactManifestEntry,
)
from harbor.models.trial.config import ArtifactConfig
from harbor.utils.path_safety import directory_move_plan

_MANIFEST_FILENAME = "manifest.json"


def artifact_host_path(
    artifacts_dir: Path,
    artifact: ArtifactConfig,
    *,
    seat_services: Collection[str] = (),
) -> Path:
    """Canonical host location of an entry under the artifacts dir."""
    if artifact.destination:
        return artifacts_dir / source_relative_path(artifact.destination)
    namespace = artifact_seat_namespace(artifact, seat_services)
    if namespace is not None:
        artifacts_dir /= namespace
    return source_host_path(artifacts_dir, artifact.source)


class ArtifactHandler:
    """Collects artifacts and re-materializes them in verifier environments.

    Main and non-seat sidecar outputs mirror their sources beneath the shared
    artifacts directory. Seat outputs use ``seats/<service>/`` namespaces.
    Explicit destinations remain host-path overrides for every service.

    Verifier-side placement never depends on ``destination``: main and non-seat
    entries return to their original source paths, while seat entries are placed
    beneath the verifier's convention directory in their seat namespaces.
    """

    def __init__(
        self,
        *,
        artifacts: Sequence[str | ArtifactConfig],
        logger: logging.Logger,
        seat_services: Collection[str] = (),
    ):
        self.artifacts = list(artifacts)
        self.logger = logger
        self.seat_services = seat_services
        # (host target path, artifact) claims, in collection order. Scoped to one
        # collection pass (reset via begin_collection) and persists across that
        # pass's main + sidecar phases, so a later entry whose host path equals
        # or nests with an already-claimed one is warned and skipped instead of
        # overwriting (or polluting) the first claimant's content.
        self._claimed_targets: list[tuple[Path, ArtifactConfig]] = []

    def begin_collection(self) -> None:
        """Reset collision claims at the start of a collection pass.

        Claims must span the main + sidecar phases of one pass, not the whole
        trial: multi-step trials vacate the shared host artifacts dir between
        steps (outputs are archived under ``steps/<name>/``), so a prior step's
        claims would otherwise skip later entries that no longer collide.
        """
        self._claimed_targets.clear()

    def _find_conflicting_claim(
        self, target: Path, artifact: ArtifactConfig
    ) -> ArtifactConfig | None:
        """Return the artifact that already claimed a host path overlapping
        *target* (equal or nested either way), or None. Re-collection of the
        same source, service, target, and exclusions is not a conflict
        (multi-step re-runs overwrite their own files)."""
        for claimed_target, claimed_artifact in self._claimed_targets:
            if claimed_artifact.source == artifact.source and artifact_is_covered_by(
                claimed_artifact, artifact, seat_services=self.seat_services
            ):
                continue
            if (
                claimed_target == target
                or claimed_target in target.parents
                or target in claimed_target.parents
            ):
                return claimed_artifact
        return None

    @staticmethod
    def move_dir_contents(src: Path, dst: Path) -> None:
        """Move all contents from src to dst, leaving src empty."""
        ArtifactHandler.move_dir_contents_preserving(src, dst, preserve_dirs=[])

    @staticmethod
    def move_dir_contents_preserving(
        src: Path,
        dst: Path,
        *,
        preserve_dirs: Sequence[Path],
    ) -> None:
        """Move entries while retaining live mount directories and their ancestors."""
        moves = directory_move_plan(src, dst, preserve_dirs=preserve_dirs)
        for item, target in moves:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_junction():
                target.rmdir()
            elif target.exists() or target.is_symlink():
                if target.is_dir() and not target.is_symlink():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            shutil.move(str(item), target)

    async def download_artifacts(
        self,
        source_env: BaseEnvironment,
        artifacts_dir: Path,
        *,
        source_artifacts_dir: EnvironmentPath,
        artifacts: Sequence[str | ArtifactConfig] | None = None,
        services: Collection[str] | None = None,
    ) -> ArtifactManifest:
        """Best-effort artifact download with a manifest of attempted sources.

        When *services* is given, only entries targeting those services are
        collected; the manifest on disk accumulates entries across calls so
        a collection split into per-service passes still produces one
        complete manifest.
        """
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        entries: list[ArtifactManifestEntry] = []
        convention_source = self._environment_path_str(source_artifacts_dir)

        for artifact in self._normalized_artifacts(artifacts, convention_source):
            if (
                services is not None
                and effective_artifact_service(artifact) not in services
            ):
                continue
            entries.append(
                await self._download_artifact(
                    source_env=source_env,
                    artifacts_dir=artifacts_dir,
                    artifact=artifact,
                    convention_source=convention_source,
                )
            )

        return self._write_manifest(artifacts_dir, entries)

    async def upload_artifacts(
        self,
        target_env: BaseEnvironment,
        artifacts_dir: Path,
        *,
        source_artifacts_dir: EnvironmentPath,
        target_artifacts_dir: EnvironmentPath,
        artifacts: Sequence[str | ArtifactConfig] | None = None,
    ) -> None:
        """Re-materialize collected artifacts inside a verifier environment.

        Main and non-seat entries are uploaded to their original ``source`` paths;
        the convention entry uses the target environment's convention dir. Seat
        entries use ``<target convention>/seats/<service>/<source-relative>``.
        Parent directories are created so verifier images do not need to
        pre-create them.

        Each artifact is uploaded from a sanitized copy: it is packed into a tar
        archive and extracted with tarfile's ``data`` filter, which clears
        setuid/setgid bits and skips special files and symlinks that leave the
        artifact.
        """
        source_convention = self._environment_path_str(source_artifacts_dir)
        target_convention = self._environment_path_str(target_artifacts_dir)

        staging = Path(
            tempfile.mkdtemp(prefix=".verifier-artifacts-", dir=artifacts_dir.parent)
        )
        try:
            entries = self._normalized_artifacts(artifacts, source_convention)
            entries.sort(
                key=lambda entry: not is_convention_entry(entry, source_convention)
            )
            for index, artifact in enumerate(entries):
                host_path = artifact_host_path(
                    artifacts_dir, artifact, seat_services=self.seat_services
                )
                if not host_path.exists():
                    continue

                if self.seat_services:
                    prior = self._find_conflicting_claim(host_path, artifact)
                    if prior is not None and not artifact_is_covered_by(
                        prior, artifact, seat_services=self.seat_services
                    ):
                        continue

                # Copying is blocking I/O; keep it off the shared event loop.
                refused = await asyncio.to_thread(
                    copy_via_tar, host_path, staging / str(index)
                )
                if refused:
                    self.logger.warning(
                        "Skipped %d unsafe entries in artifact %s, e.g. %s",
                        len(refused),
                        host_path,
                        refused[0],
                    )
                copy = staging / str(index) / host_path.name
                if not copy.exists():
                    continue

                target_source = self._upload_target_source(
                    artifact,
                    source_convention=source_convention,
                    target_convention=target_convention,
                )
                if copy.is_dir():
                    await target_env.empty_dirs([target_source], chmod=True)
                    await target_env.upload_dir(
                        source_dir=copy,
                        target_dir=target_source,
                    )
                    continue

                parent = PurePosixPath(target_source).parent.as_posix()
                if parent and parent != target_source:
                    await target_env.ensure_dirs([parent], chmod=True)
                await target_env.upload_file(
                    source_path=copy,
                    target_path=target_source,
                )
        finally:
            # Deleting a large staged tree is also blocking I/O.
            await asyncio.to_thread(shutil.rmtree, staging, ignore_errors=True)

    def sidecar_services(
        self,
        artifacts: Sequence[str | ArtifactConfig] | None = None,
    ) -> set[str]:
        """Names of non-main services referenced by the effective artifact set."""
        from harbor.models.task.artifacts import sidecar_services

        return sidecar_services([*self.artifacts, *(artifacts or [])])

    def _normalized_artifacts(
        self,
        artifacts: Sequence[str | ArtifactConfig] | None,
        convention_source: str,
    ) -> list[ArtifactConfig]:
        return with_convention_entry(
            [*self.artifacts, *(artifacts or [])],
            convention_source=convention_source,
        )

    async def _download_artifact(
        self,
        *,
        source_env: BaseEnvironment,
        artifacts_dir: Path,
        artifact: ArtifactConfig,
        convention_source: str,
    ) -> ArtifactManifestEntry:
        source = artifact.source
        service = effective_artifact_service(artifact)
        target = artifact_host_path(
            artifacts_dir, artifact, seat_services=self.seat_services
        )
        manifest_destination = self._manifest_destination(artifacts_dir, target)

        # Host targets may overlap across services when destinations or flat
        # non-seat paths coincide. Keep the first claimant and skip later ones
        # rather than overwriting (claims persist across collection passes).
        prior = self._find_conflicting_claim(target, artifact)
        if prior is not None:
            artifact_type = "file" if PurePosixPath(source).suffix else "directory"
            if not artifact_is_covered_by(
                prior, artifact, seat_services=self.seat_services
            ):
                self.logger.warning(
                    "Artifact collision: source %r (service %r) maps to host path "
                    "%s, which overlaps content already claimed by source %r (service %r); "
                    "keeping the first and skipping this one.",
                    source,
                    service,
                    target,
                    prior.source,
                    effective_artifact_service(prior),
                )
            return ArtifactManifestEntry(
                source=source,
                destination=manifest_destination,
                type=artifact_type,
                status="skipped",
                service=artifact.service,
                exclude=list(artifact.exclude) if artifact_type == "directory" else [],
            )
        self._claimed_targets.append((target, artifact))

        if (
            is_convention_entry(artifact, convention_source)
            and not artifact.destination
            and source_env.is_path_mounted(source, target)
            and not artifact.exclude
        ):
            return self._record_mounted_artifacts_dir(
                source=source,
                target=target,
                manifest_destination=manifest_destination,
                service=artifact.service,
                exclude=artifact.exclude,
            )

        is_windows = source_env.os == TaskOS.WINDOWS
        # Retain a best-effort manifest type if probing fails, but never use
        # that guess to select a Windows transfer.
        is_dir = not Path(source).suffix
        try:
            try:
                is_dir = await source_env.service_is_dir(
                    source,
                    service=artifact.service,
                    user=None if is_windows else "root",
                )
            except Exception:
                if is_windows:
                    raise

            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
                if artifact.exclude:
                    await source_env.service_download_dir_with_exclusions(
                        source_dir=source,
                        target_dir=target,
                        exclude=artifact.exclude,
                        service=artifact.service,
                    )
                else:
                    await source_env.service_download_dir(
                        source_dir=source,
                        target_dir=target,
                        service=artifact.service,
                    )
                artifact_type = "directory"
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                await source_env.service_download_file(
                    source_path=source,
                    target_path=target,
                    service=artifact.service,
                )
                artifact_type = "file"

            return ArtifactManifestEntry(
                source=source,
                destination=manifest_destination,
                type=artifact_type,
                status="ok",
                service=artifact.service,
                exclude=list(artifact.exclude) if is_dir else [],
            )
        except Exception:
            self.logger.debug(
                f"Failed to download artifact '{source}' from service "
                f"'{service}' (best-effort)",
                exc_info=True,
            )
            return ArtifactManifestEntry(
                source=source,
                destination=manifest_destination,
                type="directory" if is_dir else "file",
                status="failed",
                service=artifact.service,
                exclude=list(artifact.exclude) if is_dir else [],
            )

    def _record_mounted_artifacts_dir(
        self,
        *,
        source: str,
        target: Path,
        manifest_destination: str,
        service: str | None,
        exclude: Sequence[str],
    ) -> ArtifactManifestEntry:
        has_contents = target.exists() and any(target.iterdir())
        return ArtifactManifestEntry(
            source=source,
            destination=manifest_destination,
            type="directory",
            status="ok" if has_contents else "empty",
            service=service,
            exclude=list(exclude),
        )

    def _upload_target_source(
        self,
        artifact: ArtifactConfig,
        *,
        source_convention: str,
        target_convention: str,
    ) -> str:
        if is_convention_entry(artifact, source_convention):
            return target_convention
        namespace = artifact_seat_namespace(artifact, self.seat_services)
        if namespace is not None:
            return (
                PurePosixPath(target_convention)
                / namespace
                / source_relative_path(artifact.source)
            ).as_posix()
        return artifact.source

    @staticmethod
    def _environment_path_str(path: EnvironmentPath) -> str:
        if isinstance(path, PurePath):
            return path.as_posix()
        return path

    def _manifest_destination(self, artifacts_dir: Path, target: Path) -> str:
        if target == artifacts_dir:
            return "artifacts"
        return f"artifacts/{target.relative_to(artifacts_dir).as_posix()}"

    def _write_manifest(
        self,
        artifacts_dir: Path,
        new_entries: list[ArtifactManifestEntry],
    ) -> ArtifactManifest:
        """Write the manifest, appending to entries from earlier passes."""
        manifest_path = artifacts_dir / _MANIFEST_FILENAME

        existing_entries: list[ArtifactManifestEntry] = []
        if manifest_path.exists():
            try:
                existing_entries = [
                    ArtifactManifestEntry.model_validate(entry)
                    for entry in json.loads(manifest_path.read_text())
                ]
            except Exception:
                self.logger.debug(
                    "Failed to read existing artifacts manifest", exc_info=True
                )

        manifest = ArtifactManifest(entries=[*existing_entries, *new_entries])
        if not manifest.entries:
            return manifest

        try:
            manifest_path.write_text(json.dumps(manifest.to_json_data(), indent=2))
        except Exception:
            self.logger.debug("Failed to write artifacts manifest", exc_info=True)
        return manifest
