import pytest

from harbor.utils.path_filter import filter_paths_by_patterns


@pytest.mark.unit
@pytest.mark.parametrize(
    "control_character",
    ["\x00", "\x01", "\x1f", "\x7f", "\n"],
    ids=["nul", "c0-low", "c0-high", "del", "newline"],
)
@pytest.mark.parametrize(
    ("input_position", "error_label"),
    [
        ("path", "path"),
        ("include", "include pattern"),
        ("exclude", "exclude pattern"),
    ],
)
def test_filter_paths_rejects_ascii_control_characters(
    control_character: str,
    input_position: str,
    error_label: str,
) -> None:
    paths = ["valid.txt"]
    include = None
    exclude = None
    if input_position == "path":
        paths.append(f"invalid{control_character}path.txt")
    elif input_position == "include":
        include = [f"invalid{control_character}*"]
    else:
        exclude = [f"invalid{control_character}*"]

    with pytest.raises(ValueError, match=error_label) as exc_info:
        filter_paths_by_patterns(paths, include=include, exclude=exclude)

    assert repr(control_character)[1:-1] in str(exc_info.value)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("paths", "include", "exclude"),
    [
        (["keep.txt", "excluded\npath.txt"], ["keep.txt"], None),
        (["keep.txt"], ["keep.txt", "unused\n*.log"], None),
        (["keep.txt"], ["keep.txt"], ["unused\n*.log"]),
    ],
    ids=[
        "path-filtered-by-include",
        "unused-include-pattern",
        "unused-exclude-pattern",
    ],
)
def test_filter_paths_validates_values_irrelevant_to_filtering(
    paths: list[str],
    include: list[str] | None,
    exclude: list[str] | None,
) -> None:
    with pytest.raises(ValueError):
        filter_paths_by_patterns(paths, include=include, exclude=exclude)
