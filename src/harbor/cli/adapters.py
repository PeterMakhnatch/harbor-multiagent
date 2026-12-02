from __future__ import annotations

import re
import stat
from pathlib import Path
from typing import Annotated

from typer import Argument, Option, Typer

adapters_app = Typer(
    no_args_is_help=True, context_settings={"help_option_names": ["-h", "--help"]}
)


def _parse_path(value: str | Path) -> Path:
    raw = str(value)
    if not raw.strip() or any(ord(char) < 32 or ord(char) == 127 for char in raw):
        print("Error: path must not be blank or contain control characters.")
        raise SystemExit(1)
    return Path(raw)


def _resolve_adapter_dir(path: Path) -> Path:
    if not path.is_absolute() and ".." in path.parts:
        print("Error: relative adapter paths must not contain '..'.")
        raise SystemExit(1)
    if path.is_dir():
        return path
    if not path.is_absolute():
        root = Path("adapters")
        candidate = root / path
        if not candidate.resolve().is_relative_to(root.resolve()):
            print("Error: adapter lookup must stay within adapters/ directory.")
            raise SystemExit(1)
        if candidate.is_dir():
            return candidate
    print(f"Error: adapter directory not found: {str(path)!r}")
    raise SystemExit(1)


def _validate_output_path(output: Path) -> None:
    if output.name == "..":
        print(f"Error: output must be a file: {str(output)!r}")
        raise SystemExit(1)
    try:
        mode = output.stat().st_mode
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(mode):
            print(f"Error: output must be a file: {str(output)!r}")
            raise SystemExit(1)
    for parent in output.parents:
        if parent.is_dir():
            break
        if parent.exists() or parent.is_symlink():
            print(f"Error: output parent is not a directory: {str(parent)!r}")
            raise SystemExit(1)


@adapters_app.command()
def init(
    adapter_id: Annotated[
        str | None,
        Argument(
            help=(
                "Adapter ID (lowercase, no spaces). Leave empty to derive from --name."
            ),
        ),
    ] = None,
    adapters_dir: Annotated[
        Path,
        Option(
            "--adapters-dir",
            help="Directory in which to create the adapter folder.",
        ),
    ] = Path("adapters"),
    name: Annotated[
        str | None,
        Option(
            "--name",
            "-n",
            help="Vanilla benchmark name (e.g., SWE-bench, MLEBench)",
        ),
    ] = None,
    description: Annotated[
        str | None,
        Option("--description", "-d", help="One-line adapter description for README"),
    ] = None,
    source_url: Annotated[
        str | None,
        Option("--source-url", help="Source repository or paper URL"),
    ] = None,
    license_name: Annotated[
        str | None,
        Option("--license", help="Dataset/benchmark license (for README)"),
    ] = None,
) -> None:
    """Launch the rich interactive wizard to initialize a new adapter template."""
    from harbor.cli.adapter_wizard import _ADAPTER_ID_PATTERN, AdapterWizard

    if adapter_id is not None and not re.fullmatch(_ADAPTER_ID_PATTERN, adapter_id):
        print(
            "Error: adapter ID must be lowercase letters/digits with optional "
            "dashes and not start/end with a dash."
        )
        raise SystemExit(1)

    wizard = AdapterWizard(
        adapters_dir,
        name=name,
        adapter_id=adapter_id,
        description=description,
        source_url=source_url,
        license_name=license_name,
    )
    wizard.run()


@adapters_app.command()
def review(
    path: Annotated[
        Path,
        Option(
            "--path",
            "-p",
            help="Path to the adapter directory to review.",
            parser=_parse_path,
            metavar="PATH",
        ),
    ],
    agent: Annotated[
        str,
        Option(
            "--agent",
            "-a",
            help="Agent for AI review: 'claude' or 'codex'.",
        ),
    ] = "claude",
    skip_ai: Annotated[
        bool,
        Option(
            "--skip-ai",
            help="Skip AI review, run only structural validation.",
        ),
    ] = False,
    model: Annotated[
        str | None,
        Option(
            "--model",
            "-m",
            help="Model for AI review. If not set, uses the agent's default model.",
        ),
    ] = None,
    original_fork_repo: Annotated[
        Path | None,
        Option(
            "--original-fork-repo",
            help="Path to the original benchmark fork repo for cross-review.",
            parser=_parse_path,
            metavar="PATH",
        ),
    ] = None,
    output: Annotated[
        Path,
        Option(
            "--output",
            "-o",
            help="Save review to a Markdown file.",
            parser=_parse_path,
            metavar="PATH",
        ),
    ] = Path("adapter-review-report.md"),
) -> None:
    """Review an adapter for structural compliance and code quality.

    Runs in up to three parts:

    1. Structural validation — checks required files, JSON schemas, canary strings,
       PR links, README sections, and cross-file consistency. No AI needed.

    2. AI review — uses an AI agent to perform a semantic code review.
       Supports --agent claude (local Claude Code) or --agent codex (local Codex CLI).
       Both run locally and read files from the adapter directory.
       Uses the agent's default model unless --model is specified.
       Use --skip-ai to run only structural validation.

    3. Original fork review (optional) — if --original-fork-repo is provided,
       reviews the forked benchmark repo for consistency with the adapter:
       fork existence/structure, README instructions, modifications, bug fixes,
       and alignment with Harbor parity settings.

    Results are saved to a Markdown report (default: adapter-review-report.md).
    """
    from harbor.cli.adapter_review import (
        _SUPPORTED_AGENTS,
        run_ai_review,
        run_structural_validation,
        save_review,
    )

    if agent not in _SUPPORTED_AGENTS:
        print("Error: review agent must be 'claude' or 'codex'.")
        raise SystemExit(1)

    try:
        adapter_dir = _resolve_adapter_dir(_parse_path(path))
        output = _parse_path(output)
        _validate_output_path(output)
        fork_dir = None
        if original_fork_repo is not None:
            fork_dir = _parse_path(original_fork_repo)
            if not fork_dir.is_dir():
                print(f"Error: fork repo directory not found: {str(fork_dir)!r}")
                raise SystemExit(1)
    except (OSError, RuntimeError) as exc:
        print(f"Error: invalid review path: {exc!r}")
        raise SystemExit(1) from exc

    print(f"=== Adapter Review: {adapter_dir.name} ===")

    # Part 1: Structural validation
    print("\n--- Part 1: Structural Validation ---")
    passed, structural_md = run_structural_validation(adapter_dir)

    # Part 2: AI review (includes fork review if --original-fork-repo provided)
    ai_md = ""
    if not skip_ai:
        print("\n--- Part 2: AI Review ---")
        ai_md = run_ai_review(adapter_dir, agent=agent, model=model, fork_dir=fork_dir)
    else:
        print("\n--- Part 2: AI Review (skipped) ---")

    # Save combined report
    try:
        save_review(
            adapter_dir.name, structural_md, ai_md, output, agent=agent, model=model
        )
    except OSError as exc:
        print(f"Error: unable to save review: {exc!r}")
        raise SystemExit(1) from exc

    if not passed:
        raise SystemExit(1)
