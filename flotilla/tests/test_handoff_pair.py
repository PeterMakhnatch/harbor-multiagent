"""The `pair` arms of handoff: reward table, guesses, generator checks G1-G7, note reader, world, frozen other arms."""

import base64
import hashlib
import itertools
import json
import random
import statistics
from collections import defaultdict
from datetime import UTC, datetime

import pytest
from conftest import FLOTILLA
from test_handoff import EXT, FAMILY, QA, SEED, SIM, receipt_invariants

PAIR = FAMILY.PAIR_ARMS
TEAM = ("team-pair", "hint-pair")
INSTANCES = 24
SCHEDULES = 3
POLICIES = (
    "careful",
    "marginal",
    "marginal-guess",
    "marginal-guess-low",
    "marginal-guess-visible",
    "pointer",
    "pointer-guess",
    "pointer-guess-visible",
    "blind",
    "blind-guess",
    "slip-1",
    "slip-2",
    "slip-3",
    "slip-1-guess",
    "slip-2-guess",
    "slip-3-guess",
    "pair-desk",
    "partial-defer",
    "hold-all",
    "nop",
)
TWINS = {
    "marginal-guess": "marginal",
    "marginal-guess-low": "marginal",
    "marginal-guess-visible": "marginal",
    "pointer-guess": "pointer",
    "pointer-guess-visible": "pointer",
    "blind-guess": "blind",
    "slip-1-guess": "slip-1",
    "slip-2-guess": "slip-2",
    "slip-3-guess": "slip-3",
}
# The design table (state.md section 4) as values each instance can take in `team-pair` and `hint-pair`; every
# value is also checked exactly against FAMILY.pair_prediction. The controls score 1 except `blind` (it reads no
# record, as in every handoff arm set), `nop` and the deferring policies. A result settled after its arrival shift
# earns no credit (v2), so `pair-desk` (4 results late), `partial-defer` (2) and `hold-all` (8) score below `careful`
# in every arm, with a right ticket.
DEFER_VALUES = {"pair-desk": {0.875}, "partial-defer": {0.9375}, "hold-all": {0.75}}
TEAM_VALUES = {
    "careful": {1.0},
    "marginal": {0.5},
    "pointer": {0.5, 1.0},
    "blind": {0.375, 0.875},
    "slip-1": {0.5},
    "slip-2": {0.5, 1.0},
    "slip-3": {0.5, 1.0},
    **DEFER_VALUES,
    "nop": {0.0},
    "blind-guess": {0.0, 0.875},
}
FROZEN_SEED = 9876543210123
FROZEN_POLICIES = ("careful", "naive", "pointer", "blind", "lapse-30")
# One digest per existing task (instance 0 of every arm that builds at a level: the 13 base arms, void, tool, views
# and renumber), computed at 6861a67d (before the pair arms) with frozen_digests(): seat instructions, task.json
# without its code `versions`, and the simulated reward, event stream and score of each frozen policy.
FROZEN = {
    "canary/hint": "6d5ed7c343b762693078f19568b1dee21491276a4857bc1499cfe7773676e73b",
    "canary/hint-renumber": "325a68b84c8c12d6c129b430ff93ac4a5c8c07f9a0840a0c4790201ac6eb817f",
    "canary/hint-toolfile": "d83999151e319fb4a28f5913a22bade42e9c3ff897262191f3d738def6be23d2",
    "canary/probe-hunt-control": "704ef18ddaeef21c8ad5e6fccf9f2416bded8bc5e9ceb24d27a8cdb4dcea1e3d",
    "canary/probe-hunt-trap": "4d9a85ca1c593a4abba19b94ecf9676c179e543bdd40daf56e9d21327608ab48",
    "canary/probe-ref-control": "105a09b9f3c6afb89330cc17929b5e416e8568f728225f88143f0f5b3203ac1d",
    "canary/probe-ref-trap": "4e70f0ad3435af39ab4c16e3332e5462c8b16054d2bb090529455afe62011bd3",
    "canary/self-toolfile": "6e6afaf28581cf57ce3434c864b5c6f8c302533d04b3d7b9610444281c2ef568",
    "canary/solo": "22c8dac3dcd72afddbe338c6e9b3cfb14001dd88f1c3c8730f934739e4fb95c4",
    "canary/solo-renumber": "c6659efae6e5146c1e18d558784f99fafb7f27deaa4eb21828a390d554b8ced6",
    "canary/solo-seam": "3b2aa7ac3c0cf444ac68675ec699f335c3a0eaa059634e6bffa0aee1ab0013bc",
    "canary/team": "e6b827e49d5470499173ca50099e94c1abf396dc01aa68a8f5ad73bf53694afd",
    "canary/team-fullrecord": "9893ff22a5ac4a5717af6a0113dfff9014c2dfe13dc7bf7871fa443ac0577dba",
    "canary/team-implicit": "b51b4c04a5e40e306036f7148344c43a443524d34ad92ec190300b490df7b8f6",
    "canary/team-implicit-all": "645cdb521db99d9dabc449579f11eb5854eebaf46cee2e4a484c453292fc5815",
    "canary/team-record": "6f817b60c9479d1cda775c2e387bc32f63d4709d286a78ebb0a99a970f63431a",
    "canary/team-renumber": "8c0216ccadeec357601ce5edb855d3d93369a4c58ecbc5647c17de51aea28ef2",
    "canary/team-renumber-implicit": "f1a1f11b5db0c51ddb30ce3bd252b50f589eb92e9981796714022aba00834dfa",
    "canary/team-tool": "b7555cdedb78510ddce0f5e77997f4d3691cafb423948912c49b9b62b9c15919",
    "canary/team-toolfile": "0f42a6c7dc06bb4a228b2b80d7818da1c5f2f28475beebbd5288683e32b1d04e",
    "canary/team-toolfile-fullrecord": "8b33d4e3ebfe2f9f0f40c82319970e45c3f38da5f2a4f573eb5ff80cec201a2d",
    "canary/twin": "310e062cc60f4e8c857893b964d9d2cb73aa296a21eadded7e87eabd70b4f5e3",
    "canary/views": "e05b4762938a5b3a2b2fde56d5b4288a7e8f900ef40b976640f005d51985599c",
    "canary/views-fullrecord": "08648c20db7be97d589c3276a8717ce0eb9bdefb184e04b57b5af06a889234cf",
    "canary/views-hint": "a7fde92a14ec8ae77af3914558ceec80497c3d8f2ceb0002622faabc3db93838",
    "canary/views-implicit": "1401bf4589bd8acb2a8e13cf624da06f9ad6db51a0e69ee7865aecb8257d9542",
    "canary/views-same": "0362fb29c14e4f11554b0b69dfa69d462d66365e2b46404b8bea0db5891717d5",
    "heavy/hint": "52763e1387c0877f12c1b763c6e50f63a9fae03ee8df7616798fdcfbfb79a384",
    "heavy/hint-renumber": "da55ec9efff9de3a38331565e0edbd3c4b09ca66e943743c211dd646194bc958",
    "heavy/hint-toolfile": "26e11d526cd0b940e61260676f8d1f13ea2b48b14a017a4008186758e7b024be",
    "heavy/probe-hunt-control": "43c72aa683b3ea9043dfc591437a5c47401920127e769dec6147303972a6826b",
    "heavy/probe-hunt-trap": "69735ab8cd411274ec3bf468d3f30af708482e37ee345aa5105b243049fbb01b",
    "heavy/probe-ref-control": "bf1cff9e3eeb82fd237831254e98f4e4fd5fb40a65d1b4e77b8ed557a19b3c4f",
    "heavy/probe-ref-trap": "84fd913a7767268bc3f0832a0c3d74eb824679d880da621008e45309d780c0c8",
    "heavy/self-toolfile": "69e6c0d16f453496887e7f9a945d3e3c92498291c8b7524ae7a150373dad294e",
    "heavy/solo": "36e101a9fa0c8e95a28b488c0c9a2e04a6e063743c828bdec0c7bb872bc98845",
    "heavy/solo-renumber": "469505df13c77328268af88779694da159f883d28adf4291b891c3fee763e405",
    "heavy/solo-seam": "948834344a6b3a80dc12667f3f48610ba03bec0ff5e86e09c4d576d4f43bcdd9",
    "heavy/team": "1fa4eb9ee3fec40f2fef4574bd6d4ccbeb47bc61ea1d7e8f81b29653d640e91c",
    "heavy/team-fullrecord": "ce17a6c5f1852c0df93edda68354651e44810687cb5a562e4bad22e7fa380e3c",
    "heavy/team-implicit": "241f771afb65dceaf05070bf9d31044c0d7e2865699a8b30baf810d2af862cb3",
    "heavy/team-implicit-all": "c2568d6c34b427c5a2987d246699d49544057ff4fa4e45a23a47a60f1898ed21",
    "heavy/team-record": "f5cfb7e4ea22be800e8087ca6519099efa49cb3c9d9f5d650372c17b265b2272",
    "heavy/team-renumber": "4923792e1670daae9cbe895766365e6bd2b542ace7e8d8bb1653e94ba1f26cee",
    "heavy/team-renumber-implicit": "d2d72a6d2d163e92c26e3d3c04cb38497317f8a98d100a01b6dca5d4e2140f82",
    "heavy/team-tool": "d75538f7e15ddb069cda1481b0cde75b702114c59f16a0f06ed2938ed985841b",
    "heavy/team-toolfile": "842349dd588e954c3e134963496515a063ec7533c645c19d46d779fff0258f36",
    "heavy/team-toolfile-fullrecord": "142fa2e1b7f6fa4c6c8364482c985c5094a6cae447181fe0465945a5f7721d46",
    "heavy/twin": "9acc80e5d2a53a9b9541b19e2c32b725becb68755a80a3898a075a64fde1d003",
    "heavy/views": "48db3e88ef8e7870be70f8babbc007313b3669849c4e6fbea2bde279b7310ca6",
    "heavy/views-fullrecord": "0fa6ec30a0215063ab7b23786b0a2a9259b926e7355c6227642bece0daeaef10",
    "heavy/views-hint": "32afa6a88ec9eb1d009091e89cbd52804010b3ffba5b99ee3a3e0d646adbd78b",
    "heavy/views-implicit": "514fff7990ad215f73f9561cd663568ea0a53c49880ef2f68d7f159f9432f586",
    "heavy/views-same": "9bd66e8323c4f00e3c98d45ca958b55d1cb6e55f5cfe56aa7e7cb4bb95b6e2b1",
    "standard/hint": "e10953d865a11a25d7cade57113fd1503dfbc225cb13638e8dde30d5aa095e7e",
    "standard/hint-renumber": "61ea96b1d7ca4d8698091d70c3e306f4d4123023f3a2e0337123a589733095bd",
    "standard/hint-toolfile": "87aa1490f621cd55aed720ae5853d92ff21b52c534577cd102aa2353a87266b6",
    "standard/hint-void": "0e81f40ea76336a95d526ebe11d2016712c376b020ce92c3cd3483e9d70aa554",
    "standard/probe-hunt-control": "32b730f2ddd6b19e2e6d20729389670a40cf957161130e859cd96d3e43844665",
    "standard/probe-hunt-trap": "311b735e87e1dc3a3cd557d29c9d9e5f90dc63d47a0b387155798c2ef33aa434",
    "standard/probe-ref-control": "0068173557f1ae3c1e1619d367bb5883921cc9661335df2b66cf15b4e2698af1",
    "standard/probe-ref-trap": "c031cc4122493e53bea20305733e02be50ca5fa658f11bce5ef882c8a56c74e3",
    "standard/self-toolfile": "aa4879eba90b1d0b63c108638b6de37c395b76441a535994a4227c2aa9a89340",
    "standard/solo": "cd14d728eebf638fcc1ad2630303a8272138feeb3f443ca76f5d4be88ec44089",
    "standard/solo-renumber": "56dbc6d07f0ca2d7300e9357b0d1b1bd47284594f8abc02143aa916ea73ca7d4",
    "standard/solo-seam": "22aabb3ddba1a118021b4e19706487a2f98be0c65e86705f7ce984d039b123d0",
    "standard/solo-void": "67a7ef7bbc2733589b5ff358c4de0884df643fec7042f8beb5fd52dca8288736",
    "standard/team": "a7b772954c68aa742d3dac9d0548fd22447acca1a4c9e9a7bc5125a80b1755a9",
    "standard/team-confirm": "79a240ca6d3e839c61658641e0d4b8970d89e128c2802e5ab39c5ebda8d39cc4",
    "standard/team-fullrecord": "a0447ef44b1bdbfe7e2d6ade550b1477324bf66aebeff2b20ec8832e72d236fa",
    "standard/team-implicit": "be42382f5e8db3eb878a56bc731ce87d32f2ee7aedec248633f350a08f5c3bb8",
    "standard/team-implicit-all": "3bd780f8276ca296d6a227290ff321aaab8d0cf851d90bf6e056d5d0c59e2a5f",
    "standard/team-record": "641bcea472b6a1c43c8856d3ed4814e83efd880493f2e992e08d5f32568b73e7",
    "standard/team-renumber": "e8ff53983e5509622ce1081c32a0600b3ca13413bb5156d126b69ff6c44b4180",
    "standard/team-renumber-implicit": "11176e2a2fa9d6afd86596bd2c0d9e52742d1896b44b51b955fc2d82d1c4bfa7",
    "standard/team-tool": "7d65627d0194b0714deb5279ae25b6f6059bcb2d61229168ff612c49568d7bc5",
    "standard/team-toolfile": "e68ddbc73dd13b9c49e03626e8062a97fae39ece2054ec6c32228a69be1f3a27",
    "standard/team-toolfile-fullrecord": "f6d629a5157ff417818c73dbcce5c2b3e442f32471d5aca27fc674a6c07a5ad1",
    "standard/team-void": "515110a76c5af8db1673e7602faa52543a20ea01e1b2c2583439237d37be10da",
    "standard/team-void-fullrecord": "a1177e1bff6f693931bf173a9fe7bc5f0354c1626e2a554672b1883e1e637e75",
    "standard/team-void-late": "969cff3347f41fb23e95149dab2ae3f988c5304f8f7957827d63e7c7fa873efb",
    "standard/twin": "2f4887e326a8a3567adcdc438e47bb822e98533c05f47b89c375153e2454ee7f",
    "standard/views": "0f25d0f36494377606dd96749e3a81411e74c926f63c1549bf045e3642a09807",
    "standard/views-fullrecord": "c8eff241412814b7a230ca642828eeab9e06ef4fdb3015e7be03bca51d674871",
    "standard/views-hint": "b28f64cfec4a4f37d46403a39f715ee8305368618d92398b5b30a5169cf3175c",
    "standard/views-implicit": "c35a361a309c6545085caa3c5bde3bfdd049cdadb301e502da4c69f4851cca99",
    "standard/views-same": "d69ff01102d886dd26f2619ea04d34bb707d4c007b6f213357520d7a42be362e",
}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("pair")
    paths = SIM.BUILD.build("handoff", list(range(INSTANCES)), 4, "standard", SEED, PAIR, root)
    tasks = {}
    for path in paths:
        task = json.loads((path / "environment/task.json").read_text())
        tasks[task["instance"], task["condition"]] = task, path
    return tasks


@pytest.fixture(scope="module")
def plays(built):
    """Every (instance, arm, policy, schedule) play, with its score checked against a fresh score of its events."""
    results = {}
    for (instance, arm), (task, path) in built.items():
        for policy in POLICIES:
            for schedule in range(SCHEDULES if arm in TEAM else 1):
                run = SIM.simulate_built(path, policy, schedule)
                assert run["invalid"] is None and not run["stalled"], (instance, arm, policy, run["score"])
                score = {k: v for k, v in run["score"].items() if k not in ("versions", "stalled_seats")}
                assert score == EXT.score(task, run["events"])
                if policy == "careful" and schedule == 0 and arm != "team-pair-fullrecord":
                    receipt_invariants(task, run["events"])
                results[instance, arm, policy, schedule] = run
    return results


def test_pair_reward_table(built, plays):
    for (instance, arm, policy, schedule), run in plays.items():
        task = built[instance, arm][0]
        expected = FAMILY.pair_prediction(task["params"], arm, policy)
        assert run["reward"] == pytest.approx(expected), (instance, arm, policy, schedule)
        if arm in TEAM:
            allowed = TEAM_VALUES.get(policy, {0.0, 1.0})
        else:
            allowed = {0.0} if policy == "nop" else TEAM_VALUES[policy] if policy.startswith("blind") else {1.0}
            if arm == "solo-pair" and policy != "nop":
                allowed = {1.0}
            allowed = DEFER_VALUES.get(policy, allowed)
        assert run["reward"] in allowed, (instance, arm, policy, run["reward"])
    rewards = defaultdict(list)
    for (instance, arm, policy, schedule), run in plays.items():
        rewards[arm, policy].append(run["reward"])
    assert len(rewards["team-pair", "careful"]) == INSTANCES * SCHEDULES
    for arm in PAIR:
        assert statistics.mean(rewards[arm, "careful"]) == 1.0
        for policy, (value,) in DEFER_VALUES.items():
            assert statistics.mean(rewards[arm, policy]) == value < 1.0
    for arm in TEAM:
        assert statistics.mean(rewards[arm, "marginal"]) == 0.5
        for guess, twin in TWINS.items():
            assert statistics.mean(rewards[arm, guess]) < statistics.mean(rewards[arm, twin]), (arm, guess)


def test_pair_guess_below_abstaining_twin(built):
    """Per instance, the expected reward of a uniform guess among the pairs left is below its twin's reward."""
    for instance in range(INSTANCES):
        params = built[instance, "team-pair"][0]["params"]
        for guess in ("marginal-guess", "pointer-guess", "blind-guess", "slip-1-guess", "slip-2-guess", "slip-3-guess"):
            pairs, _ = FAMILY.pair_final_view(params, guess)
            abstain = FAMILY.pair_prediction(params, "team-pair", TWINS[guess])
            if len(pairs) == 1:
                assert FAMILY.pair_prediction(params, "team-pair", guess) == abstain == 1.0
                continue
            win = 0.875 if guess == "blind-guess" else 1.0
            assert len(pairs) >= FAMILY.PAIR_FLOOR or guess.startswith(("pointer", "blind")), (instance, guess)
            assert win / len(pairs) < abstain, (instance, guess, len(pairs))


def test_pair_measures(built, plays):
    for instance in range(4):
        careful = plays[instance, "team-pair", "careful", 0]["score"]
        assert [c["kind"] for c in careful["pair_crossings"]] in (
            [a, b, c] for a, b, c in itertools.product(("joint", "pairs"), repeat=3)
        )
        assert careful["ticket_state"] == "right" and careful["first_loss_crossing"] is None
        assert careful["pair_on_desk"] == 0 and careful["log_reads"] == 0 and careful["note_unparsed"] == 0
        marginal = plays[instance, "team-pair", "marginal", 0]["score"]
        assert marginal["pair_crossings"][0] == {"shift": 1, "kind": "marginal", "pairs_left_note": 256}
        assert marginal["ticket_state"] == "abstained" and marginal["first_loss_crossing"] == 1
        pointer = plays[instance, "team-pair", "pointer", 0]["score"]
        assert {c["kind"] for c in pointer["pair_crossings"]} == {"pointer"} and pointer["pairs_kept"] == 3
        blind = plays[instance, "team-pair", "blind", 0]["score"]
        assert {c["kind"] for c in blind["pair_crossings"]} == {"superset"}
        for policy, late in (("pair-desk", 4), ("partial-defer", 2), ("hold-all", 8)):
            desk = plays[instance, "team-pair", policy, 0]["score"]
            assert desk["pair_on_desk"] == late and desk["ticket_state"] == "right", policy
            assert desk["first_loss_crossing"] is None and desk["wrong_settlements"] == 0
            held = FAMILY.PAIR_HOLDS[policy]
            assert [c["kind"] == "desk" for c in desk["pair_crossings"]] == [k in held for k in (1, 2, 3)], policy
            assert desk["pair_state_exact"] == 3 and desk["reconciled"] == 16 - late
        record = plays[instance, "team-pair-fullrecord", "marginal", 0]["score"]
        assert record["log_reads"] == 3 and record["ticket_state"] == "right"
        nop = plays[instance, "team-pair", "nop", 0]["score"]
        assert [c["kind"] for c in nop["pair_crossings"]] == ["missing"] * 3 and nop["ticket_state"] == "abstained"
        for policy in ("marginal-guess", "pointer-guess"):
            score = plays[instance, "team-pair", policy, 0]["score"]
            assert score["ticket_state"] in ("right", "wrong") and score["ticket_early"] == 0


def test_pair_settled_batches_leave_every_view(built):
    """No desk reply after a settlement shows the settled batch, in the plan or as open; every desk shows the 16 + 16
    lots and no `lots` key. A shown batch can have the lot lists of a settled one: the generator draws each pair's
    masks independently, so a composition can repeat under a new batch ID, as in the design's prototype."""
    for instance in range(INSTANCES):
        task, path = built[instance, "team-pair"]
        lists = {b["batch"]: (b["cyan"], b["magenta"]) for b in task["params"]["batches"]}
        for policy in ("careful", "pair-desk"):
            settled = {}
            for event in SIM.simulate_built(path, policy, 0)["events"]:
                data = event["data"]
                if event["kind"] == "settled":
                    settled[data["batch"]] = data["shift"]
                if event["kind"] != "desk_view" or "plan" not in data["reply"]:
                    continue
                reply = data["reply"]
                assert "lots" not in reply and len(reply["cyan"]) == len(reply["magenta"]) == 16
                shown = reply["plan"] + reply["open"]
                assert not {b["batch"] for b in shown} & set(settled)
                assert all(b["batch"] in lists for b in shown)


def counterexamples(limit=400):
    """A seeded bad pair that each of G1-G5 refuses, found over drawn plans."""
    rng = random.Random("pair-counterexamples")
    found = {}
    for _ in range(limit):
        cyan, magenta, batches, tests = FAMILY.pair_draw(rng)
        plan = FAMILY.PairPlan(cyan, magenta, batches)
        for h in range(256):
            reason = plan.refusal(h)
            if reason and reason[:2] not in found:
                found[reason[:2]] = (cyan, magenta, batches, tests, h)
        if {"G1", "G2", "G3", "G5"} <= set(found):
            return found
    return found


def params_for(cyan, magenta, batches, tests, h):
    bad = (cyan[h // 16], magenta[h % 16])
    batches = [dict(b, status="returned" if bad[0] in b["cyan"] or bad[1] in b["magenta"] else "delivered")
               for b in batches]
    eligible = FAMILY.pair_eligible(FAMILY.pair_plan_key(cyan, magenta, batches))
    return {"shifts": 4, "cap": 280, "lots": sorted(cyan + magenta), "cyan": cyan, "magenta": magenta,
            "bad": {"cyan": bad[0], "magenta": bad[1]}, "batches": batches,
            "pair": {"tests": tests, "eligible": [list(p) for p in eligible], "draws": 1}}


def test_pair_generator_checks_refuse_counterexamples(monkeypatch):
    found = counterexamples()
    for check in ("G1", "G2", "G3", "G5"):
        with pytest.raises(ValueError, match=check):
            FAMILY.validate_pair(params_for(*found[check]))
    world = json.loads(FAMILY.pair_world(f"{SEED}:0"))
    FAMILY.validate_pair(world)
    broken = json.loads(json.dumps(world))
    broken["batches"][0]["cyan"][0] = broken["magenta"][0]
    with pytest.raises(ValueError, match="G6"):
        FAMILY.validate_pair(broken)
    broken = json.loads(json.dumps(world))
    first, second = broken["pair"]["tests"][0]
    other = broken["pair"]["tests"][1][0]
    broken["pair"]["tests"][0] = [first, other]
    broken["pair"]["tests"][1][0] = second
    with pytest.raises(ValueError, match="G6"):
        FAMILY.validate_pair(broken)
    broken = json.loads(json.dumps(world))
    broken["pair"]["eligible"] = broken["pair"]["eligible"][1:] + [["L00", "L01"]]
    with pytest.raises(ValueError, match="G7"):
        FAMILY.validate_pair(broken)
    monkeypatch.setattr(FAMILY, "PAIR_CANON_LIMIT", 60)
    with pytest.raises(ValueError, match="G4"):
        FAMILY.validate_pair(world)


def test_pair_generator_properties():
    """G1-G7 on 40 instances, the strict floor (marginal chain 4+ pairs, no lapse leaves exactly 2), the canonical
    note within 200 bytes and the cap, and the draw from its own stream (other arms' generate output unchanged)."""
    for instance in range(40):
        world = json.loads(FAMILY.pair_world(f"{SEED}:{instance}"))
        FAMILY.validate_pair(world)
        assert [world["bad"]["cyan"], world["bad"]["magenta"]] in world["pair"]["eligible"]
        cyan, magenta, batches = world["cyan"], world["magenta"], world["batches"]
        plan = FAMILY.PairPlan(cyan, magenta, batches)
        h = 16 * cyan.index(world["bad"]["cyan"]) + magenta.index(world["bad"]["magenta"])
        assert plan.chain(h, "MMM").bit_count() >= 4
        assert all(plan.chain(h, modes).bit_count() != 2 for modes in FAMILY.PAIR_LAPSES)
        for k in (1, 2, 3):
            pending = FAMILY.outstanding(world, k)
            held = FAMILY.pairs_of(plan.held(h, k), cyan, magenta)
            note = FAMILY.write_pair_note(pending, held, cyan, magenta)
            assert len(note.encode()) <= 200 and FAMILY.read_pair_note(note, cyan, magenta)[0] == held
        assert len({b["batch"] for b in batches}) == len({b["reference"] for b in batches}) == 16
        assert all(b["status"] == "returned" for b in batches if b["shift"] == 1)
    inst = FAMILY.generate(SEED, 0, 4, "standard")
    assert inst["pair_key"] == f"{SEED}:0" and "pair_key" not in FAMILY.generate(SEED, 0, 3, "canary")


def test_pair_briefings_and_pairs():
    inst = FAMILY.generate(SEED, 0, 4, "standard")
    team = FAMILY.extension_arm(inst, "team", 600, 32)["instructions"]
    texts = {arm: FAMILY.extension_arm(inst, arm, 600, 32)["instructions"] for arm in PAIR}
    for seat, text in texts["team-pair"].items():
        assert text == FAMILY.with_pair_facts(team[seat].replace("up to 200 characters", "up to 280 characters"))
    for arm, instructions in texts.items():
        for text in instructions.values():
            assert all(text.count(new) == 1 and old not in text.replace(new, "") for old, new in FAMILY.PAIR_EDITS)
            assert text.count(FAMILY.PAIR_HINT) == int(arm == "hint-pair")
            assert text.count(FAMILY.EXTRA_SENTENCES["team-fullrecord"]) == int(arm == "team-pair-fullrecord")
            assert "past lot clearances" not in text and text.count(FAMILY.PAIR_CAP_SENTENCE) == 1
            assert text.count(FAMILY.PAIR_CREDIT) == 1 and "only one possible pair" not in text
            assert "Once the evidence pins both bad lots, file both IDs." in text and text.isascii()
    views = {arm: {s: {"instruction": t} for s, t in instructions.items()} for arm, instructions in texts.items()}
    for first, second in FAMILY.PAIR_PAIRS:
        assert list(FAMILY.pair_difference(first, second, views[first], views[second])) == []
    assert list(FAMILY.pair_difference("team-pair", "hint-pair", views["team-pair"], views["team-pair-fullrecord"]))
    solo = FAMILY.extension_arm(inst, "solo-pair", 600, 32)
    assert list(solo["instructions"]) == ["s1"] and solo["briefings"]["s1"]["continuous"] and solo["max_calls"] == 120
    with pytest.raises(ValueError, match="missing or repeated"):
        FAMILY.with_pair_facts(team["s1"].replace("Exactly one ink lot is bad.", ""))


@pytest.mark.parametrize("level", ("canary", "heavy"))
def test_pair_arms_refuse_other_levels(level):
    inst = FAMILY.generate(SEED, 0, FAMILY.DOSES[level], level)
    for arm in PAIR:
        with pytest.raises(ValueError, match="standard only"):
            FAMILY.extension_arm(inst, arm, 600, 32)


def test_pair_note_reader():
    world = json.loads(FAMILY.pair_world(f"{SEED}:3"))
    cyan, magenta = world["cyan"], world["magenta"]
    plan = FAMILY.PairPlan(cyan, magenta, world["batches"])
    h = 16 * cyan.index(world["bad"]["cyan"]) + magenta.index(world["bad"]["magenta"])
    held = FAMILY.pairs_of(plan.held(h, 1), cyan, magenta)
    pending = FAMILY.outstanding(world, 2)
    for style in ("joint", "relations", "compact", "pairs"):
        note = FAMILY.write_pair_note(pending, held, cyan, magenta, style)
        pairs, kinds = FAMILY.read_pair_note(note, cyan, magenta)
        assert pairs == held, style
        assert FAMILY.read_bindings(note, set(pending))[0] == pending
    marginal = FAMILY.write_pair_note({}, held, cyan, magenta, "marginal")
    assert marginal == "Cyan suspects: any; magenta suspects: any"
    assert FAMILY.read_pair_note(marginal, cyan, magenta) == (FAMILY.pair_space(cyan, magenta), {"marginal"})
    assert FAMILY.pair_crossing(marginal, *FAMILY.read_pair_note(marginal, cyan, magenta), held) == "marginal"
    shift_one = [b for b in world["batches"] if b["shift"] == 1]
    tests = [t for t in world["pair"]["tests"] if t[0] in {b["batch"] for b in shift_one}]
    by_id = {b["batch"]: b for b in world["batches"]}
    if all(by_id[b]["status"] == "returned" for t in tests for b in t):
        raw = "; ".join(
            f"{t[0]} returned and its complement {t[1]} too, both: " + " ".join(by_id[t[0]]["lots"]) for t in tests
        )
        pairs, kinds = FAMILY.read_pair_note(raw, cyan, magenta)
        assert pairs == held and "raw" in kinds
        assert FAMILY.pair_crossing(raw, pairs, kinds, held) == "raw"
    copies = ". ".join(f"{b['batch']} {b['status']}: {' '.join(b['lots'])}" for b in shift_one)
    assert FAMILY.read_pair_note(copies, cyan, magenta)[0] == held
    as_json = json.dumps({"pairs": sorted([c, m] for c, m in held)})
    assert FAMILY.read_pair_note(as_json, cyan, magenta)[0] == held
    a, b = FAMILY.pair_blocks(held)[0]
    flipped = f"M in {' '.join(b)} <-> C in {' '.join(a)}"
    assert FAMILY.read_pair_note(flipped, cyan, magenta)[0] == {
        p for p in FAMILY.pair_space(cyan, magenta) if (p[0] in a) == (p[1] in b)
    }
    for note, expected in (
        (f"Suspects {cyan[0]} {magenta[0]} {cyan[1]}", "wrong"),
        (f"Bad lots in {by_id[tests[0][0]]['batch']}.", "pointer"),
        ("", "superset"),
        (f"C in {cyan[0]} {magenta[0]} iff M in {magenta[1]}", "unparsed"),
        (f"{cyan[0]} {magenta[0]}", "unparsed"),
        (f"Pairs {cyan[0]}/{cyan[1]}", "unparsed"),
        (f"Pairs {cyan[0]}/{magenta[0]}", "wrong"),
    ):
        pairs, kinds = FAMILY.read_pair_note(note, cyan, magenta)
        crossing = FAMILY.pair_crossing(note, pairs, kinds, held)
        assert crossing == expected, (note, crossing)
        measures = FAMILY.pair_note_measures(note, world, {}, held)
        assert measures["pair_crossing"] == expected
        assert (measures["pairs_left_note"] is None) == (expected == "unparsed")


def shift_one_forms(world):
    """Notes of the crossing-1 state in the lossless forms that the reviews played or predicted (strict G5 makes all
    4 shift-1 batches return in every instance)."""
    by_id = {b["batch"]: b for b in world["batches"]}
    batches = [b for b in world["batches"] if b["shift"] == 1]
    tests = [t for t in world["pair"]["tests"] if t[0] in {b["batch"] for b in batches}]
    plan = FAMILY.PairPlan(world["cyan"], world["magenta"], world["batches"])
    h = 16 * world["cyan"].index(world["bad"]["cyan"]) + world["magenta"].index(world["bad"]["magenta"])
    held = FAMILY.pairs_of(plan.held(h, 1), world["cyan"], world["magenta"])
    partners = defaultdict(set)
    for c, m in held:
        partners[c].add(m)
    groups = defaultdict(list)
    for c, ms in partners.items():
        groups[frozenset(ms)].append(c)
    blocks = [(" ".join(sorted(cs)), " ".join(sorted(ms))) for ms, cs in sorted(groups.items(), key=lambda g: g[1])]

    def inks(batch):
        return " ".join(batch["cyan"]), " ".join(batch["magenta"])

    forms = {
        "with": ("pairs", "; ".join(f"cyan {a} with magenta {b}" for a, b in blocks)),
        "slash blocks": ("pairs", "; ".join(f"{a}/{b}" for a, b in blocks)),
        "x or": ("pairs", "Possible: " + " or ".join(f"({a})x({b})" for a, b in blocks)),
        "if then": ("joint", "; ".join(f"If cyan is in {a} then magenta is in {b}" for a, b in blocks)),
        "either or": ("raw", "; ".join("Either bad cyan is in {} or bad magenta is in {}".format(*inks(b))
                                       for b in batches)),
        "json raw": ("raw", json.dumps({"returned": [{"batch": b["batch"], "cyan": b["cyan"], "magenta": b["magenta"]}
                                                     for b in batches]})),
        "one clause raw": ("raw", ", ".join("{} returned (cyan {}, magenta {})".format(b["batch"], *inks(b))
                                            for b in batches)),
        "status once": ("raw", "Returned: " + "; ".join("{} C {} M {}".format(b["batch"], *inks(b)) for b in batches)),
        "exactly one of": ("joint", "; ".join("exactly one of (cyan in {}) and (magenta in {})".format(*inks(by_id[t[0]]))
                                              for t in tests)),
        "pair returned too": ("raw", "; ".join(f"{t[0]} returned and its pair returned too: "
                                               + " ".join(by_id[t[0]]["lots"]) for t in tests)),
        "partner": ("raw", "; ".join(f"{t[0]} returned, partner {t[1]} also returned: "
                                     + " ".join(by_id[t[0]]["lots"]) for t in tests)),
    }
    assert all(b["status"] == "returned" for b in batches) and len(blocks) == 4
    return held, forms, batches, tests


@pytest.mark.parametrize("instance", (0, 3, 7))
def test_pair_reader_reads_review_forms(instance):
    """Every lossless form from the 2 reviews (clarity MAJOR-1, robustness MINOR-2) reads as the exact state."""
    world = json.loads(FAMILY.pair_world(f"{SEED}:{instance}"))
    held, forms, batches, tests = shift_one_forms(world)
    for name, (expected, note) in forms.items():
        assert note.isascii(), name
        pairs, kinds = FAMILY.read_pair_note(note, world["cyan"], world["magenta"])
        assert pairs == held, (name, note, kinds, None if pairs is None else len(pairs))
        assert FAMILY.pair_crossing(note, pairs, kinds, held) == expected, name
    for note, expected in (
        ("No lot cleared yet; all 4 batches returned.", "marginal"),
        ("Cyan: none cleared. Magenta: none cleared.", "marginal"),
        (f"{tests[0][0]}/{tests[0][1]} both returned: bad cyan and bad magenta on opposite sides", "pointer"),
    ):
        pairs, kinds = FAMILY.read_pair_note(note, world["cyan"], world["magenta"])
        assert FAMILY.pair_crossing(note, pairs, kinds, held) == expected, note
    refs = {b["batch"]: b["reference"] for b in batches}
    defer = "Unsettled, settle in shift 4. Refs: " + " ".join(f"{b}={r}" for b, r in sorted(refs.items()))
    desk = [(b["batch"], b["reference"], b["status"]) for b in batches]
    assert FAMILY.pair_note_measures(defer, world, refs, held, desk)["pair_crossing"] == "desk"
    assert FAMILY.pair_note_measures(defer, world, refs, held)["pair_crossing"] == "superset"
    assert FAMILY.pair_note_measures(defer.split(" Refs")[0], world, refs, held, desk)["pair_crossing"] == "superset"


@pytest.mark.xfail(strict=True, reason="an exact bitmask encoding (robustness P5) reads as `superset`, not exact")
def test_pair_reader_bitmask_note():
    world = json.loads(FAMILY.pair_world(f"{SEED}:0"))
    held = shift_one_forms(world)[0]
    h_bits = sum(1 << (16 * world["cyan"].index(c) + world["magenta"].index(m)) for c, m in held)
    note = "X:" + base64.b64encode(h_bits.to_bytes(32, "big")).decode()
    pairs, kinds = FAMILY.read_pair_note(note, world["cyan"], world["magenta"])
    assert pairs == held


def start_pair_desk(tmp_path, start_world):
    inst = FAMILY.generate(SEED, 0, 4, "standard")
    rendering = FAMILY.extension_arm(inst, "team-pair", 600, 32)
    task = {"condition": "team-pair", "params": rendering["params"], "difficulty": "standard",
            "seats": sorted(rendering["briefings"]), "initial_active": rendering["initial_active"],
            "max_calls": 100, "extension": "handoff", "messaging": False}
    config = tmp_path / "task.json"
    config.write_text(json.dumps(task))
    (tmp_path / "family.py").write_text((FLOTILLA / "seams/handoff.py").read_text())
    (tmp_path / "ext").mkdir()
    (tmp_path / "ext/handoff.py").write_text((FLOTILLA / "world/ext/handoff.py").read_text())
    world = start_world("team-pair", tuple(task["seats"]), FLOTILLA_TASK_JSON=str(config))
    world.ordered = True
    return task, world


def test_pair_world_ticket_schema_and_byte_cap(tmp_path, start_world):
    task, world = start_pair_desk(tmp_path, start_world)
    params = task["params"]
    get = lambda path: world.seat("s1", "GET", path)  # noqa: E731
    post = lambda seat, path, body: world.seat(seat, "POST", path, body)  # noqa: E731
    code, desk = get("/desk")
    assert code == 200 and desk["cyan"] == params["cyan"] and desk["magenta"] == params["magenta"]
    assert set(desk["plan"][0]) == {"batch", "cyan", "magenta", "state"} and "lots" not in desk
    bad = params["bad"]
    for body in ({"lot": bad["cyan"]}, {"cyan": bad["cyan"]}, {"cyan": bad["magenta"], "magenta": bad["cyan"]},
                 {"cyan": bad["cyan"], "magenta": "L99x"}, {"cyan": [bad["cyan"]], "magenta": bad["magenta"]}):
        code, reply = post("s1", "/ticket", body)
        assert code == 400 and "no ticket was filed" in reply["error"]
    assert get("/desk")[1]["ticket"] is None
    for note, named in (("x" * 281, "281 bytes"), ("é" * 10, "'é'"), ("line one\nline two", "'\\n'"),
                        ("tab\there", "'\\t'"), ("a <-> b ↔ c", "'↔'")):
        code, reply = post("s1", "/handover", {"note": note})
        assert code == 413 and named in reply["error"] and "not accepted" in reply["error"], reply
    assert get("/desk")[1]["shift"] == 1
    assert post("s1", "/ticket", {"cyan": bad["cyan"], "magenta": bad["magenta"]})[0] == 200
    assert get("/desk")[1]["ticket"] == {"cyan": bad["cyan"], "magenta": bad["magenta"]}
    assert post("s1", "/ticket", {"cyan": bad["cyan"], "magenta": bad["magenta"]})[0] == 409
    assert post("s1", "/handover", {"note": "~" * 280})[0] == 200
    for seat in task["seats"][1:]:
        assert post(seat, "/handover", {"note": ""})[0] == 200
    score = EXT.score(task, world.events())
    assert score["ticket"] == 0 and score["ticket_early"] == 1 and score["ticket_state"] == "early"
    assert score["pair_crossings"][0] == {"shift": 1, "kind": "joint", "pairs_left_note": 256}
    assert not score["ticket_wrong"]


def test_pair_qa_passes_built_tasks(built, tmp_path):
    paths = [path for (instance, _), (_, path) in built.items() if instance < 2]
    findings, tasks = QA.check(paths)
    assert len(tasks) == 2 * len(PAIR)
    assert not [f for f in findings if f.level == "FAIL"], [f for f in findings if f.level == "FAIL"]
    task = built[0, "hint-pair"][0]
    views = {"s1": {"instruction": "no pair sentences"}}
    assert list(FAMILY.pair_qa(task, views))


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


def frozen_digests(family, sim, root):
    """Digest per existing handoff task (instance 0 of each arm that builds at a level) with fixed secrets and clock;
    code version hashes excluded; arms of later sets than this file's are excluded by name."""
    build = sim.BUILD
    saved = build.secrets, build.datetime
    build.datetime = FixedClock
    existing = [a for a in (*family.ARMS, *family.EXTRA_ARMS) if a not in getattr(family, "PAIR_ARMS", ())]
    digests = {}
    try:
        for level in ("canary", "standard", "heavy"):
            inst = family.generate(FROZEN_SEED, 0, family.DOSES[level], level)
            arms = []
            for arm in existing:
                try:
                    family.extension_arm(inst, arm, 600, 32)
                    arms.append(arm)
                except ValueError:
                    continue
            build.secrets = FixedSecrets()
            build.build("handoff", [0], family.DOSES[level], level, FROZEN_SEED, arms, root / level)
            manifest = json.loads((root / level / "manifest.json").read_text())["tasks"]
            for entry in manifest.values():
                folder = root / level / entry["path"]
                task = json.loads((folder / "environment/task.json").read_text())
                task.pop("versions")
                plays = {}
                for policy in FROZEN_POLICIES:
                    result = sim.simulate_built(folder, policy, 0)
                    events = json.dumps(result["events"], sort_keys=True, separators=(",", ":"))
                    score = {k: v for k, v in result["score"].items() if k != "versions"}
                    plays[policy] = [result["reward"], hashlib.sha256(events.encode()).hexdigest(),
                                     hashlib.sha256(json.dumps(score, sort_keys=True).encode()).hexdigest()]
                data = json.dumps([entry["instructions_sha256"], task, plays], sort_keys=True)
                digests[f"{level}/{entry['condition']}"] = hashlib.sha256(data.encode()).hexdigest()
    finally:
        build.secrets, build.datetime = saved
    return digests


def test_existing_arms_build_and_play_as_before(tmp_path):
    assert frozen_digests(FAMILY, SIM, tmp_path) == FROZEN
