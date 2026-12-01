"""Validator for Agent Trajectory Interchange Format (ATIF) trajectories.

This module provides validation functionality for trajectory files following
the ATIF specification (RFC 0001).
"""

import json
import os
import re
from collections.abc import Iterator
from pathlib import Path, PureWindowsPath
from typing import Any, cast

from pydantic import ValidationError

from harbor.models.trajectories import Trajectory


MAX_SUBAGENT_DEPTH = 16
_Data = dict[str, Any]
_Edge = tuple[_Data | Path, Path | None, str]


def _objects(value: Any) -> Iterator[tuple[int, _Data]]:
    if isinstance(value, list):
        for index, item in enumerate(value):
            if isinstance(item, dict):
                yield index, cast(_Data, item)


class TrajectoryValidator:
    """Validator for ATIF trajectory format.

    Validates that trajectory JSON follows the schema defined in RFC 0001,
    using Pydantic models for validation.

    Always collects all validation errors before returning.
    """

    def __init__(self):
        """Initialize the validator."""
        self.errors: list[str] = []
        self._trajectory_dir: Path | None = None

    def _add_error(self, error: str) -> None:
        """Add an error to the error list.

        Args:
            error: Error message to add.
        """
        self.errors.append(error)

    def _is_url(self, path: str) -> bool:
        """Check if a path is a URL rather than a local file path.

        Args:
            path: The path to check.

        Returns:
            True if the path appears to be a URL, False otherwise.
        """
        # Check for scheme:// pattern (e.g., https://, s3://, gs://)
        return "://" in path

    def _local_path(
        self, path: str, base: Path | None, loc: str, strict: bool, ref: bool = False
    ) -> Path | None:
        try:
            if (strict or ref) and PureWindowsPath(path).anchor:
                raise ValueError("absolute path is not allowed")
            if strict and ".." in Path(path).parts:
                raise ValueError("path traversal is not allowed")
            if strict and "\\" in path:
                raise ValueError("backslashes are not allowed")
            if "\0" in path:
                raise ValueError("NUL bytes are not allowed")
            if self._is_url(path) and (
                not strict or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", path)
            ):
                if ref:
                    raise ValueError("URL is not a local subagent path")
                return None
            root = self._trajectory_dir
            if base is None or root is None:
                if ref:
                    raise ValueError("subagent ref requires a trajectory directory")
                return None
            resolved = base / path
            if strict or ref:
                resolved = resolved.resolve()
                if not resolved.is_relative_to(root):
                    raise ValueError("path escapes trajectory directory")
            return resolved
        except (OSError, ValueError, RuntimeError) as e:
            self._add_error(f"{loc}: {e}: {path!r}")
            return None

    def _validate_image_paths(
        self, trajectory_data: _Data, base: Path | None, prefix: str, strict: bool
    ) -> None:
        """Validate that all referenced local media paths exist.

        Covers image and (since ATIF-v1.8) audio content parts. URLs are skipped
        since they cannot be validated locally.

        Args:
            trajectory_data: The parsed trajectory dictionary.
        """
        if base is None and not strict:
            return

        def check_content_for_images(content: Any, location: str) -> None:
            """Check content field for media references."""
            if not isinstance(content, list):
                return
            for idx, part in enumerate(content):
                if not isinstance(part, dict):
                    continue
                part_type = part.get("type")
                if part_type in ("image", "audio"):
                    source = part.get("source", {})
                    if isinstance(source, dict):
                        image_path = source.get("path")
                        if isinstance(image_path, str) and image_path:
                            loc = f"{location}[{idx}].source.path"
                            full_path = self._local_path(image_path, base, loc, strict)
                            if full_path is not None and not os.path.exists(full_path):
                                self._add_error(
                                    f"{location}[{idx}].source.path: "
                                    f"referenced {part_type} file does not exist: "
                                    f"{image_path}"
                                )

        # Check all steps for image references
        for step_idx, step in _objects(trajectory_data.get("steps")):
            step_loc = f"{prefix}.steps[{step_idx}]"

            # Check message field
            message = step.get("message")
            if isinstance(message, list):
                check_content_for_images(message, f"{step_loc}.message")

            # Check observation results
            observation = step.get("observation")
            if isinstance(observation, dict):
                for res_idx, result in _objects(observation.get("results")):
                    content = result.get("content")
                    if isinstance(content, list):
                        check_content_for_images(
                            content,
                            f"{step_loc}.observation.results[{res_idx}].content",
                        )

    def validate(
        self,
        trajectory: dict[str, Any] | str | Path,
        validate_images: bool = True,
        *,
        validate_subagent_refs: bool = False,
        strict_paths: bool = False,
    ) -> bool:
        """Validate a complete trajectory.

        Args:
            trajectory: Trajectory to validate. Can be a dict, JSON string,
                       or path to a JSON file.
            validate_images: Whether to validate that referenced image paths exist.
                           Only applicable when trajectory is a file path.

        Returns:
            True if valid, False otherwise. All errors are collected in self.errors.
        """
        self.errors = []
        self._trajectory_dir = None
        root_file = None

        # Load trajectory if it's a string or path
        if isinstance(trajectory, (str, Path)):
            path = Path(trajectory)
            # Path.exists() can raise for oversized JSON strings on Python <3.14.
            if os.path.exists(path):
                self._trajectory_dir = path.parent.resolve()
                root_file = path.resolve() if validate_subagent_refs else None
                with open(path, "r") as f:
                    try:
                        trajectory = json.load(f)
                    except json.JSONDecodeError as e:
                        self._add_error(f"Invalid JSON: {e}")
                        return False
            else:
                try:
                    trajectory = json.loads(str(trajectory))
                except json.JSONDecodeError as e:
                    if isinstance(trajectory, Path):
                        self._add_error(f"File not found: {trajectory}")
                    else:
                        self._add_error(
                            f"Input string is not a valid file path and not valid JSON: {e}"
                        )
                    return False

        if not isinstance(trajectory, dict):
            self._add_error("Trajectory must be a JSON object/dict")
            return False

        self._validate_schema(trajectory, "trajectory")
        refs = validate_subagent_refs
        stack: list[tuple[Iterator[_Edge], int | Path | None]] = [
            (iter([(trajectory, self._trajectory_dir, "trajectory")]), None)
        ]
        expanded: dict[int | Path, tuple[int, _Data | None]] = {}
        while stack:
            edge = next(stack[-1][0], None)
            if edge is None:
                stack.pop()
                continue
            node, base, prefix = edge
            depth = len(stack) - 1
            key = node if isinstance(node, Path) else id(node)
            if depth == 0 and root_file is not None:
                key = root_file
            if any(key == parent for _, parent in stack):
                self._add_error(f"{prefix}: subagent trajectory cycle detected")
                continue
            if refs and depth > MAX_SUBAGENT_DEPTH:
                self._add_error(f"{prefix}: subagent depth over {MAX_SUBAGENT_DEPTH}")
                continue
            if key in expanded:
                previous, node = expanded[key]
                if not refs or previous >= depth:
                    continue
            elif isinstance(node, Path):
                target, node = node, None
                try:
                    if not target.is_file():
                        raise ValueError("file does not exist or is not regular")
                    loaded = json.loads(target.read_text())
                    if not isinstance(loaded, dict):
                        raise ValueError("Trajectory must be a JSON object/dict")
                    node = loaded
                    self._validate_schema(node, prefix)
                except (OSError, ValueError, RecursionError) as e:
                    self._add_error(f"{prefix}: cannot read subagent trajectory: {e}")
            expanded[key] = (depth, node)
            if node is None:
                continue
            if validate_images:
                self._validate_image_paths(node, base, prefix, strict_paths)
            stack.append((self._edges(node, base, prefix, refs, strict_paths), key))
        return len(self.errors) == 0

    def _validate_schema(self, trajectory: dict[str, Any], prefix: str) -> None:
        try:
            Trajectory(**trajectory)
        except ValidationError as e:
            # Convert Pydantic errors to our error format
            for error in e.errors():
                loc_str = ".".join(str(x) for x in error["loc"])
                if prefix != "trajectory":
                    loc_str = f"{prefix.removeprefix('trajectory.')}.{loc_str}"
                msg = error["msg"]
                error_type = error["type"]
                error_input = error.get("input")

                # Format the error message in a user-friendly way
                if error_type == "missing":
                    self._add_error(f"trajectory.{loc_str}: required field is missing")
                elif error_type == "extra_forbidden":
                    self._add_error(
                        f"trajectory.{loc_str}: unexpected field (not part of ATIF schema)"
                    )
                elif error_type.startswith("value_error"):
                    # Custom validation error from our validators
                    self._add_error(f"trajectory.{loc_str}: {msg}")
                elif error_type.startswith("type_error") or error_type in [
                    "string_type",
                    "int_type",
                    "float_type",
                    "dict_type",
                    "list_type",
                ]:
                    # Type mismatch error
                    # Include the actual value in the error message for better debugging
                    if error_input is not None:
                        self._add_error(
                            f"trajectory.{loc_str}: expected {error_type.replace('_', ' ')}, got {type(error_input).__name__}"
                        )
                    else:
                        self._add_error(f"trajectory.{loc_str}: {msg}")
                elif error_type == "literal_error":
                    # Literal/enum validation failed - include the actual invalid value
                    if error_input is not None:
                        self._add_error(
                            f"trajectory.{loc_str}: {msg}, got '{error_input}'"
                        )
                    else:
                        self._add_error(f"trajectory.{loc_str}: {msg}")
                else:
                    # Generic error
                    self._add_error(f"trajectory.{loc_str}: {msg}")

    def _edges(
        self, data: _Data, base: Path | None, prefix: str, refs: bool, strict: bool
    ) -> Iterator[_Edge]:
        ids = set()
        for index, child in _objects(data.get("subagent_trajectories")):
            if isinstance(child.get("trajectory_id"), str):
                ids.add(child["trajectory_id"])
            yield child, base, f"{prefix}.subagent_trajectories[{index}]"
        if not refs:
            return
        for i, step in _objects(data.get("steps")):
            observation = step.get("observation")
            if not isinstance(observation, dict):
                continue
            for j, result in _objects(observation.get("results")):
                for k, ref in _objects(result.get("subagent_trajectory_ref")):
                    location = f"{prefix}.steps[{i}].observation.results[{j}].subagent_trajectory_ref[{k}]"
                    path, ref_id = ref.get("trajectory_path"), ref.get("trajectory_id")
                    if isinstance(path, str):
                        location += ".trajectory_path"
                        target = self._local_path(path, base, location, strict, True)
                        if target is not None:
                            yield target, target.parent, f"{location} ({path})"
                    elif isinstance(ref_id, str) and ref_id not in ids:
                        self._add_error(
                            f"{location}.trajectory_id: dangling embedded trajectory_id {ref_id!r}"
                        )

    def get_errors(self) -> list[str]:
        """Get all validation errors.

        Returns:
            List of error messages.
        """
        return self.errors


def validate_trajectory(
    trajectory: dict[str, Any] | str | Path,
    validate_images: bool = True,
    *,
    validate_subagent_refs: bool = False,
    strict_paths: bool = False,
) -> bool:
    """Validate a trajectory against the ATIF schema.

    Args:
        trajectory: Trajectory to validate (dict, JSON string, or file path).

    Returns:
        True if valid, False otherwise.
    """
    validator = TrajectoryValidator()
    return validator.validate(
        trajectory,
        validate_images,
        validate_subagent_refs=validate_subagent_refs,
        strict_paths=strict_paths,
    )


def main():
    """CLI entrypoint for trajectory validation."""
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        description="Validate Agent Trajectory Interchange Format (ATIF) trajectory files"
    )
    parser.add_argument(
        "trajectory_file",
        type=str,
        help="Path to the trajectory JSON file to validate",
    )
    parser.add_argument(
        "--no-validate-images",
        action="store_true",
        help="Skip validation of referenced image file paths",
    )

    parser.add_argument("--validate-subagents", action="store_true")
    parser.add_argument("--strict-paths", action="store_true")
    args = parser.parse_args()

    trajectory_path = Path(args.trajectory_file)

    if not trajectory_path.exists():
        print(f"Error: File not found: {trajectory_path}", file=sys.stderr)
        sys.exit(1)

    validator = TrajectoryValidator()

    # Use ASCII fallbacks for checkmark/cross on Windows with limited encodings
    try:
        # Test if we can encode these characters
        "✓✗".encode(sys.stdout.encoding or "utf-8")
        check_mark = "✓"
        cross_mark = "✗"
    except (UnicodeEncodeError, LookupError):
        check_mark = "[OK]"
        cross_mark = "[FAILED]"

    try:
        is_valid = validator.validate(
            trajectory_path,
            validate_images=not args.no_validate_images,
            validate_subagent_refs=args.validate_subagents,
            strict_paths=args.strict_paths,
        )

        if is_valid:
            print(f"{check_mark} Trajectory is valid: {trajectory_path}")
            sys.exit(0)
        else:
            print(
                f"{cross_mark} Trajectory validation failed: {trajectory_path}",
                file=sys.stderr,
            )
            print(f"\nFound {len(validator.errors)} error(s):", file=sys.stderr)
            for error in validator.errors:
                print(f"  - {error}", file=sys.stderr)
            sys.exit(1)

    except Exception as e:
        print(f"{cross_mark} Validation error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
