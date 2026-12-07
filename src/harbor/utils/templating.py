"""
Utility functions for template rendering with Jinja2 support.
"""

import os
import stat
from pathlib import Path

from jinja2 import (
    StrictUndefined,
    TemplateSyntaxError,
    UndefinedError,
    meta,
)
from jinja2.sandbox import SandboxedEnvironment

MAX_PROMPT_TEMPLATE_BYTES = 1 * 1024 * 1024


def read_bounded_regular_file(path: Path, max_bytes: int) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        raise
    except OSError as exc:
        # Some systems reject directories or devices before we can fstat them.
        if not stat.S_ISREG(path.stat().st_mode):
            raise ValueError(f"File {path} is not a regular file") from exc
        raise
    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise ValueError(f"File {path} is not a regular file")
        if file_stat.st_size > max_bytes:
            raise ValueError(f"File {path} exceeds maximum size of {max_bytes} bytes")

        chunks: list[bytes] = []
        remaining = max_bytes + 1
        read_size = max(file_stat.st_size + 1, 64 * 1024)
        while remaining > 0:
            chunk = os.read(fd, min(remaining, read_size))
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
            remaining -= len(chunk)
            read_size = 64 * 1024
        raise ValueError(f"File {path} exceeds maximum size of {max_bytes} bytes")
    finally:
        os.close(fd)


def create_prompt_environment() -> SandboxedEnvironment:
    return SandboxedEnvironment(undefined=StrictUndefined)


def render_prompt_template(template_path: Path, instruction: str) -> str:
    """
    Render a prompt template with the given instruction.

    Args:
        template_path: Path to the Jinja2 template file
        instruction: The instruction text to render in the template

    Returns:
        Rendered prompt content as a string

    Raises:
        FileNotFoundError: If the template file doesn't exist
        ValueError: If the template file is non-regular, oversized, invalid UTF-8,
            or doesn't include an "instruction" variable
    """
    try:
        template_content = read_bounded_regular_file(
            template_path, MAX_PROMPT_TEMPLATE_BYTES
        ).decode("utf-8")
    except FileNotFoundError as e:
        raise FileNotFoundError(f"Template file not found: {template_path}") from e
    except UnicodeDecodeError as e:
        raise ValueError(f"Prompt template {template_path} is not valid UTF-8") from e

    # Check if the template actually uses the instruction variable
    # Use Jinja2's meta module to parse and find all undefined variables
    env_for_parsing = create_prompt_environment()
    try:
        ast = env_for_parsing.parse(template_content)
        undeclared_variables = meta.find_undeclared_variables(ast)

        if "instruction" not in undeclared_variables:
            raise ValueError(
                f"Prompt template {template_path} must include an 'instruction' "
                f"variable. Use {{{{ instruction }}}} (jinja2 syntax) in your template."
            )
    except TemplateSyntaxError:
        # Fallback to simple string check if parsing fails
        if (
            "{{ instruction }}" not in template_content
            and "{{instruction}}" not in template_content
        ):
            raise ValueError(
                f"Prompt template {template_path} must include an 'instruction' "
                f"variable. Use {{{{ instruction }}}} (jinja2 syntax) in your template."
            )

    try:
        # Use StrictUndefined to catch missing variables
        env = create_prompt_environment()
        template = env.from_string(template_content)
        return template.render(instruction=instruction)
    except UndefinedError as e:
        # Missing variable error
        raise ValueError(
            f"Prompt template {template_path} has undefined variables. Error: {e}"
        ) from e
    except Exception as e:
        raise ValueError(f"Error rendering prompt template {template_path}: {e}") from e
