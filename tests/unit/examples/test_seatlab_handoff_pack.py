import asyncio
from pathlib import Path

import pytest

from examples import native_evidence as evidence
from examples.seatlab.handoff_channel import pack
from harbor.models.job.config import JobConfig
from harbor.models.task.task import Task


@pytest.fixture(scope="module")
def dataset(tmp_path_factory):
    root = tmp_path_factory.mktemp("dispatch-orders") / "pack"
    summary = pack.create(root, "balanced")
    manifest, pin = pack.verified(root, summary["pack_sha256"])
    return root, manifest, pin


def test_shipped_jobs_resolve_the_same_orders_with_different_observations(
    dataset, tmp_path
):
    root, manifest, _ = dataset
    keys: dict[str, set[str]] = {}
    for side in pack.SIDES:
        for arm in pack.ARMS:
            assert manifest["reference"][side] == {"fresh": 72, "silent": 36}
            cfg = JobConfig.model_validate(
                pack.job(root, manifest, side, arm, tmp_path, False)
            )
            assert (
                cfg.n_attempts == 1
                and cfg.retry.max_retries == 0
                and len(cfg.datasets) == 1
            )
            paths = [c.path for c in asyncio.run(cfg.datasets[0].get_task_configs())]
            assert len(paths) == 72 and all(isinstance(p, Path) for p in paths)
            names = {p.name for p in paths if p is not None}
            assert len(names) == 72 and (side not in keys or keys[side] == names)
            keys[side] = names
            assert {(p.seat, p.name) for p in cfg.participants} == {
                ("inventory", "oracle"),
                ("dispatch", "oracle"),
            }
            subset = JobConfig.model_validate(
                pack.job(root, manifest, side, arm, tmp_path, True)
            )
            selected = [Task(t.path) for t in subset.tasks if t.path is not None]
            assert len(selected) == 2 and all(
                t.name == "harbor/dispatch-handoff" for t in selected
            )
            reference = {r["key"]: r["reference"][arm] for r in manifest["worlds"]}
            assert sorted(reference[t.task_dir.name] for t in selected) == (
                [1, 1] if arm == "fresh" else [0, 1]
            )
    assert keys["train"].isdisjoint(keys["holdout"])


def test_shortcut_is_a_deliberate_negative_control(dataset):
    _, balanced, _ = dataset
    shortcut = pack.manifest("shortcut", pack.template())
    assert shortcut["reference"] == {
        "train": {"fresh": 72, "silent": 72},
        "holdout": {"fresh": 72, "silent": 0},
    }
    assert {r["key"]: r["reference"] for r in shortcut["worlds"]} == {
        r["key"]: r["reference"] for r in balanced["worlds"]
    }
    assert shortcut["ceilings"]["holdout"]["solo_best"] == 48


def test_relocated_pack_rechecks_every_staged_source_and_mode(tmp_path):
    src = tmp_path / "release"
    pin = pack.create(src, "balanced")["pack_sha256"]
    moved = src.rename(tmp_path / "another-name")
    manifest, actual = pack.verified(moved, pin)
    assert actual == pin
    with pytest.raises(FileExistsError):
        pack.create(moved, "balanced")
    with pytest.raises(ValueError, match="commitment"):
        pack.verified(moved, "sha256:" + "0" * 64)
    row = manifest["worlds"][0]
    a = moved / row["side"] / "fresh" / row["key"]
    b = moved / row["side"] / "silent" / row["key"]
    assert (a / "instructions/dispatch.md").read_bytes() == (
        b / "instructions/dispatch.md"
    ).read_bytes()
    assert (a / pack.SCENARIO).read_bytes() != (b / pack.SCENARIO).read_bytes()
    script = a / "tests/test.sh"
    script.chmod(0o644)
    with pytest.raises(ValueError, match="changed native task file"):
        pack.verified(moved, pin)
    assert (b / "tests/test.sh").stat().st_mode & 0o111
    script.chmod(0o755)
    (b / pack.SCENARIO).unlink()
    (b / pack.SCENARIO).symlink_to(a / pack.SCENARIO)
    with pytest.raises(evidence.Invalid):
        pack.verified(moved, pin)
    with pytest.raises(ValueError, match="outside"):
        pack.job(moved, manifest, "train", "fresh", moved / "jobs", False)
