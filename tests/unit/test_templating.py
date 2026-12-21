import errno
import os
import signal
from pathlib import Path
from unittest.mock import Mock

import jinja2.utils
import pytest
from jinja2 import Environment, StrictUndefined, TemplateError

from harbor.trial.simulated_user import (
    DEFAULT_USER_PERSONA,
    DEFAULT_USER_PROMPT_TEMPLATE,
    render_user_prompt,
)
from harbor.utils import templating
from harbor.utils.templating import render_prompt_template

pytestmark = pytest.mark.unit


@pytest.fixture(params=["agent", "user"])
def render_template(request, tmp_path):
    def render(source, instruction="first <&> line\nsecond {{ 7 * 7 }} line"):
        path = tmp_path / "prompt.j2"
        path.write_text(source)
        if request.param == "agent":
            return render_prompt_template(path, instruction)
        return render_user_prompt(instruction, "", path)

    return render


@pytest.mark.parametrize(
    "source",
    [
        "{{ instruction }}\n",
        "{% if instruction %}\n  {{ instruction | upper | indent(2) }}\n{% endif %}",
        "{% for line in instruction.splitlines() %}{{ loop.index }}: {{ line.strip() }}\n{% endfor %}",
        "{% macro wrap(text) %}<task>{{ text }}</task>{% endmacro %}{{ wrap(instruction) }}",
        "{% set ns = namespace(n=0) %}{% for i in range(3) %}{% set ns.n = ns.n + i %}{% endfor %}{{ ns.n }} {{ instruction }}",
        "{% set xs = [] %}{% for line in instruction.splitlines() %}{% set unused = xs.append(line) %}{% endfor %}{{ xs | join(';') }}",
        "{{ instruction | replace('first', 'start') }} {{ '{0}'.format(instruction) }}",
        "{{ instruction }} {{ cycler('a', 'b').next() }} {{ dict(x=1).x }}",
    ],
)
def test_rendering_matches_legacy(render_template, source):
    source = "{{ bridge_instructions | default('') }}" + source
    instruction = "first <&> line\nsecond {{ 7 * 7 }} line"
    expected = (
        Environment(undefined=StrictUndefined)
        .from_string(source)
        .render(instruction=instruction, bridge_instructions="")
    )
    assert render_template(source, instruction) == expected


def test_shipped_prompt_matches_legacy(render_template):
    source = (
        Path(__file__).resolve().parents[2] / "examples/prompts/cheating_agent.md.j2"
    ).read_text()
    source = "{{ bridge_instructions | default('') }}" + source
    expected = (
        Environment(undefined=StrictUndefined)
        .from_string(source)
        .render(instruction="Task", bridge_instructions="")
    )
    assert render_template(source, "Task") == expected


def test_default_user_prompt_matches_legacy():
    expected = (
        Environment(undefined=StrictUndefined)
        .from_string(DEFAULT_USER_PROMPT_TEMPLATE)
        .render(
            instruction="Task",
            bridge_instructions="Bridge",
            persona=DEFAULT_USER_PERSONA,
        )
    )
    assert render_user_prompt("Task", "Bridge") == expected


@pytest.mark.parametrize(
    "expression",
    [
        "instruction.__class__.__name__",
        "cycler.__init__.__globals__.keys()",
        "(cycler | attr('__init__') | attr('__globals__')).keys()",
        "cycler['__init__']['__globals__'].keys()",
        "'{0.__class__}'.format(instruction)",
    ],
)
def test_sandbox_blocks_internal_access(render_template, expression):
    source = (
        "{{ bridge_instructions | default('') }}{{ instruction }}{{ "
        + expression
        + " }}"
    )
    with pytest.raises((ValueError, TemplateError)):
        render_template(source)


def test_no_fallback(render_template, monkeypatch):
    probe = Mock(return_value="legacy")
    monkeypatch.setattr(jinja2.utils, "harbor_template_probe", probe, raising=False)
    source = (
        "{{ bridge_instructions | default('') }}{{ instruction }}"
        "{{ cycler.__init__.__globals__.harbor_template_probe() }}"
    )
    with pytest.raises((ValueError, TemplateError)):
        render_template(source, "Task")
    probe.assert_not_called()


def test_instruction_is_not_evaluated(render_template):
    instruction = "{{ cycler.__init__.__globals__ }}"
    assert (
        render_template(
            "{{ bridge_instructions | default('') }}{{ instruction }}", instruction
        )
        == instruction
    )


def test_validation_still_applies(render_template):
    with pytest.raises(ValueError, match="instruction"):
        render_template("{{ bridge_instructions | default('') }}")
    with pytest.raises((ValueError, TemplateError)):
        render_template("{{ bridge_instructions }}{{ instruction }}{{ unknown }}")
    with pytest.raises((ValueError, TemplateError)):
        render_template("{{ instruction }}{% if %}")


def test_sandbox_error_identifies_template(tmp_path, render_template):
    with pytest.raises((ValueError, TemplateError)) as exc_info:
        render_template(
            "{{ bridge_instructions | default('') }}{{ instruction.__class__.__name__ }}"
        )
    assert str(tmp_path / "prompt.j2") in str(exc_info.value)


def test_prompt_template_accepts_regular_symlink(tmp_path):
    target = tmp_path / "target.j2"
    target.write_bytes("é {{ instruction }}".encode("utf-8"))
    path = tmp_path / "prompt.j2"
    path.symlink_to(target.name)

    assert render_prompt_template(path, "Task") == "é Task"


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX file descriptors")
@pytest.mark.parametrize("kind", ["directory", "device"])
def test_prompt_template_rejects_nonregular_file_and_closes_fd(
    tmp_path, monkeypatch, kind
):
    path = tmp_path if kind == "directory" else Path(os.devnull)
    original_open = os.open
    opened_fds = []

    def tracked_open(*args, **kwargs):
        fd = original_open(*args, **kwargs)
        opened_fds.append(fd)
        return fd

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", tracked_open)
        with pytest.raises(ValueError, match="not a regular file"):
            render_prompt_template(path, "Task")

    (fd,) = opened_fds
    try:
        os.fstat(fd)
    except OSError as exc:
        assert exc.errno == errno.EBADF
    else:
        os.close(fd)
        pytest.fail("The rejected file descriptor is still open")


@pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="requires POSIX alarms")
def test_prompt_template_rejects_fifo(tmp_path):
    path = tmp_path / "prompt.fifo"
    os.mkfifo(path)

    def blocked(*_):
        raise AssertionError("Prompt validation blocked on FIFO")

    handler = signal.signal(signal.SIGALRM, blocked)
    signal.alarm(2)
    try:
        with pytest.raises(ValueError, match="not a regular file"):
            render_prompt_template(path, "Task")
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, handler)


@pytest.mark.parametrize("dangling_symlink", [False, True])
def test_prompt_template_missing_file_message(tmp_path, dangling_symlink):
    path = tmp_path / "prompt.j2"
    if dangling_symlink:
        path.symlink_to("missing.j2")

    with pytest.raises(FileNotFoundError) as exc_info:
        render_prompt_template(path, "Task")

    assert str(exc_info.value) == f"Template file not found: {path}"


def test_prompt_template_requires_valid_utf8(tmp_path):
    path = tmp_path / "prompt.j2"
    path.write_bytes(b"\xff {{ instruction }}")

    with pytest.raises(ValueError, match="UTF-8") as exc_info:
        render_prompt_template(path, "Task")

    assert str(path) in str(exc_info.value)


def test_prompt_template_size_limit_is_inclusive_and_counts_bytes(
    tmp_path, monkeypatch
):
    path = tmp_path / "prompt.j2"
    source = "é {{ instruction }}".encode("utf-8")
    monkeypatch.setattr(templating, "MAX_PROMPT_TEMPLATE_BYTES", len(source))
    path.write_bytes(source)
    assert render_prompt_template(path, "Task") == "é Task"

    path.write_bytes(source + b" ")
    with pytest.raises(ValueError, match="exceeds maximum size"):
        render_prompt_template(path, "Task")


def test_prompt_template_rejects_growth_after_fstat(tmp_path, monkeypatch):
    path = tmp_path / "prompt.j2"
    source = b"{{ instruction }}"
    path.write_bytes(source)
    monkeypatch.setattr(templating, "MAX_PROMPT_TEMPLATE_BYTES", len(source))
    original_fstat = os.fstat

    def fstat_then_grow(fd):
        result = original_fstat(fd)
        with path.open("ab") as stream:
            stream.write(b" ")
        return result

    monkeypatch.setattr(os, "fstat", fstat_then_grow)
    with pytest.raises(ValueError, match="exceeds maximum size"):
        render_prompt_template(path, "Task")
