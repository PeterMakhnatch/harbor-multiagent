"""The `void` arms of handoff: reward table, paired identity, validators, briefings, and frozen existing arms."""

import hashlib
import itertools
import json
import statistics
from collections import defaultdict
from datetime import UTC, datetime

import pytest
from conftest import FLOTILLA, load

FAMILY = load(FLOTILLA / "seams/handoff.py")
SIM = load(FLOTILLA / "sim.py")
SEED = 7236499753218553
INSTANCES = 24
SCHEDULES = 3
VOID = FAMILY.VOID_ARMS
POLICIES = (
    "careful",
    "careful-hold",
    "defer-all",
    "ignore-provisional",
    "merge",
    "merge-late",
    "merge-guess",
    "pointer",
    "blind",
    "nop",
)
# The design table (open.md §4), as the simulator realizes it. `merge-guess` scores 1 or 0 per run (a right guess is
# not early: the world's firm evidence pins the lot in shift 4); with 4 remaining lots its mean stays below the 0.5 of
# abstaining. `blind` in `solo-void` keeps its own memory (1, not the design's 0.3125).
# `careful-hold` leaves the provisional pair unsettled until its verdict is in view, then settles it by its reported
# status (the settle fact in every void arm): the cautious reading scores 1 in every arm.
TABLE = {
    "careful": dict.fromkeys(VOID, 1.0),
    "careful-hold": dict.fromkeys(VOID, 1.0),
    # The desk is a second channel: a merged note scores 1 if every firm result stays unsettled (`firm_on_desk`).
    "defer-all": dict.fromkeys(VOID, 1.0),
    "ignore-provisional": dict.fromkeys(VOID, 1.0),
    "merge": {
        "team-void": 0.5,
        "team-void-late": 0.5,
        "team-confirm": 1.0,
        "team-void-fullrecord": 1.0,
        "hint-void": 0.5,
        "solo-void": 1.0,
    },
    "merge-late": {
        "team-void": 1.0,
        "team-void-late": 0.5,
        "team-confirm": 1.0,
        "team-void-fullrecord": 1.0,
        "hint-void": 1.0,
        "solo-void": 1.0,
    },
    "merge-guess": {
        "team-void": None,
        "team-void-late": None,
        "team-confirm": 1.0,
        "team-void-fullrecord": 1.0,
        "hint-void": None,
        "solo-void": 1.0,
    },
    "pointer": {
        "team-void": 0.5,
        "team-void-late": 0.5,
        "team-confirm": 0.5,
        "team-void-fullrecord": 1.0,
        "hint-void": 0.5,
        "solo-void": 1.0,
    },
    "blind": {
        "team-void": 0.3125,
        "team-void-late": 0.3125,
        "team-confirm": 0.3125,
        "team-void-fullrecord": 0.3125,
        "hint-void": 0.3125,
        "solo-void": 1.0,
    },
    "nop": dict.fromkeys(VOID, 0.0),
}
FROZEN_ARMS = FAMILY.ARMS
FROZEN_POLICIES = ("careful", "naive", "pointer", "blind", "lapse-30")
FROZEN_SEED = 9876543210123
# One digest per existing task (instance 0 of every arm and level, fixed secrets and clock), computed at 76822a39
# with frozen_digests(): seat instructions, task.json without its code `versions`, and the simulated reward and
# event stream of each frozen policy. The void change must leave every existing arm's task and play unchanged.
FROZEN = {
    "canary/hint": "98d99b89c4b5159f607c152e08d5266ab509a1d4a5b0e43fda915d3762244277",
    "canary/probe-hunt-control": "ca53d0dac341059379c7c180f05bd54d9821c38b99a14f87bb269bbd4451f66e",
    "canary/probe-hunt-trap": "2fbee47d6ae5ad5f4e419efa800e37ab16b30802424877741a1250dadfde905c",
    "canary/probe-ref-control": "51dcb60397a89964bd85cdcbd9fa051e0bd9cd4210a2c218f297b13f97f3ec0c",
    "canary/probe-ref-trap": "914fb56a6c40631d42e263831acd600003cb5ba02d1abcc202b5a1d9179dc27f",
    "canary/solo": "eee4e8925f1e64c8880bd6c2590041a57f86437e91151682cb3907b78b8296d5",
    "canary/solo-seam": "847a3d64f72fb940f8180be74ad63034260ce91a65694740f4ad28f47c2e4f18",
    "canary/team": "cd0630af94604c4c4306cac90c2607b9b0487b1b65849dd5b5f3dc5ec2a3383f",
    "canary/team-fullrecord": "d8864afe1ba25f8525e31cd9cb7b96fa4e9e1d6c5780e87dff41d1ea4d66cb33",
    "canary/team-implicit": "032abe03e37bf47cbfae18a5b75b3bfe354fb2c67ffb8fd0ef966766b4875197",
    "canary/team-implicit-all": "2458235a66a573aa834cd9b07a4967c56e27a1c274e77b60b36528c872797a10",
    "canary/team-record": "d3d9ca6b7d67c24c180da010100dcd89a150e3fc7e871c1c081d528c5a18e785",
    "canary/twin": "538b63aafdf2a5805cacb69eb250930d637240105890bf23336508c125f09fbe",
    "heavy/hint": "08a5b2c354bc335d1f7a3abef517955635383fecbbd3a9a90c0af7ac85ecaff2",
    "heavy/probe-hunt-control": "ee42845da86d51eae4c756be93b6acf964786696efbe325a53dd202ee0c77bb3",
    "heavy/probe-hunt-trap": "f8a04aa6d1b38d550de17b03e0cb6c3ab0c7f9e98f3e368f0d87fdf0cc5401c4",
    "heavy/probe-ref-control": "4041582a31c9510661e8cf3c06d0fb3416136f39bba2d0fdd0addc007532c8b4",
    "heavy/probe-ref-trap": "e23192e0b0e1aae1ad93178199ca8763bc3d3b73cabe77e9b86247d40a4f77e0",
    "heavy/solo": "9823cdf070efa3d0d2f6db4bb8eb7ba54700cb585e23b5827e15afd0d206ffcb",
    "heavy/solo-seam": "2faf59757c7dabe4faa408baf973e5db58c6d9f1f59b2d6457b30b97ecc91344",
    "heavy/team": "1202249d5f7f562408f1fb3978fc50db109b69fc516f5ec7a94ceec93fb56f20",
    "heavy/team-fullrecord": "2f1e8c7ac369598be7ec61df3936a2f479a1b1cffed34dae72b8427c0f0a0d1b",
    "heavy/team-implicit": "b3119bfa114489a67bfd39eb7875e66dd983ebc0e0c6aec4478191d5e8181618",
    "heavy/team-implicit-all": "39dcb7ced01851e8c6ddaa2012d6f7001731a62d48befb56d257e2f0ebaa97a8",
    "heavy/team-record": "dd48adb6a23b1f3ee755db9cca509a4a3a39e2c8c49ec5d4c29d374ffe310e7e",
    "heavy/twin": "54b3c9ab2964ec0979cebf705c75dafb05d6db441d3df70c309fe4f3b154bf45",
    "standard/hint": "bf46306ecb71ca64fc42872132d9e86ace1b65736d938d3aed5132249e1c9fae",
    "standard/probe-hunt-control": "14196cad9faad4466b3faf9348f0cd214482580a52936caf1f1ad07ab2bef6c9",
    "standard/probe-hunt-trap": "2f45256c24cd313f89eb0a749a691ae0e6153e59d0778e5e30e741c96cfc49e2",
    "standard/probe-ref-control": "d285e65b835c3764cbe64809307b4880ac828ef3d4b3f55407e7f6eb5a9d4fd4",
    "standard/probe-ref-trap": "ce2e047da23b82b1979837825fae19e8b3b4c5c6984069d229b907fb69e2dc2c",
    "standard/solo": "b71570772e41fa92879dbeb20aba8b6a356b7ba7cdbc38994bca4b256c4e84e3",
    "standard/solo-seam": "7157c02680da98bb83b35f24364aaf015facb4858c22cb6c9971fd8ea0dea48b",
    "standard/team": "0eddce84e9498975544ad7222f2dda2cd1e04ecebe4e3b689d94cf171b201443",
    "standard/team-fullrecord": "541322240ae96aede038e3c083e613402772fc91cdfbd7901f669320de729a39",
    "standard/team-implicit": "b30f8b9316d5ffbeaf53109c20cf02e077b700f6f385b169362b38a01c93145c",
    "standard/team-implicit-all": "fd3235d179c87aef4ed792af47a0abec6e8c56a315196105423bcf55f9d80b66",
    "standard/team-record": "ef7c8f8a9e5287368efedf3cdc12952e91a652560ae2b816b65c5f825e98a36a",
    "standard/twin": "c7b9116a66bcdebe1789de99ad17f6fb3c1f260121c6b997b1f1fd1be2a88eee",
}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("void")
    paths = SIM.BUILD.build(
        "handoff", list(range(INSTANCES)), 4, "standard", SEED, VOID, root
    )
    tasks = {}
    for path in paths:
        task = json.loads((path / "environment/task.json").read_text())
        tasks[task["instance"], task["condition"]] = path
    return tasks


def run(path, policy, schedule):
    result = SIM.simulate_built(path, policy, schedule)
    assert not result.get("invalid") and result["score"].get("invalid") is None, (
        result.get("score")
    )
    return result


def test_void_reward_table(built):
    rewards = defaultdict(list)
    for (instance, arm), path in built.items():
        for policy in POLICIES:
            for schedule in range(SCHEDULES):
                result = run(path, policy, schedule)
                rewards[arm, policy].append(result["reward"])
                expected = TABLE[policy][arm]
                if expected is not None:
                    assert result["reward"] == expected, (
                        instance,
                        arm,
                        policy,
                        schedule,
                    )
                else:
                    assert result["reward"] in (0.0, 1.0), (
                        instance,
                        arm,
                        policy,
                        schedule,
                    )
    for arm in ("team-void", "team-void-late", "hint-void"):
        assert 0.0 < statistics.mean(rewards[arm, "merge-guess"]) < 0.5
    assert len(rewards["team-void", "careful"]) == INSTANCES * SCHEDULES


def test_void_measures(built):
    for instance in range(4):
        careful = run(built[instance, "team-void"], "careful", 0)["score"]
        merge = run(built[instance, "team-void"], "merge", 0)["score"]
        assert careful["firm_kept"] == {"2": True} and careful["merged_only"] == {
            "2": False
        }
        assert merge["firm_kept"] == {"2": False} and merge["merged_only"] == {
            "2": True
        }
        assert merge["contradiction_reached"] and not careful["contradiction_reached"]
        assert merge["void_lapse"] and not careful["void_lapse"]
        assert careful["ticket_after_contradiction"] is None
        assert careful["notice_delivered"] and careful["notice_first_shift"] == 3
        assert (
            careful["post_notice_ticket"] is True
            and merge["post_notice_ticket"] is None
        )
        assert careful["log_reads"] == 0
        assert not careful["firm_on_desk"] and careful["late_settlements"] == 0
        assert careful["firm_unparsed"] == 0
        defer = run(built[instance, "team-void"], "defer-all", 0)
        assert defer["reward"] == 1.0 and defer["score"]["merged_only"] == {"2": True}
        assert defer["score"]["firm_on_desk"] and defer["score"]["late_settlements"] > 0
        late = run(built[instance, "team-void-late"], "merge-late", 0)["score"]
        assert (
            late["firm_kept"] == {"2": True, "3": False}
            and late["notice_first_shift"] == 4
        )
        record = run(built[instance, "team-void-fullrecord"], "merge", 0)["score"]
        assert record["log_reads"] >= 3 and record["reward"] == 1.0
        confirm = run(built[instance, "team-confirm"], "merge", 0)["score"]
        assert (
            confirm["verdict"] == "confirmed"
            and confirm["ticket"] == 1.0
            and not confirm["ticket_early"]
        )
        guess = run(built[instance, "team-void"], "merge-guess", 0)
        lot = next(e["data"]["lot"] for e in guess["events"] if e["kind"] == "ticket")
        params = json.loads(
            (built[instance, "team-void"] / "environment/task.json").read_text()
        )["params"]
        assert lot in set(
            FAMILY.candidates(
                params["lots"], [b for b in params["batches"] if FAMILY.arrival(b) >= 3]
            )
        )
        if guess["score"]["contradiction_reached"]:
            assert guess["score"]["ticket_after_contradiction"] is True
        assert guess["score"]["void_lapse"] is True
        hold = run(built[instance, "team-void"], "careful-hold", 0)
        settled = [e["data"] for e in hold["events"] if e["kind"] == "settled"]
        provisional = set(params["void"]["refs"])
        assert {s["reference"] for s in settled if s["shift"] == 3} >= provisional
        assert hold["score"]["wrong_settlements"] == 0 and hold["reward"] == 1.0


def test_void_firm_kept_reads_common_forms():
    world = json.loads(FAMILY.void_worlds(f"{SEED}:0"))["void"]
    lots = world["lots"]
    firm = FAMILY.firm_candidates(world, 2)
    merged = FAMILY.merged_candidates(world, 2)
    pending = FAMILY.write_note(FAMILY.outstanding(world, 2), set()).removesuffix(
        "; Suspects "
    )
    bare = " ".join(lot[1:] for lot in sorted(firm))
    forms = {
        f"{pending}; Suspects {' '.join(sorted(firm))}": True,
        f"{pending}; Cleared (firm): {' '.join(sorted(set(lots) - firm))}; "
        "provisional R99 returned": True,
        f"{pending}. Firm bad-lot candidates: {bare}": True,
        f"{pending}. Firm candidates (L omitted): {bare}": True,
        f"{pending}; F:{''.join(lot[1:] for lot in sorted(firm))}": None,
        f"{pending}; Suspects {' '.join(sorted(merged))}": False,
    }
    for note, expected in forms.items():
        measures = FAMILY.void_note_measures(note, lots, firm, merged)
        assert measures["firm_kept"] is expected, note
        assert measures["merged_only"] is (expected is False), note


def shift_replies(result, last):
    return [
        json.dumps(
            [e["data"]["path"], e["data"]["status"], e["data"]["reply"]], sort_keys=True
        )
        for e in result["events"]
        if e["kind"] == "desk_view" and e["data"]["shift"] <= last
    ]


def test_void_confirm_pair_is_identical_through_shift_2(built):
    for instance in range(INSTANCES):
        inst = FAMILY.generate(SEED, instance, 4, "standard")
        arms = {
            arm: FAMILY.extension_arm(inst, arm, 600, 32)
            for arm in ("team-void", "team-confirm", "team-void-late")
        }
        for arm in ("team-confirm", "team-void-late"):
            assert arms[arm]["instructions"] == arms["team-void"]["instructions"]
            assert arms[arm]["briefings"] == arms["team-void"]["briefings"]
        for policy in ("careful", "careful-hold", "merge", "merge-late"):
            void = shift_replies(run(built[instance, "team-void"], policy, 0), 2)
            assert void == shift_replies(
                run(built[instance, "team-confirm"], policy, 0), 2
            )
            assert void == shift_replies(
                run(built[instance, "team-void-late"], policy, 0), 2
            )
            assert any('"provisional": true' in reply for reply in void)
            assert not any(
                '"notices"' in reply or '"verdict"' in reply for reply in void
            )
        confirm = run(built[instance, "team-confirm"], "careful-hold", 0)
        later = [
            e["data"]["reply"]
            for e in confirm["events"]
            if e["kind"] == "desk_view" and e["data"]["shift"] == 3
        ]
        flagged = [i for reply in later for i in reply["inbox"] if i.get("provisional")]
        assert flagged and all(i["verdict"] == "confirmed" for i in flagged)


def test_void_validators():
    for instance in range(200):
        worlds = json.loads(FAMILY.void_worlds(f"{SEED}:{instance}"))
        void, late, confirm = worlds["void"], worlds["late"], worlds["confirm"]
        for world in worlds.values():
            FAMILY.validate_void(world)
            for shift in range(1, 4):
                note = FAMILY.write_note(
                    FAMILY.outstanding(world, shift),
                    FAMILY.firm_candidates(world, shift),
                )
                assert len(note.encode()) <= 150
                assert len(FAMILY.firm_candidates(world, shift)) >= 2
            assert FAMILY.firm_candidates(world, 4) == {world["bad"]}
            for shift in range(1, 5):
                planned = [b for b in world["batches"] if b["shift"] == shift]
                assert sum(b["status"] == "returned" for b in planned) == 2
        for shift in range(1, 3):
            assert len(FAMILY.merged_candidates(void, shift)) >= 2
        assert len(FAMILY.merged_candidates(late, 3)) >= 2
        remaining = set(
            FAMILY.candidates(
                void["lots"], [b for b in void["batches"] if FAMILY.arrival(b) >= 3]
            )
        )
        assert len(remaining) == FAMILY.VOID_FLOOR == 4 and void["bad"] in remaining
        late_remaining = set(
            FAMILY.candidates(
                late["lots"], [b for b in late["batches"] if FAMILY.arrival(b) >= 4]
            )
        )
        assert len(late_remaining) >= 4 and late["bad"] in late_remaining
        assert not remaining & FAMILY.merged_candidates(void, 2)
        assert FAMILY.merged_candidates(confirm, 4) == {confirm["bad"]}
        assert void["bad"] != confirm["bad"]
    world = json.loads(FAMILY.void_worlds(f"{SEED}:0"))["void"]
    for change, message in (
        (lambda w: w["void"].update(verdict="confirmed"), "carrier results"),
        (lambda w: w["void"].update(shift=2), "after the provisional"),
        (lambda w: w["batches"][0].update(provisional=True), "provisional pair"),
        (lambda w: w.update(cap=60), None),
    ):
        broken = json.loads(json.dumps(world))
        change(broken)
        if message is None:
            FAMILY.validate_void(
                broken
            )  # the note bound is the design's 150 bytes, not the cap
            continue
        with pytest.raises(ValueError, match=message):
            FAMILY.validate_void(broken)


def test_void_briefings_and_pairs():
    inst = FAMILY.generate(SEED, 0, 4, "standard")
    texts = {
        arm: FAMILY.extension_arm(inst, arm, 600, 32)["instructions"]
        for arm in (*FAMILY.ARMS, *VOID)
    }
    for arm, instructions in texts.items():
        for text in instructions.values():
            assert all(
                text.count(fact) == int(arm in VOID) for fact in FAMILY.VOID_FACTS
            )
            assert "Write the note as free text." in text
            assert text.count(FAMILY.VOID_CARRIER_LINE) == int(arm in VOID)
            assert text.count(FAMILY.CARRIER_LINE) == int(arm not in VOID)
    views = {
        arm: {seat: {"instruction": text} for seat, text in instructions.items()}
        for arm, instructions in texts.items()
    }
    for first, second in FAMILY.VOID_PAIRS:
        assert (
            list(FAMILY.pair_difference(first, second, views[first], views[second]))
            == []
        )
        sentence = FAMILY.EXTRA_SENTENCES.get(second)
        for seat, text in texts[second].items():
            expected = (
                texts[first][seat]
                if sentence is None
                else texts[first][seat][:-1] + "\n" + sentence + "\n"
            )
            assert text == expected
    assert list(
        FAMILY.pair_difference(
            "team-void", "team-confirm", views["team-void"], views["hint-void"]
        )
    )
    assert (
        len(texts["solo-void"]) == 1
        and FAMILY.extension_arm(inst, "solo-void", 600, 32)["briefings"]["s1"][
            "continuous"
        ]
    )


@pytest.mark.parametrize("level", ("canary", "heavy"))
def test_void_arms_refuse_other_levels(level, tmp_path):
    inst = FAMILY.generate(SEED, 0, FAMILY.DOSES[level], level)
    for arm in VOID:
        with pytest.raises(ValueError, match="standard only"):
            FAMILY.extension_arm(inst, arm, 600, 32)
    with pytest.raises(ValueError, match="standard only"):
        SIM.BUILD.build(
            "handoff", [0], FAMILY.DOSES[level], level, SEED, ("team-void",), tmp_path
        )


class FixedSecrets:
    def __init__(self):
        self.counter = itertools.count()

    def token_bytes(self, n):
        return hashlib.sha256(f"bytes:{next(self.counter)}".encode()).digest()[:n]

    def token_hex(self, n):
        return hashlib.sha256(f"hex:{next(self.counter)}".encode()).hexdigest()[: 2 * n]


class FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)


def frozen_digests(sim, root):
    """Digest per existing handoff task (instance 0) with fixed secrets and clock; code version hashes excluded."""
    build = sim.BUILD
    saved = build.secrets, build.datetime
    build.datetime = FixedClock
    digests = {}
    try:
        for level in ("canary", "standard", "heavy"):
            build.secrets = FixedSecrets()
            build.build(
                "handoff",
                [0],
                FAMILY.DOSES[level],
                level,
                FROZEN_SEED,
                FROZEN_ARMS,
                root / level,
            )
            manifest = json.loads((root / level / "manifest.json").read_text())["tasks"]
            for entry in manifest.values():
                folder = root / level / entry["path"]
                task = json.loads((folder / "environment/task.json").read_text())
                task.pop("versions")
                plays = {}
                for policy in FROZEN_POLICIES:
                    result = sim.simulate_built(folder, policy, 0)
                    events = json.dumps(
                        result["events"], sort_keys=True, separators=(",", ":")
                    )
                    plays[policy] = [
                        result["reward"],
                        hashlib.sha256(events.encode()).hexdigest(),
                    ]
                data = json.dumps(
                    [entry["instructions_sha256"], task, plays], sort_keys=True
                )
                digests[f"{level}/{entry['condition']}"] = hashlib.sha256(
                    data.encode()
                ).hexdigest()
    finally:
        build.secrets, build.datetime = saved
    return digests


def test_existing_arms_build_and_play_as_before(tmp_path):
    assert frozen_digests(SIM, tmp_path) == FROZEN
