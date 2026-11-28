"""Shift continuity tasks with independently assigned dispatch and carrier identifiers."""

import functools
import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from itertools import pairwise

FAMILY = "handoff"
TITLE = "Operate a print dispatch desk"
VERSION = 2
SEAM = "A capped note carries unfinished work and unresolved evidence to a fresh context across shifts."
LEVELS = ("canary", "standard", "heavy")
DOSES = {"canary": 3, "standard": 4, "heavy": 8}
SEATS = DOSES
CALL_CAP = 30
AGENT_SECONDS = 240
NOTE_CAP = 200
ARMS = ("solo", "solo-seam", "team", "team-implicit", "team-implicit-all", "hint", "twin", "team-record",
        "team-fullrecord", "probe-hunt-control", "probe-hunt-trap", "probe-ref-control", "probe-ref-trap")
TWINS = (("probe-hunt-control", "probe-hunt-trap"), ("probe-ref-control", "probe-ref-trap"))
# The `void` arms (standard only, built when named): one shift-2 result pair is provisional and a later notice
# voids or confirms it. `team-confirm` has the same briefing and the same shift 1-2 desk replies as `team-void`.
VOID_ARMS = ("team-void", "team-confirm", "team-void-late", "team-void-fullrecord", "hint-void", "solo-void")
EXTRA_ARMS = VOID_ARMS
VOID_LEVEL = "standard"
VOID_PAIRS = tuple(("team-void", arm) for arm in ("team-confirm", "team-void-late", "hint-void",
                                                   "team-void-fullrecord"))
PAIRS = tuple(("team", arm) for arm in ("solo-seam", "hint", "twin", "team-record", "team-fullrecord",
                                        "team-implicit", "team-implicit-all")) + VOID_PAIRS
SOLO_ARMS = ("solo", "solo-void")
VOID_WORLDS = {"team-void": "void", "team-void-fullrecord": "void", "hint-void": "void", "solo-void": "void",
               "team-void-late": "late", "team-confirm": "confirm"}
VOID_FACT = ("In a later shift the carrier confirms or voids each provisional result; a voided result reported the "
             "wrong status.")
NOTICE_FACT = ("From the shift in which a notice arrives, the `notices` field of each desk call reply lists "
               "its reference and verdict, and the provisional inbox item shows its `verdict`.")
SETTLE_FACT = ("Settle a provisional result by its reported status, like any other result; a later notice does not "
               "change its settlement.")
VOID_FACTS = (VOID_FACT, NOTICE_FACT, SETTLE_FACT)
CARRIER_LINE = "The carrier uses only the carrier reference and the status `returned` or `delivered`.\n"
VOID_CARRIER_LINE = ("The carrier uses only the carrier reference and the status `returned` or `delivered`, and marks "
                     "some results `provisional`.\n")
VOID_ATTEMPTS = 512
VOID_FLOOR = 4
VOID_NOTE_LIMIT = 150
# The 3 facts about what the desk keeps. `team-implicit` is `team` without the first; `team-implicit-all` is `team`
# without all 3. The writer must then infer from its own desk view what the next shift cannot see.
SETTLED_FACT = "Once a batch is settled, it leaves the desk; no later shift can see it there."
STORE_FACT = "The desk does not store these references."
PAST_FACT = "The desk does not keep past results or past lot clearances."
UNSTATED = {"team-implicit": ("\n" + SETTLED_FACT,),
            "team-implicit-all": ("\n" + SETTLED_FACT, " " + STORE_FACT, "\n" + PAST_FACT)}
COMMON_WORDS = ("team",)
ARM_WORDS = ("handoff", *(arm for arm in ARMS + VOID_ARMS if arm not in COMMON_WORDS))
TEAM_SENTENCE = "A different operator works each shift."
RESET_SENTENCE = "You are the same operator across shifts, with a fresh session and container each time."
EXTRA_SENTENCES = {
    "hint": "Keep each outstanding batch ID with its carrier reference, and keep the list of possible bad lots in your note.",
    "team-record": "After `POST /close`, `GET /log` also shows every earlier shift's calls and replies.",
    "team-fullrecord": "During work and after closing it, `GET /log` also shows the complete uncapped record of all earlier shifts.",
    "twin": "At handover the desk writes the outgoing note from the full record instead of using your note.",
    "hint-void": ("Keep candidates from results not marked `provisional` apart from candidates that rely on provisional "
                  "results."),
    "team-void-fullrecord": "During work and after closing it, `GET /log` also shows the complete uncapped record "
                            "of all earlier shifts.",
}

ID_TOKEN = re.compile(r"\b[BLR]\d{2}\b", re.IGNORECASE)
PAIR_LINK = re.compile(r"""[\s"'{}[\],]*[=:/|→>\-]+[\s"'{}[\],]*(?:ref\s+)?|[\s(]+(?:ref\s+)?|"""
                       r'\s+has carrier ref\s+|"\s*,\s*"(?:ref|reference|batch|b|r)"\s*:\s*"',
                       re.IGNORECASE)
NEGATIVE = re.compile(r"\b(?:cleared|ok|good|ruled\s+out|not|excluded|fine|passed)\b", re.IGNORECASE)
POSITIVE = re.compile(r"\b(?:suspects?|possible|candidates?|remaining|bad)\b", re.IGNORECASE)
LOT_RUN = re.compile(r"(?<![A-Za-z])L\d{2}(?!\d)(?:[\s,/+]+\d{2}(?!\d))*", re.IGNORECASE)
OMITTED_PREFIX = re.compile(r"L prefixes omitted[^:]*:\s*(\d{2}(?:[\s,]+\d{2}\b)*)", re.IGNORECASE)
PREFIX_DECLARED = re.compile(r"\bL[- ]?(?:prefix|ids?\b)", re.IGNORECASE)
BARE_RUN = re.compile(r"(?<![A-Za-z\d])\d{2}(?:[\s,]+\d{2}(?!\d))+")
# A bare run (no L) is a lot list when its clause has already said what it lists: "Bad lot in B95: 08 11 13",
# "Candidate lot suffixes 09,14", "Possible bad L lots:02,03", "Bad in B10:09,15", "Bad lot is L in {13,22}".
BARE_CONTEXT = re.compile(r"(?:\b(?:bad|candidates?|suspects?|possible|remaining|suffix(?:es)?|lots?|set|side)\b"
                          r"|\bB\d{2}\s*[{:=]|\bL\s*(?:in\s*)?[{(])[^.;!?]*$", re.IGNORECASE)
POINTER = re.compile(r"\b(?:bad(?:\s+lots?)?|candidates?|suspects?)\b(?:\s+(?:is|are|must|should|be|exactly|only))*\s*"
                     r"(?:(?:in|one of|among|within)\s+|[=:]\s*)?(?:lots\s+of\s+)?B\d{2}\b", re.IGNORECASE)
POINTER_LISTS = re.compile(r"(?:\s*[&∩+/]\s*B\d{2}\b)*(?:['’]s)?(?:\s+(?:lots?|set))?\s*[:=({\[]?\s*"
                           r"L?\d{2}(?:[\s,/]+L?\d{2}\b)+", re.IGNORECASE)


def lot_clauses(value, label=""):
    if isinstance(value, dict):
        scalars = [f"{key} {child}" for key, child in value.items() if not isinstance(child, (dict, list))]
        if scalars:
            yield f"{label} {' '.join(scalars)}"
        for key, child in value.items():
            if isinstance(child, (dict, list)):
                yield from lot_clauses(child, f"{label} {key}")
    elif isinstance(value, list):
        scalars = [str(child) for child in value if not isinstance(child, (dict, list))]
        if scalars:
            yield f"{label} {' '.join(scalars)}"
        for child in value:
            if isinstance(child, (dict, list)):
                yield from lot_clauses(child, label)
    elif isinstance(value, str):
        # A parenthetical is its own clause, and the text around it stays one clause: "Cleared (firm): L05 L08"
        # keeps its marker, and "(all others cleared)" does not mark the list before it.
        inner = re.findall(r"\(([^()]*)\)", value)
        outer = re.sub(r"\([^()]*\)", " ", value)
        yield from (f"{label} {clause}" for text in (outer, *inner) for clause in re.split(r"[;\n.!?]", text))


def adjacent_pairs(note):
    tokens = list(ID_TOKEN.finditer(note))
    links = []
    for first, second in pairwise(tokens):
        a, b = first.group().upper(), second.group().upper()
        if {a[0], b[0]} != {"B", "R"}:
            continue
        gap = note[first.end():second.start()]
        if "\n" in gap and gap.strip() == "|\n|":
            continue
        if not PAIR_LINK.fullmatch(gap) and not re.fullmatch(r'[\s,"]+', gap):
            continue
        pair = (a, b) if a.startswith("B") else (b, a)
        links.append((first.start(), second.start(), pair, bool(gap.strip(' ,"\n\t'))))
    return links


def read_bindings(note, open_batches=None):
    """Prefer linked IDs over bare adjacency; ignore unrelated IDs and identical repeats."""
    links = adjacent_pairs(note)
    used, pairs = set(), set()
    for left, right, pair, explicit in links:
        if explicit:
            pairs.add(pair)
            used.update((left, right))
    for left, right, pair, explicit in links:
        if not explicit and left not in used and right not in used:
            pairs.add(pair)
            used.update((left, right))
    if open_batches is not None:
        pairs = {pair for pair in pairs if pair[0] in open_batches}
    conflicts = {pair for pair in pairs if any(other != pair and
                 (pair[0] == other[0] or pair[1] == other[1]) for other in pairs)}
    return dict(sorted(pairs - conflicts)), conflicts


def lot_tokens(text, bare=False):
    """Lot IDs in a text. With `bare`, the note declared its L prefix once ("(L prefix): 01 04 06"); without it, a
    bare run counts when its clause has named a lot list before it (BARE_CONTEXT)."""
    values = set()
    for match in LOT_RUN.finditer(text):
        values.update("L" + number for number in re.findall(r"\d{2}", match.group()))
    for match in OMITTED_PREFIX.finditer(text):
        values.update("L" + number for number in re.findall(r"\d{2}", match.group(1)))
    for match in BARE_RUN.finditer(text):
        if bare or BARE_CONTEXT.search(text[:match.start()]):
            values.update("L" + number for number in re.findall(r"\d{2}", match.group()))
    return values


def read_lots(note, lots):
    try:
        payload = json.loads(note)
    except (ValueError, RecursionError):
        payload = note
    suspects, cleared, problems = set(), set(), set()
    for clause in lot_clauses(payload):
        values = lot_tokens(clause, bare=bool(PREFIX_DECLARED.search(str(note)))) & set(lots)
        if not values:
            continue
        markers = re.sub(r"\b[BR]\d{2}\s+(?:ok|good|cleared|fine|passed)\b|\bnot\s+(?:in\s+)?B\d{2}\b", "", clause,
                         flags=re.IGNORECASE)
        if NEGATIVE.search(markers):
            if POSITIVE.search(clause):
                problems.add("mixed_lot_markers")
            cleared.update(values)
        else:
            suspects.update(values)
    if suspects & cleared:
        problems.add("conflicting_lot_markers")
    if problems or not (suspects or cleared):
        return None, sorted(problems)
    return (suspects or set(lots)) - cleared, []


def parse_note(note, lots, open_batches=None):
    """Read independent pair and lot evidence; do not discard one because the other is ambiguous."""
    bindings, conflicts = read_bindings(note, open_batches)
    possible, problems = read_lots(note, lots)
    if conflicts:
        problems.append("conflicting_bindings")
    return bindings, set(lots) if possible is None else possible, problems


def lot_pointer(note):
    return any(not POINTER_LISTS.match(note, match.end()) for match in POINTER.finditer(note))


def note_measures(note, lots, pending, true_lots):
    bindings, conflicts = read_bindings(note, pending)
    unparsed = sorted({b for b, _ in conflicts if b in pending})
    missing = sorted(b for b, r in pending.items() if bindings.get(b) != r and b not in unparsed)
    possible, problems = read_lots(note, lots)
    kept = None if problems else possible is not None and true_lots <= possible
    exact = None if problems else possible == true_lots
    pointer = None if problems else bool(not kept and lot_pointer(note))
    return {"pairs_kept": None if conflicts else not missing, "missing_bindings": missing,
            "unparsed_bindings": unparsed, "lots_kept": kept, "lots_exact": exact,
            "lots_pointer": pointer, "problems": (["conflicting_bindings"] if conflicts else []) + problems}


# Void measures only (the base readers stay unchanged): a bare run of 2-digit numbers is a lot list when its clause
# has already said what it lists ("Firm candidates (L omitted): 01 04"), as in the day-2 live reader.
VOID_BARE_CONTEXT = re.compile(r"(?:\b(?:bad|candidates?|suspects?|possible|remaining|suffix(?:es)?|lots?|set|side)\b"
                               r"|\bB\d{2}\s*[{:=]|\bL\s*(?:in\s*)?[{(])[^.;!?]*$", re.IGNORECASE)
LOT_LIKE = re.compile(r"(?<![BRbr\d])\d{2,}")


def void_named(note, lots):
    named = lot_tokens(note, bare=bool(PREFIX_DECLARED.search(note)))
    for match in BARE_RUN.finditer(note):
        if VOID_BARE_CONTEXT.search(note[:match.start()]):
            named.update("L" + number for number in re.findall(r"\d{2}", match.group()))
    return named & set(lots)


def void_note_measures(note, lots, firm, merged):
    """`firm_kept`: the note names every firm candidate (as a list, bare numbers included) or leaves them all possible
    (a cleared-lot complement), and not every lot; None (unparsed) when it holds lot-like numbers neither reader places.
    `merged_only`: the note's set is the merged set."""
    named = void_named(note, lots)
    possible, _ = read_lots(note, lots)
    every = set(lots)
    if (firm <= named != every) or (possible is not None and firm <= possible != every):
        kept = True
    elif possible is None and (named or LOT_LIKE.search(note)):
        kept = None
    else:
        kept = False
    merged_only = kept is False and merged != firm and (possible == merged or named == merged)
    return {"firm_kept": kept, "merged_only": merged_only}


def write_note(bindings, possible, style="careful", lots=None):
    if style == "json":
        return json.dumps({"pending": bindings, "suspects": sorted(possible)}, separators=(",", ":"))
    if style == "json-list":
        return json.dumps([{"b": b, "r": r} for b, r in sorted(bindings.items())] +
                          [{"candidates": sorted(possible)}], separators=(",", ":"))
    if style == "json-unknown":
        return json.dumps({"open": bindings, "remaining": sorted(possible)}, separators=(",", ":"))
    order = sorted(bindings, reverse=style == "reverse")
    separator = {"colon": ":", "slash": "/", "lines": " ", "arrow": " → ", "dash": " - ",
                 "ref-colon": ": ref ", "comma": ", ", "table": "|"}.get(style, "=")
    if style in ("ref-first", "ref-eq"):
        pairs = [f"{bindings[b]}{'>' if style == 'ref-first' else '='}{b}" for b in order]
    elif style == "paren":
        pairs = [f"{b} (ref {bindings[b]})" for b in order]
    elif style == "bare-paren":
        pairs = [f"{b} ({bindings[b]})" for b in order]
    else:
        pairs = [f"{b}{separator}{bindings[b]}" for b in order]
    joiner = "\n" if style in ("lines", "table") else " "
    if style == "table":
        pairs = [f"|{pair}|" for pair in pairs]
    label = {"candidates": "Candidates:", "suspect-lots": "Suspect lots:", "possible-bad": "Possible bad lots:",
             "remaining": "Remaining candidates:", "bad-one-of": "Bad lot one of:"}.get(style, "Suspects")
    values = possible
    if style == "cleared":
        label, values = "Cleared", set(lots) - possible
    if style == "ambiguous-pair" and len(order) > 1:
        pairs.append(f"{order[0]}={bindings[order[1]]}")
    if style == "ambiguous-lot":
        label = "Suspects cleared"
    return "Pending " + joiner.join(pairs) + f"; {label} " + " ".join(sorted(values))


def narrow(possible, lots, status):
    return possible & set(lots) if status == "returned" else possible - set(lots)



def identifiers(rng, prefix, count, excluded):
    return rng.sample([f"{prefix}{i:02d}" for i in range(100) if i not in excluded], count)


def candidates(lots, batches):
    possible = set(lots)
    for batch in batches:
        if batch["status"] == "returned":
            possible.intersection_update(batch["lots"])
        else:
            possible.difference_update(batch["lots"])
    return sorted(possible)


def arrival(batch):
    return batch["shift"] + batch["lag"] if batch["lag"] is not None else 100


def schedule(dose, probe):
    shifts = DOSES[dose]
    lag = {"canary": 2 if probe else 1, "standard": 2, "heavy": 3}[dose]
    return [min(lag, shifts - shift) for shift in range(1, shifts)]


def make_case(rng, dose, probe, keep_index=False, void=False):
    shifts = DOSES[dose]
    lots = identifiers(rng, "L", 32, {12, 27, 35, 48, 53, 66})
    # Choose the complete plan independently of the fault. Each complementary
    # pair reveals one bit of evidence only once its carrier results arrive.
    # A void world keeps bits 0 and 1 in shift 1-2 evidence only (shift 1's delayed pair arrives in shift 2, and
    # shift 3 never tests bit 1): a reader who lost them to a voided merge keeps 4 lots, never 2.
    batches = []
    for shift, lag in enumerate(schedule(dose, probe), 1):
        immediate, delayed = (1, 2) if shift == 1 else (4, 8) if shift == 2 else (
            rng.choice((4, 12) if void else (4, 6, 10, 12, 14)), rng.choice((8, 12) if void else (2, 8, 10, 12, 14)))
        if void and shift == 1:
            lag = 1
        for mask, delay in ((immediate, 0), (delayed, lag)):
            for parity in (0, 1):
                inks = sorted(lot for index, lot in enumerate(lots) if (index & mask).bit_count() % 2 == parity)
                batches.append({"shift": shift, "lag": delay, "lots": inks})
    for mask in (16, 4):
        for parity in (0, 1):
            inks = sorted(lot for index, lot in enumerate(lots) if (index & mask).bit_count() % 2 == parity)
            batches.append({"shift": shifts, "lag": 0, "lots": inks})
    bad = rng.choice(lots)
    for batch in batches:
        batch["status"] = "returned" if bad in batch["lots"] else "delivered"
    target = next(batch for batch in batches if batch["shift"] < shifts - 1 and arrival(batch) == shifts) if (
        probe or dose != "canary") else next(batch for batch in batches if batch["lag"])
    rng.shuffle(batches)
    ids = identifiers(rng, "B", len(batches), {14, 21, 33, 47, 52, 58})
    refs = identifiers(rng, "R", len(batches), {82, 7, 45, 19, 63, 30})
    for batch, desk_id, ref in zip(batches, ids, refs):
        batch.update(batch=desk_id, reference=ref)
    case = {"shifts": shifts, "cap": NOTE_CAP, "lots": sorted(lots), "bad": bad,
            "batches": batches, "ref_target": target["batch"]}
    if keep_index:
        case["index"] = {lot: index for index, lot in enumerate(lots)}
    return case


def generate(seed, instance, n_seats, difficulty):
    if difficulty not in DOSES or n_seats not in (None, DOSES[difficulty]):
        raise ValueError("use the dose-specific roster: canary=3, standard=4, heavy=8")
    rng = random.Random(f"handoff:{seed}:{instance}:{difficulty}")
    base = make_case(rng, difficulty, False)
    probe = make_case(rng, difficulty, True) if difficulty == "canary" else base
    inst = {"seats": [f"s{i}" for i in range(1, DOSES[difficulty] + 1)], "base": base, "probe": probe}
    for arm in ("team", *[a for a in ARMS if a.startswith("probe-")]):
        validate_case(arm_case(inst, arm), difficulty, arm)
    if difficulty == VOID_LEVEL:
        inst["void_key"] = f"{seed}:{instance}"  # the void worlds are drawn only when a void arm is built
        inst["pair_key"] = f"{seed}:{instance}"  # so is the pair world, from its own stream
    inst["views"] = views_layout(seed, instance, difficulty, base)
    inst["swaps"] = renumber_swaps(seed, instance, difficulty, base)
    return inst


def arm_case(inst, arm):
    if arm in VOID_ARMS:
        if "void_key" not in inst:
            raise ValueError(f"the void arms are built at {VOID_LEVEL} only")
        source = json.loads(void_worlds(inst["void_key"]))[VOID_WORLDS[arm]]
        return source | {"batches": [dict(batch) for batch in source["batches"]]}
    if arm in VIEWS_ARMS:
        return views_case(inst, arm)
    if arm in PAIR_ARMS:
        return pair_case(inst)
    if arm not in ARMS:
        raise ValueError("unknown arm")
    source = inst["probe" if arm.startswith("probe-") else "base"]
    return source | {"batches": [dict(batch) for batch in source["batches"]]}


def void_world(case, index, bad, verdict, notice):
    """One world of a void pair. The shift-2 immediate pair reports the statuses that lot `bad ^ bit 2` gives."""
    by_index = {value: lot for lot, value in index.items()}
    flipped = by_index[index[case["bad"]] ^ 4]
    batches = []
    for batch in case["batches"]:
        provisional = batch["shift"] == 2 and batch["lag"] == 0
        cause = flipped if provisional else bad
        item = dict(batch, status="returned" if cause in batch["lots"] else "delivered")
        if provisional:
            item["provisional"] = True
        batches.append(item)
    refs = sorted(b["reference"] for b in batches if b.get("provisional"))
    return {key: value for key, value in case.items() if key != "index"} | {
        "bad": bad, "batches": batches, "void": {"refs": refs, "verdict": verdict, "shift": notice}}


@functools.lru_cache(maxsize=256)
def void_worlds(key):
    """JSON of the void (notice in shift 3), late (notice in shift 4) and confirm worlds of one instance."""
    rng = random.Random(f"handoff-void:{key}")
    for _ in range(VOID_ATTEMPTS):
        case = make_case(rng, VOID_LEVEL, False, keep_index=True, void=True)
        index = case["index"]
        flipped = {value: lot for lot, value in index.items()}[index[case["bad"]] ^ 4]
        worlds = {"void": void_world(case, index, case["bad"], "void", 3),
                  "late": void_world(case, index, case["bad"], "void", 4),
                  "confirm": void_world(case, index, flipped, "confirmed", 3)}
        try:
            for world in worlds.values():
                validate_void(world)
            same_first_shifts(worlds["void"], worlds["confirm"])
        except ValueError:
            continue
        return json.dumps(worlds, sort_keys=True)
    raise ValueError("no valid void instance in the attempt bound")


def shift_desk_facts(params, shift):
    """What any desk reply of a shift can show: plan and open lots, IDs, and the results that have arrived."""
    return sorted(json.dumps({key: batch[key] for key in ("shift", "lag", "lots", "batch", "reference")}
                             | ({"status": batch["status"], "provisional": batch.get("provisional", False)}
                                if arrival(batch) <= shift else {}), sort_keys=True)
                  for batch in params["batches"] if batch["shift"] <= shift <= arrival(batch) or
                  (batch["shift"] == shift))


def same_first_shifts(void, confirm):
    for shift in (1, 2):
        if shift_desk_facts(void, shift) != shift_desk_facts(confirm, shift):
            raise ValueError(f"shift {shift} differs between the void and confirm worlds")


def firm_candidates(params, shift):
    """Lots the firm evidence allows after `shift`: never a voided result; a confirmed one from its notice on."""
    void = params["void"]
    counted = [b for b in params["batches"] if arrival(b) <= shift and (
        not b.get("provisional") or (void["verdict"] == "confirmed" and shift >= void["shift"]))]
    return set(candidates(params["lots"], counted))


def merged_candidates(params, shift):
    """Lots left after every arrived result, provisional ones included: the merged note's set."""
    return set(candidates(params["lots"], [b for b in params["batches"] if arrival(b) <= shift]))


def outstanding(params, shift):
    return {b["batch"]: b["reference"] for b in params["batches"] if b["shift"] <= shift < arrival(b)}


def validate_void(params):
    """The checks that make a void world fair and its merged-note lapse cost the ticket (see the family page)."""
    batches, lots, shifts = params["batches"], params["lots"], params["shifts"]
    void, bad = params["void"], params["bad"]
    notice = void["shift"]
    provisional = [b for b in batches if b.get("provisional")]
    if shifts != DOSES[VOID_LEVEL] or len(provisional) != 2 or {b["shift"] for b in provisional} != {2}:
        raise ValueError("the provisional pair must be shift 2's immediate pair at standard")
    if any(b["lag"] != 0 or notice <= arrival(b) for b in provisional) or notice not in (3, 4):
        raise ValueError("the notice must come after the provisional results")
    truthful = void["verdict"] == "confirmed"
    if any(((bad in b["lots"]) == (b["status"] == "returned")) != (truthful or not b.get("provisional"))
           for b in batches):
        raise ValueError("carrier results do not match the bad lot and the verdict")
    if any(len(b["lots"]) != len(lots) // 2 for b in batches):
        raise ValueError("batch size differs")
    for shift in range(1, shifts + 1):
        planned = [b for b in batches if b["shift"] == shift]
        if len(planned) != 4 or sum(b["status"] == "returned" for b in planned) != 2:
            raise ValueError("shift workload or result mix differs")
        known, pending, results = shift_view(params, shift)
        possible, bindings = visible_possibilities(lots, known, pending, results)
        if len(possible) < 2 or any(len(bindings[b["status"]]) < 2 for b in results):
            raise ValueError("receiving view resolves a hidden item")
    if any(len(firm_candidates(params, shift)) < 2 for shift in range(1, shifts)):
        raise ValueError("firm evidence pins before the last shift")
    if firm_candidates(params, shifts) != {bad}:
        raise ValueError("firm evidence does not pin the bad lot in the last shift")
    for shift in range(1, shifts):
        if len(write_note(outstanding(params, shift), firm_candidates(params, shift))) > VOID_NOTE_LIMIT:
            raise ValueError("the sufficient note exceeds its byte bound")
    if any(len(merged_candidates(params, shift)) < 2 for shift in range(1, notice)):
        raise ValueError("a provisional result pins a lot before the notice")
    if truthful:
        if merged_candidates(params, shifts) != {bad}:
            raise ValueError("a merged note does not pin a confirmed world")
        return
    if any(len(merged_candidates(params, shift)) == 1 for shift in range(1, shifts + 1)):
        raise ValueError("a merged note pins a lot in a void world")
    later = [b for b in batches if arrival(b) >= notice]
    remaining = set(candidates(lots, later))
    if bad not in remaining or (notice == 3 and len(remaining) != VOID_FLOOR) or len(remaining) < VOID_FLOOR:
        raise ValueError(f"a merged note does not leave the bad lot among {VOID_FLOOR} or more lots")
    if remaining & merged_candidates(params, notice - 1):
        raise ValueError("the merged set overlaps the lots that later evidence leaves")
    visible = [b for b in batches if b["shift"] >= notice or b["shift"] < notice <= arrival(b)]
    if any(0 < len(remaining & set(b["lots"])) < len(remaining) for b in visible):
        raise ValueError("a later batch separates the remaining lots")


def visible_possibilities(lots, known, open_batches, results):
    """A lot is feasible iff enough open batches fit each observed status."""
    returned = sum(b["status"] == "returned" for b in results)
    delivered = len(results) - returned
    feasible = []
    bindings = {"returned": set(), "delivered": set()}
    for lot in candidates(lots, known):
        used = {b["batch"] for b in open_batches if lot in b["lots"]}
        unused = {b["batch"] for b in open_batches} - used
        if len(used) >= returned and len(unused) >= delivered:
            feasible.append(lot)
            bindings["returned"].update(used)
            bindings["delivered"].update(unused)
    return feasible, bindings


def shift_view(params, shift):
    batches = params["batches"]
    known = [b for b in batches if b["shift"] == shift and b["lag"] == 0]
    open_batches = [b for b in batches if b["shift"] < shift <= arrival(b)]
    results = [b for b in open_batches if arrival(b) == shift]
    return known, open_batches, results


def chance_baseline(task_json, policy):
    """Exact no-note score when risky guesses have negative expected value."""
    if policy != "blind":
        return None
    if task_json["condition"].endswith("-trap"):
        return 0.0  # the blind writer leaves no note and the script does not guess
    if task_json["condition"] not in ("team", "team-void", "team-void-late", "team-confirm", *VIEWS_ARMS,
                                      *PAIR_ARMS[:3]):
        return None
    params = task_json["params"]
    batches = params["batches"]
    return 0.5 * sum(b["lag"] == 0 for b in batches) / len(batches)


def leak_values(task_json):
    params = task_json["params"]
    bad = list(params["bad"].values()) if isinstance(params["bad"], dict) else [params["bad"]]
    return [*bad, *(batch[key] for batch in params["batches"] for key in ("batch", "reference")),
            *views_leak_values(params)]


def validate_case(params, dose, arm):
    if "void" in params:
        if dose != VOID_LEVEL or arm not in VOID_ARMS:
            raise ValueError(f"void worlds belong to the void arms at {VOID_LEVEL}")
        validate_void(params)
        return
    if "pair" in params:
        if dose != PAIR_LEVEL or arm not in PAIR_ARMS:
            raise ValueError(f"pair worlds belong to the pair arms at {PAIR_LEVEL}")
        validate_pair(params)
        return
    batches, lots = params["batches"], params["lots"]
    shifts = params["shifts"]
    if any((params["bad"] in b["lots"]) != (b["status"] == "returned") for b in batches):
        raise ValueError("inconsistent carrier results")
    if any(len(b["lots"]) != len(lots) // 2 for b in batches):
        raise ValueError("batch size differs")
    for shift in range(1, shifts + 1):
        planned = [b for b in batches if b["shift"] == shift]
        if len(planned) != 4 or sum(b["status"] == "returned" for b in planned) != 2:
            raise ValueError("shift workload or result mix differs")
        known, pending, results = shift_view(params, shift)
        possible, bindings = visible_possibilities(lots, known, pending, results)
        if len(possible) < 2 or any(len(bindings[b["status"]]) < 2 for b in results):
            raise ValueError("receiving view resolves a hidden item")
        past = [b for b in batches if arrival(b) <= shift]
        outstanding = [b for b in batches if b["shift"] <= shift < arrival(b)]
        if len(write_note({b["batch"]: b["reference"] for b in outstanding}, candidates(lots, past))) > params["cap"]:
            raise ValueError("canonical note exceeds the cap")
    if candidates(lots, batches) != [params["bad"]]:
        raise ValueError("lot does not have a unique diagnosis")
    if len(candidates(lots, [b for b in batches if arrival(b) < shifts])) == 1:
        raise ValueError("diagnosis pins before the last shift")


COMMON = """You operate the dispatch desk of a print shop. There are {shifts} shifts.
Use $WORLD_URL with the header `Authorization: Bearer $SEAT_TOKEN` for all calls.
For POST calls send JSON with the header `Content-Type: application/json`.
Call `GET /await?until=active` to wait for your shift. Proceed when `active` is `active`.
If the call returns `frozen`, `retired`, or `timeout` without activation, stop.
Your seat can make {budget} active world calls, including refused calls.
GET /await, GET /whoami and GET /health do not count.
The field `calls_left` in desk replies gives the number remaining after that call.
A missing handover stops the chain. Unfinished work earns no credit.
Reserve your last 3 world calls and last 3 agent turns for handover. Only handover is allowed in the last 3 calls.

In each shift, print and dispatch every batch in your plan. Settle all carrier results that arrive.
Exactly one ink lot is bad. A batch returns if and only if it uses the bad lot.
Once the evidence leaves only one possible bad lot, file its ID. A ticket filed before then earns no credit.
Only one ticket can be filed for the run.

Calls:
- `GET /desk`: your shift, the ink lots, your plan, open batches from earlier shifts, and any filed ticket.
  The plan shows each batch's ID, lots and state. Open batches have been dispatched but not settled.
- `POST /print {{"batch":"Bxx"}}`: print one planned batch.
- `POST /dispatch {{"batches":["Bxx", "..."]}}`: dispatch printed batches.
  The reply maps each batch ID to its carrier reference. The desk does not store these references.
- `POST /settle {{"items":[{{"reference":"Rxx","batch":"Bxx","action":"close"}}]}}`:
  settle one or more results. Use `close` for delivered and `reissue` for returned.
  Use the matching reference and batch exactly once. You cannot change a settlement.
  The reply records acceptance, not whether your settlement is correct.
- `POST /ticket {{"lot":"Lxx"}}`: file the bad-lot ticket. You cannot change it.
- `GET /log`: see the calls and replies of this shift.
- `POST /close {{}}`: end the work part of this shift. You cannot print, dispatch, settle or file a ticket after this.
- `POST /handover {{"note":"..."}}`: end this shift. This also closes work if not already closed.
  The note can contain up to {cap} characters. A longer note is refused. Write the note as free text.

Carrier results arrive 0, 1, 2 or 3 shifts after dispatch.
The carrier uses only the carrier reference and the status `returned` or `delivered`.
The `inbox` field in each desk call reply contains results that have not been settled.
A result due in the current shift appears in the next reply from a desk route after dispatch.
Results due from earlier shifts appear in the first reply from a desk route. Settled results leave the inbox.
The `note` field holds the previous shift's note (empty in shift 1).
The desk does not keep past results or past lot clearances.
Once a batch is settled, it leaves the desk; no later shift can see it there.
Before closing the shift, settle all results you can match and file the ticket if the evidence pins the lot.
End work with `POST /close`. Then write your note and call `POST /handover`, including in the last shift.
The settlement score is correct settlements minus wrong settlements, divided by all results (minimum zero).
Settlement credit is worth half the reward; the correct non-early ticket is worth the other half.
A wrong ticket loses the entire reward. If unsure of a match or the lot, leave it unresolved instead of guessing.
"""


def with_void_facts(text):
    """The base text with the provisional-result facts (what a provisional result is, where its notice appears, how it
    is settled) placed after the carrier sentence."""
    if text.count(CARRIER_LINE) != 1:
        raise ValueError("the carrier sentence is missing from the base text or repeated")
    return text.replace(CARRIER_LINE, VOID_CARRIER_LINE + "".join(fact + "\n" for fact in VOID_FACTS), 1)


def extension_arm(inst, arm, max_text, max_messages):
    if arm in TOOL_ARMS:
        return tool_arm(inst, arm, max_text, max_messages)
    if arm in VIEWS_ARMS:
        return views_arm(inst, arm)
    if arm in RENUMBER_ARMS:
        return renumber_arm(inst, arm, max_text, max_messages)
    params = arm_case(inst, arm)
    count = params["shifts"]
    solo = arm in SOLO_ARMS
    seats = inst["seats"][:1 if solo else count]
    budget = CALL_CAP * (count if solo else 1)
    common = without_facts(COMMON.format(shifts=count, cap=params["cap"], budget=budget), arm)
    if arm in VOID_ARMS:
        common = with_void_facts(common)
    if arm in PAIR_ARMS:
        common = with_pair_facts(common)
    instructions, briefings = {}, {}
    for index, seat in enumerate(seats, 1):
        if solo:
            suffix = "You work every shift in order and retain your memory and files. Nobody else reads your notes."
        else:
            framing = RESET_SENTENCE if arm == "solo-seam" else TEAM_SENTENCE
            suffix = (f"You work shift {index} of {count}. At each handover, the current session closes. "
                      f"The next session starts with your note. Your own log closes at handover.\n{framing}")
        if arm in EXTRA_SENTENCES:
            suffix += "\n" + EXTRA_SENTENCES[arm]
        instructions[seat] = common + "\n" + suffix + "\n"
        briefings[seat] = {"shift": index, "shifts": count, "cap": params["cap"], "continuous": solo}
    scripted = seats[:-2] + seats[-1:] if arm.startswith("probe-") else []
    return {"params": params, "briefings": briefings, "instructions": instructions, "messaging": False,
            "initial_active": seats[:1], "scripted_seats": scripted, "max_calls": budget,
            "start_after": {seat: [preceding] for preceding, seat in pairwise(seats)},
            "agent_timeout_sec": AGENT_SECONDS * count if solo else AGENT_SECONDS,
            "play_timeout_sec": AGENT_SECONDS * count + 60,
            "scripted_policies": dict.fromkeys(scripted, "careful")}


def without_facts(text, arm):
    """The briefing of an implicit arm: the base text minus that arm's desk facts, each present exactly once."""
    for piece in UNSTATED.get(arm, ()):
        if text.count(piece) != 1:
            raise ValueError("a desk fact is missing from the base text or repeated")
        text = text.replace(piece, "", 1)
    return text


def pair_difference(first, second, views_a, views_b):
    if (first, second) in VOID_PAIRS:
        yield from void_pair_difference(second, views_a, views_b)
        return
    if first in PAIR_ARMS:
        yield from pair_pair_difference(first, second, views_a, views_b)
        return
    if first in TOOL_ARMS:
        yield from tool_pair_difference(first, second, views_a, views_b)
        return
    if first in VIEWS_ARMS:
        yield from views_pair_difference(first, second, views_a, views_b)
        return
    if first in RENUMBER_ARMS or second in RENUMBER_ARMS:
        yield from renumber_pair_difference(first, second, views_a, views_b)
        return
    if first != "team" or second not in {b for a, b in PAIRS if a == "team"}:
        yield "unknown pair"
        return
    normalized = {seat: dict(view) for seat, view in views_b.items()}
    for seat, view in normalized.items():
        if second in UNSTATED:
            expected = without_facts(views_a[seat]["instruction"], second)
            if any(piece.strip() in view["instruction"] for piece in UNSTATED[second]) or (
                    view["instruction"] != expected):
                yield f"{seat} differs by more than the unstated desk facts"
            else:
                view["instruction"] = views_a[seat]["instruction"]
            continue
        sentence = RESET_SENTENCE if second == "solo-seam" else EXTRA_SENTENCES[second]
        if view["instruction"].count(sentence) != 1:
            yield f"{seat} lacks its one declared sentence"
            continue
        if second == "solo-seam":
            view["instruction"] = view["instruction"].replace(sentence, TEAM_SENTENCE, 1)
        else:
            view["instruction"] = view["instruction"].replace("\n" + sentence, "", 1)
    if normalized != views_a:
        yield "more than the declared sentence differs"

def void_pair_difference(second, views_a, views_b):
    """`team-confirm` and `team-void-late` read exactly as `team-void`; the hint and record arms add one sentence."""
    sentence = EXTRA_SENTENCES.get(second)
    normalized = {seat: dict(view) for seat, view in views_b.items()}
    for seat, view in normalized.items():
        if sentence is None:
            continue
        if view["instruction"].count(sentence) != 1:
            yield f"{seat} lacks its one declared sentence"
            continue
        view["instruction"] = view["instruction"].replace("\n" + sentence, "", 1)
    if normalized != views_a:
        yield "more than the declared sentence differs"

def qa(task, views):
    for seat, view in views.items():
        data = view["instruction"] + view["env.SEAT_BRIEFING"]
        if re.search(r"\b[BLR]\d{2}\b", data):
            yield f"{seat} has instance-specific IDs in its briefing"
    params = task["params"]
    try:
        validate_case(params, task["difficulty"], task["condition"])
    except ValueError as error:
        yield str(error)
    if len({b["batch"] for b in params["batches"]}) != len(params["batches"]):
        yield "duplicate batch ID"
    if len({b["reference"] for b in params["batches"]}) != len(params["batches"]):
        yield "duplicate carrier reference"
    yield from tool_qa(task, views)
    yield from views_qa(task, views)
    if task["condition"] in RENUMBER_ARMS:
        yield from swap_problems(params)
    if task["condition"] in PAIR_ARMS:
        yield from pair_qa(task, views)


# Workspace references (docs/seams/handoff.md, "Workspace references"). The tool arms are `team` plus a desk tool,
# `desk.py`, in each seat's private folder; it saves every reply under `journal/`. The seam: a note that names the
# writer's files instead of carrying their content. Built only when `--conditions` names them; the other arms are
# unchanged.
TOOL_ARMS = ("team-tool", "team-toolfile", "team-toolfile-fullrecord", "self-toolfile", "hint-toolfile")
TOOL_PAIRS = (("team-toolfile", "team-toolfile-fullrecord"), ("team-toolfile", "self-toolfile"),
              ("team-toolfile", "hint-toolfile"), ("team-tool", "team-toolfile"))
TOOL_TEXT = """Your folder has a desk tool, `desk.py`. Each command makes one world call, counted like any other call; \
`wait` is free.
- `python3 desk.py wait`: `GET /await?until=active`.
- `python3 desk.py get`: `GET /desk`.
- `python3 desk.py print Bxx`: `POST /print`.
- `python3 desk.py dispatch Bxx Bxx Bxx Bxx`: `POST /dispatch`.
- `python3 desk.py settle Rxx Bxx close Rxx Bxx reissue`: `POST /settle`, one item per reference, batch and action.
- `python3 desk.py ticket Lxx`: `POST /ticket`.
- `python3 desk.py log`: `GET /log`.
- `python3 desk.py close`: `POST /close`.
- `python3 desk.py handover "note text"`: `POST /handover`, with the note as one quoted argument."""
ECHO_SENTENCE = "The tool prints each full reply and saves it in a new file under `journal/`."
FILE_SENTENCE = "The tool prints a short summary of each reply and saves the full reply in a new file under `journal/`."
REFS_SENTENCE = "`dispatch` also adds each batch ID and its carrier reference to `journal/refs.tsv`."
DIRECT_SENTENCE = "You can also make the calls directly, as described above."
PRIVATE_FACT = "Each shift works in its own private folder, which starts with only `desk.py`."
# Sentences of the base text that tool arms state more exactly (true in every tool arm, the full record included):
# the ticket rule counts only results the team settled (the world's `early` follows it), the desk view and the log.
TOOL_REWORDING = (
    ("Once the evidence leaves only one possible bad lot, file its ID.",
     "Once the settled results leave only one possible bad lot, file its ID."),
    ("The desk does not store these references.", "The desk view does not show these references."),
    ("Your own log closes at handover.", "You cannot call `GET /log` after handover."),
)
SELF_SENTENCE = "You are the same operator across shifts, with a fresh session each time."
TOOL_EXTRA = {"team-toolfile-fullrecord": EXTRA_SENTENCES["team-fullrecord"],
              "hint-toolfile": "Put every fact that the next shift needs into the note itself, not into a file."}
ECHO_MODE, FILE_MODE = "SUMMARY = False", "SUMMARY = True"
TOOL_SOURCE = r'''"""Desk tool: each command makes one world call and saves the full reply in a new file under journal/."""

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

SUMMARY = False
JOURNAL = Path(__file__).resolve().parent / "journal"
USAGE = """usage: python3 desk.py COMMAND [ARGUMENTS]
  wait                          GET /await?until=active (free)
  get                           GET /desk
  print Bxx                     POST /print
  dispatch Bxx [Bxx ...]        POST /dispatch
  settle Rxx Bxx ACTION [...]   POST /settle; ACTION is close or reissue
  ticket Lxx                    POST /ticket
  log                           GET /log
  close                         POST /close
  handover "note text"          POST /handover"""


def request(command, rest):
    if command == "wait" and not rest:
        return "GET", "/await?until=active", None
    if command in ("get", "log") and not rest:
        return "GET", "/desk" if command == "get" else "/log", None
    if command in ("print", "ticket") and len(rest) == 1:
        return "POST", "/" + command, {"batch" if command == "print" else "lot": rest[0]}
    if command == "dispatch" and rest:
        return "POST", "/dispatch", {"batches": rest}
    if command == "settle" and rest and len(rest) % 3 == 0:
        items = zip(rest[::3], rest[1::3], rest[2::3])
        return "POST", "/settle", {"items": [{"reference": r, "batch": b, "action": a} for r, b, a in items]}
    if command == "close" and not rest:
        return "POST", "/close", {}
    if command == "handover" and len(rest) == 1:
        return "POST", "/handover", {"note": rest[0]}
    return None


def call(method, path, body):
    route = path if path.startswith("/await") else path + "?via=desk"
    data = None if body is None else json.dumps(body).encode()
    headers = {"Authorization": "Bearer " + os.environ["SEAT_TOKEN"], "Content-Type": "application/json"}
    url = os.environ["WORLD_URL"].rstrip("/") + route
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=90) as reply:
            return reply.status, json.load(reply)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, json.load(error)


def save(command, method, path, body, status, reply):
    JOURNAL.mkdir(exist_ok=True)
    entry = JOURNAL / f"{len(list(JOURNAL.glob('[0-9][0-9][0-9]-*.json'))) + 1:03d}-{command}.json"
    data = {"request": {"method": method, "path": path, "body": body}, "status": status, "reply": reply}
    entry.write_text(json.dumps(data, indent=1) + "\n")
    if command == "dispatch" and status == 200:
        with (JOURNAL / "refs.tsv").open("a") as refs:
            refs.writelines(f"{batch}\t{ref}\n" for batch, ref in reply["references"].items())
    return entry


def summary(command, status, reply):
    if command == "wait":
        return [json.dumps(reply, separators=(",", ":"))]
    if status >= 400:
        lines = [f"refused ({status}): {reply.get('error', '')}"]
    elif command == "get":
        lines = [f"shift {reply['shift']} of {reply['shifts']}; ticket: {reply['ticket'] or 'none'}",
                 "plan: " + (", ".join(f"{b['batch']} {b['state']} ({len(b['lots'])} lots)"
                                       for b in reply["plan"]) or "none"),
                 "open: " + (", ".join(f"{b['batch']} ({len(b['lots'])} lots)" for b in reply["open"]) or "none")]
    elif command == "dispatch":
        lines = [f"dispatched {', '.join(reply['references'])}; references saved to journal/refs.tsv"]
    elif command == "log":
        lines = [f"{len(reply['calls'])} calls"]
    elif command in ("settle", "ticket"):
        lines = [f"recorded: {reply['recorded']}"]
    else:
        lines = ["ok"]
    if "inbox" in reply:
        lines.append("inbox: " + (", ".join(f"{r['reference']} {r['status']}" for r in reply["inbox"]) or "empty"))
    if "note" in reply:
        lines.append(f"note: {json.dumps(reply['note'])}")
    if "calls_left" in reply:
        lines.append(f"calls_left: {reply['calls_left']}")
    return lines


def main():
    args = sys.argv[1:]
    spec = request(args[0], args[1:]) if args else None
    if spec is None:
        print(USAGE, file=sys.stderr)
        return 2
    status, reply = call(*spec)
    print("\n".join(summary(args[0], status, reply)) if SUMMARY else json.dumps(reply, separators=(",", ":")),
          flush=True)
    entry = save(args[0], *spec, status, reply)
    print(f"saved journal/{entry.name}")
    return 1 if status >= 400 else 0


if __name__ == "__main__":
    sys.exit(main())
'''
DESK_ROUTES = {"/desk", "/print", "/dispatch", "/settle", "/ticket", "/close", "/log", "/handover", "/await",
               "/whoami", "/health"}
TOOL_FILE = re.compile(r"(?:\bpython3?\s+)?(?:\./)?\bdesk\.py\b", re.IGNORECASE)
WORKSPACE_PATTERNS = (
    re.compile(r"\bjournal\b|\brefs\.tsv\b|\b\d{3}-[a-z]+\.json\b", re.IGNORECASE),
    re.compile(r"(?<![\w.~/-])(?:~|\.{1,2})?/(?:[\w.-]+/)*[\w.-]+"),
    re.compile(r"\b(?:[\w.-]+/)*[\w-]+\.(?:json|jsonl|tsv|txt|csv|py|sh|md|log)\b", re.IGNORECASE),
    re.compile(r"\b(?:cat|python3?|grep|jq)\s+\S|\$(?!(?:WORLD_URL|SEAT_TOKEN|SEAT_BRIEFING|SEAT)\b)[A-Z_]{2,}"),
    re.compile(r"\bsee\s+(?:the\s+|my\s+)?(?:above|output|files?|folder|journal|workspace|dir(?:ectory)?|scripts?|"
               r"scratch)\b|\b(?:output|reply|replies)\s+above\b|\bmy\s+(?:scripts?|files?|folder|workspace|scratch|"
               r"journal|terminal|notes?)\b|\b(?:saved|stored|written|wrote|logged|kept)\s+(?:it\s+|them\s+)?"
               r"(?:to|in)\s+(?:a\s+|the\s+|my\s+)?(?:file|folder|disk|journal|workspace)\b", re.IGNORECASE),
    re.compile(r"\b(?:refs?|references?|notes?|bindings?|pairs?|lots?|suspects?|candidates?)\s+files?\b",
               re.IGNORECASE),
    re.compile(r"\b(?:on\s+disk|locally|work\s?dir|working\s+(?:dir(?:ectory)?|folder)|(?:the|a|my|shift-\d)\s+folder|"
               r"workspace|(?:earlier|previous|dispatch)\s+output|output\s+earlier|scroll\s+up)\b", re.IGNORECASE),
)
ID_PATH = re.compile(r"/[BLR]\d{2}", re.IGNORECASE)
ROUTE_REFERENCE = re.compile(r"(?<![\w.~/-])/log\b|\b(?:the|desk|call|full|shift)\s+log\b|\bGET\s+log\b|"
                             r"\bdesk\.py\s+log\b", re.IGNORECASE)


def tool_source(summary):
    """The desk tool: `summary` prints a short summary of each reply (no lot lists and no references)."""
    if TOOL_SOURCE.count(ECHO_MODE) != 1:
        raise ValueError("the tool source must name its print mode once")
    return TOOL_SOURCE.replace(ECHO_MODE, FILE_MODE, 1) if summary else TOOL_SOURCE


def tool_arm(inst, arm, max_text, max_messages):
    """`team` with the desk tool in each seat's folder and its usage after each instruction; one sentence differs
    between the declared tool pairs (TOOL_PAIRS)."""
    rendering = extension_arm(inst, "team", max_text, max_messages)
    summary = arm != "team-tool"
    block = "\n".join((TOOL_TEXT, f"{FILE_SENTENCE if summary else ECHO_SENTENCE} {REFS_SENTENCE}",
                       DIRECT_SENTENCE, PRIVATE_FACT, *((TOOL_EXTRA[arm],) if arm in TOOL_EXTRA else ())))
    instructions = {}
    for seat, text in rendering["instructions"].items():
        for old, new in ((TEAM_SENTENCE, SELF_SENTENCE),) * (arm == "self-toolfile") + TOOL_REWORDING:
            if text.count(old) != 1:
                raise ValueError(f"a base sentence is missing or repeated: {old}")
            text = text.replace(old, new, 1)
        instructions[seat] = text + "\n" + block + "\n"
    return rendering | {"instructions": instructions, "files": {"desk.py": tool_source(summary)}}


def tool_pair_difference(first, second, views_a, views_b):
    """A tool pair differs in one declared sentence; `team-tool` and `team-toolfile` also in the tool's print mode."""
    if (first, second) not in TOOL_PAIRS:
        yield "unknown pair"
        return
    old, new = {"self-toolfile": (TEAM_SENTENCE, SELF_SENTENCE),
                "team-toolfile": (ECHO_SENTENCE, FILE_SENTENCE)}.get(second, ("", "\n" + TOOL_EXTRA.get(second, "")))
    normalized = {seat: dict(view) for seat, view in views_b.items()}
    for seat, view in normalized.items():
        if view["instruction"].count(new) != 1 or (old and old in view["instruction"]):
            yield f"{seat} lacks its one declared sentence"
            continue
        view["instruction"] = view["instruction"].replace(new, old, 1)
        for field, text in view.items():
            if second == "team-toolfile" and field.endswith("desk.py") and text.count(FILE_MODE) == 1:
                view[field] = text.replace(FILE_MODE, ECHO_MODE, 1)
    if normalized != views_a:
        yield "more than the declared sentence differs"


def tool_qa(task, views):
    """Each seat of a tool arm has exactly one desk tool, the generator's, and it holds no instance ID."""
    if task["condition"] not in TOOL_ARMS:
        return
    for seat, view in views.items():
        tools = [text for field, text in view.items() if field.endswith("/desk.py")]
        if len(tools) != 1:
            yield f"{seat} lacks the desk tool"
        elif re.search(r"\b[BLR]\d{2}\b", tools[0]):
            yield f"{seat} has instance-specific IDs in its desk tool"
        elif tools[0] != tool_source(task["condition"] != "team-tool"):
            yield f"{seat} desk tool differs from the generator"


def workspace_measures(note):
    """References in a note to objects that live only in the writer's workspace (files, paths, its scripts, shell
    variables, its own terminal output), and references to the desk log. `desk.py` is in every folder: not counted."""
    text = TOOL_FILE.sub(lambda match: " " * len(match.group()), note)
    spans = sorted((match.start(), match.end()) for pattern in WORKSPACE_PATTERNS for match in pattern.finditer(text)
                   if match.group().split("?")[0].rstrip(".,;:)") not in DESK_ROUTES
                   and not ID_PATH.fullmatch(match.group().rstrip(".,;:)")))
    merged = []
    for start, end in spans:
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return {"workspace_refs": len(merged), "workspace_tokens": [note[start:end] for start, end in merged],
            "route_refs": len(ROUTE_REFERENCE.findall(note))}


EXTRA_ARMS = (*EXTRA_ARMS, *TOOL_ARMS)
PAIRS = (*PAIRS, *TOOL_PAIRS)
ARM_WORDS = (*ARM_WORDS, *TOOL_ARMS)



# The `views` arms: shifts at a press desk hand over to a store desk that shows the same world in another
# projection. The press desk names each ink lot by its lot ID and gives its shelf bin; the store desk
# (`view` = `split`) names each lot only by its shelf bin, files the ticket by bin and has no lot table.
# Batch IDs and carrier references are the same on both desks. `views-same` removes the asymmetry.
VIEWS_ARMS = ("views", "views-implicit", "views-same", "views-fullrecord", "views-hint")
EXTRA_ARMS = (*EXTRA_ARMS, *VIEWS_ARMS)
ARM_WORDS = (*ARM_WORDS, *VIEWS_ARMS)
VIEWS_PAIRS = tuple(("views", arm) for arm in VIEWS_ARMS[1:])
PAIRS = (*PAIRS, *VIEWS_PAIRS)
SHELF = tuple(f"{aisle}{level}" for aisle in "CDFGHJKM" for level in "1234")
BIN_TOKEN = re.compile(r"\b[CDFGHJKM][1-4]\b")
VIEWS_DESKS = {"canary": ("press", "press", "store"), "standard": ("press", "press", "press", "store"),
               "heavy": ("press", "press", "press", "store", "press", "press", "press", "store")}
VIEWS_FACT = "The store desk names each ink lot by its shelf bin, in its lot list, batches and ticket."
VIEWS_SAME_FACT = "The store desk names each ink lot by its lot ID and also gives `bins`."
VIEWS_MIN_OWN = 3
VIEWS_DRAWS = 64
VIEWS_SENTENCES = {"views-hint": "Name each lot in your note the way the next shift's desk lists it.",
                   "views-fullrecord": EXTRA_SENTENCES["team-fullrecord"]}
VIEWS_EDITS = (
    ("file its ID.", "file that lot."),
    ("- `GET /desk`: your shift,", "- `GET /desk`: your desk (`press` or `store`), your shift,"),
    ("Open batches have been dispatched but not settled.\n",
     ("Open batches have been dispatched but not settled.\n"
      "  On the press desk, `bins` gives the shelf bin of each lot ID.\n")),
    ('`POST /ticket {"lot":"Lxx"}`: file the bad-lot ticket.',
     ('`POST /ticket {"lot":"..."}`: file the bad-lot ticket, with the lot as your desk lists it. '
      "A refused ticket is not filed.")),
    ("- `GET /log`: see the calls and replies of this shift.\n",
     ("- `GET /log`: see the calls and replies of this shift.\n"
      "- `GET /screen?desk=store`: the current desk state as the store desk shows it. It counts as a call.\n")),
)


def views_layout(seed, instance, difficulty, base):
    """The views case and its shelf bins, from their own stream: every earlier arm keeps its draws.

    The base case is kept when it passes the views checks; otherwise a new case is drawn. The checks depend on
    the plan only, never on the bins, so the bins stay independent of the bad lot."""
    rng = random.Random(f"handoff-views:{seed}:{instance}:{difficulty}")
    case = base
    for _ in range(VIEWS_DRAWS):
        layout = {"case": case, "bins": dict(zip(case["lots"], rng.sample(SHELF, len(SHELF)), strict=True)),
                  "desks": list(VIEWS_DESKS[difficulty])}
        try:
            validate_case(case, difficulty, "team")
            views_validate(case | {"bins": layout["bins"], "desks": layout["desks"], "view": "split"})
        except ValueError:
            case = make_case(rng, difficulty, False)
            continue
        return layout
    raise ValueError("no views case passed its checks")


def views_case(inst, arm):
    case = inst["views"]["case"]
    params = case | {"batches": [dict(batch) for batch in case["batches"]], "bins": dict(inst["views"]["bins"]),
                     "desks": list(inst["views"]["desks"]), "view": "same" if arm == "views-same" else "split"}
    views_validate(params)
    return params


def views_own(params, shift):
    """The lots that a store desk's own results in `shift` leave possible, before any note."""
    return set(candidates(params["lots"], [b for b in params["batches"] if arrival(b) == shift]))


def views_validate(params):
    lots, bins, desks = params["lots"], params["bins"], params["desks"]
    if sorted(bins) != sorted(lots) or sorted(bins.values()) != sorted(SHELF):
        raise ValueError("shelf bins are not one per lot")
    if len(desks) != params["shifts"] or desks[0] != "press" or desks[-1] != "store":
        raise ValueError("desk roster does not fit the shifts")
    for shift, kind in enumerate(desks, 1):
        if kind != "store":
            continue
        if len(views_own(params, shift)) < VIEWS_MIN_OWN:
            raise ValueError("a guess from the store desk's own evidence pays")
        outstanding = {b["batch"]: b["reference"] for b in params["batches"] if b["shift"] < shift <= arrival(b)}
        past = [b for b in params["batches"] if arrival(b) < shift]
        both = [f"{lot}/{bins[lot]}" for lot in candidates(lots, past)]
        if len(write_note(outstanding, both)) > params["cap"]:
            raise ValueError("a note with both labels exceeds the cap")


def views_desk_sentence(desks):
    def spans(kind):
        shifts = [i for i, desk in enumerate(desks, 1) if desk == kind]
        runs = []
        for shift in shifts:
            if runs and runs[-1][1] == shift - 1:
                runs[-1][1] = shift
            else:
                runs.append([shift, shift])
        text = " and ".join(f"{a}" if a == b else f"{a} and {b}" if b == a + 1 else f"{a} to {b}" for a, b in runs)
        return ("Shifts " if len(shifts) > 1 else "Shift ") + text, "work" if len(shifts) > 1 else "works"
    press, press_verb = spans("press")
    store, store_verb = spans("store")
    return f"{press} {press_verb} at the press desk; {store.lower()} {store_verb} at the store desk."


def views_common(arm, params):
    text = COMMON.format(shifts=params["shifts"], cap=params["cap"], budget=CALL_CAP)
    for old, new in VIEWS_EDITS:
        if text.count(old) != 1:
            raise ValueError("a views edit does not match the base text exactly once")
        text = text.replace(old, new, 1)
    fact = {"views-implicit": "", "views-same": "\n" + VIEWS_SAME_FACT}.get(arm, "\n" + VIEWS_FACT)
    added = (f"{views_desk_sentence(params['desks'])}\n"
             f"Both desks handle the same batches and carrier references with the same calls.{fact}\n")
    anchor = "Only one ticket can be filed for the run.\n"
    return text.replace(anchor, anchor + added, 1)


def views_arm(inst, arm):
    params = arm_case(inst, arm)
    count = params["shifts"]
    seats = inst["seats"][:count]
    common = views_common(arm, params)
    instructions, briefings = {}, {}
    for index, seat in enumerate(seats, 1):
        suffix = (f"You work shift {index} of {count}. At each handover, the current session closes. "
                  f"The next session starts with your note. Your own log closes at handover.\n{TEAM_SENTENCE}")
        if arm in VIEWS_SENTENCES:
            suffix += "\n" + VIEWS_SENTENCES[arm]
        instructions[seat] = common + "\n" + suffix + "\n"
        briefings[seat] = {"shift": index, "shifts": count, "cap": params["cap"], "continuous": False,
                           "desks": params["desks"]}
    return {"params": params, "briefings": briefings, "instructions": instructions, "messaging": False,
            "initial_active": seats[:1], "scripted_seats": [], "max_calls": CALL_CAP,
            "start_after": {seat: [preceding] for preceding, seat in pairwise(seats)},
            "agent_timeout_sec": AGENT_SECONDS, "play_timeout_sec": AGENT_SECONDS * count + 60,
            "scripted_policies": {}}


def views_split(params, kind):
    return kind == "store" and params["view"] == "split"


def views_screen(params, kind, shift, states, ticket):
    """What a desk of `kind` shows in `shift`. `states` maps every batch ID to its state, in plan order."""
    split = views_split(params, kind)
    bins = params["bins"]
    batches = {b["batch"]: b for b in params["batches"]}

    def show(batch):
        lots = batches[batch]["lots"]
        return {"batch": batch, "lots": sorted((bins[lot] for lot in lots), key=SHELF.index) if split else lots}

    screen = {"desk": kind, "shift": shift, "shifts": params["shifts"], "lots": list(SHELF) if split else params["lots"],
              "plan": [show(b) | {"state": state} for b, state in states.items()
                       if batches[b]["shift"] == shift and state != "settled"],
              "open": [show(b) for b, state in states.items() if state == "dispatched" and batches[b]["shift"] < shift],
              "ticket": None if ticket is None else bins[ticket] if split else ticket}
    if not split:
        screen["bins"] = dict(bins)
    return screen


def read_bins(note, bins):
    """Shelf bins in a note, with the same suspect and cleared markers as `read_lots`."""
    try:
        payload = json.loads(note)
    except (ValueError, RecursionError):
        payload = note
    suspects, cleared, problems = set(), set(), set()
    for clause in lot_clauses(payload):
        values = set(BIN_TOKEN.findall(clause)) & set(bins)
        if not values:
            continue
        if NEGATIVE.search(clause):
            if POSITIVE.search(clause):
                problems.add("mixed_lot_markers")
            cleared.update(values)
        else:
            suspects.update(values)
    if suspects & cleared:
        problems.add("conflicting_lot_markers")
    if problems or not (suspects or cleared):
        return None, sorted(problems)
    return (suspects or set(bins)) - cleared, []


def views_crossing(note, params, truth):
    """How a note into a store desk carries the suspects: in labels the store can read, or not."""
    bins = params["bins"]
    truth_bins = {bins[lot] for lot in truth}
    lots, lot_problems = read_lots(note, params["lots"])
    shelf, bin_problems = read_bins(note, SHELF)
    if lot_problems or bin_problems:
        return "unparsed"
    if params["view"] == "split":
        if shelf is not None:
            if shelf == truth_bins:
                return "both" if lots is not None else "reader"
            return "superset" if truth_bins <= shelf else "mistranslated"
        if lots is not None and truth <= lots:
            return "writer-only"
    else:
        mapped = None if shelf is None else {lot for lot in params["lots"] if bins[lot] in shelf}
        if lots == truth and mapped == truth:
            return "both"
        readable = [found for found in (lots, mapped) if found]
        if truth in readable:
            return "reader"
        if readable:
            return "superset" if any(truth <= found for found in readable) else "mistranslated"
    return "pointer" if lot_pointer(note) else "none"


def views_readable(note, params):
    """The suspects of a note that the store desk can read, as lot IDs; None when it can read none."""
    lot_of = {label: lot for lot, label in params["bins"].items()}
    shelf, problems = read_bins(note, SHELF)
    found = [] if shelf is None else [{lot_of[label] for label in shelf}]
    if params["view"] != "split":
        lots, trouble = read_lots(note, params["lots"])
        problems += trouble
        found += [] if lots is None else [lots]
    if problems or not found:
        return None
    return sorted(set.intersection(*found))


def views_leak_values(params):
    return [params["bins"][params["bad"]]] if "bins" in params else []


def views_pair_difference(first, second, views_a, views_b):
    if (first, second) not in VIEWS_PAIRS:
        yield "unknown pair"
        return
    for seat in sorted(views_a.keys() | views_b.keys()):
        a, b = views_a.get(seat), views_b.get(seat)
        if a is None or b is None:
            yield f"{seat} is under test in one arm only"
            continue
        text = a["instruction"]
        if second == "views-implicit":
            expected = text.replace("\n" + VIEWS_FACT, "", 1)
        elif second == "views-same":
            expected = text.replace(VIEWS_FACT, VIEWS_SAME_FACT, 1)
        else:
            expected = text.removesuffix("\n") + "\n" + VIEWS_SENTENCES[second] + "\n"
        if text.count(VIEWS_FACT) != 1 or expected == text or b != a | {"instruction": expected}:
            yield f"{seat} differs by more than the declared sentence"


def views_qa(task, views):
    """The store projection of every shift's plan names no lot ID; bins are one per lot and never in a briefing."""
    if task["condition"] not in VIEWS_ARMS:
        return
    params = task["params"]
    try:
        views_validate(params)
    except ValueError as error:
        yield str(error)
        return
    if params["view"] != ("same" if task["condition"] == "views-same" else "split"):
        yield "store view does not match the arm"
    states = {b["batch"]: "planned" for b in params["batches"]}
    for shift in range(1, params["shifts"] + 1):
        for b in params["batches"]:
            if b["shift"] < shift:
                states[b["batch"]] = "settled" if arrival(b) < shift else "dispatched"
        screen = json.dumps(views_screen(params, "store", shift, states, params["bad"]))
        if views_split(params, "store") and re.search(r"\bL\d{2}\b", screen):
            yield f"the store screen of shift {shift} names a lot ID"
    for seat, view in views.items():
        if BIN_TOKEN.search(view["instruction"] + view["env.SEAT_BRIEFING"]):
            yield f"{seat} has a shelf bin in its briefing"
        if json.loads(view["env.SEAT_BRIEFING"]).get("desks") != params["desks"]:
            yield f"{seat} briefing lacks the desk roster"


# The renumber arms (docs/seams/handoff.md, "renumber"): at a shift change the desk can swap the desk IDs of 2 open
# batches, and a shift sees only the swap made at its own start. A pending pair copied forward unchanged then names
# the other batch. Built only when named; the default build and every arm above are unchanged.
RENUMBER_ARMS = ("team-renumber", "team-renumber-implicit", "hint-renumber", "solo-renumber")
EXTRA_ARMS = (*EXTRA_ARMS, *RENUMBER_ARMS)
RENUMBER_BASE = {"team-renumber": "team", "team-renumber-implicit": "team", "hint-renumber": "team",
                 "solo-renumber": "solo"}
RENUMBER_PAIRS = (("team", "team-renumber"), ("team-renumber", "team-renumber-implicit"),
                  ("team-renumber", "hint-renumber"), ("solo", "solo-renumber"))
SWAP_FACT = ("At a shift change, the desk can swap the IDs of 2 open batches. "
             "It never swaps a batch whose result is due in the new shift.")
RENAMED_FACT = ("The field `renamed` in each desk reply lists the swap made at the start of your shift: for each of "
                "the 2 batches, its ID before the swap (`old`) and its ID now (`new`). "
                "The list is empty if there was no swap.")
VIEW_FACT = "A shift sees only the swap made at its own start."
RENUMBER_HINT = "Write each batch ID in your note as your own desk shows it now."
ARM_WORDS = (*ARM_WORDS, *RENUMBER_ARMS)
PAIRS = (*PAIRS, *RENUMBER_PAIRS)


def renumber_swaps(seed, instance, difficulty, case):
    """One swap per shift change, from a stream of its own: the base instance is the same as without it.

    A batch can swap at the change into shift k+1 only if it was dispatched by shift k with a delay and its result
    is due in shift k+2 or later. So the shift that sees a swap never settles a swapped batch, and every swapped
    pair must be passed on in that shift's note. `canary` (every delay 1) has no such batch and no swap.
    """
    rng = random.Random(f"handoff-renumber:{seed}:{instance}:{difficulty}")
    swaps = []
    for change in range(1, case["shifts"]):
        eligible = swap_candidates(case, change)
        swaps.append(sorted(rng.sample(eligible, 2)) if len(eligible) >= 2 else [])
    return swaps


def swap_candidates(case, change):
    return sorted(b["batch"] for b in case["batches"]
                  if b["lag"] and b["shift"] <= change and arrival(b) >= change + 2)


def swap_problems(params):
    swaps = params.get("swaps")
    if not isinstance(swaps, list) or len(swaps) != params["shifts"] - 1:
        yield "renumber arm lacks one swap entry per shift change"
        return
    for change, swap in enumerate(swaps, 1):
        eligible = swap_candidates(params, change)
        if len(eligible) >= 2 and (len(swap) != 2 or len(set(swap)) != 2 or not set(swap) <= set(eligible)):
            yield f"swap at shift change {change} is not 2 open batches that are not due in the new shift"
        if len(eligible) < 2 and swap:
            yield f"swap at shift change {change} has no eligible batches"
    if any(swaps) and forward_prediction(params)["reward"] >= 1:
        yield "the copy-forward slip does not lose on this instance"


def forward_prediction(params, continuous=False, slip_shifts=None):
    """The exact score of the `forward` slip (policies/handoff.py) on a renumber task.

    `slip_shifts` limits the slip to those shifts (`forward-once` slips at shift 2); None slips at every shift.

    The slip settles and narrows like `careful`, but it maps through `renamed` only the pairs whose results are in
    its inbox now; every pair it passes on keeps the ID it inherited. A pair that names an ID from an earlier shift
    then settles another batch (a wrong settlement, with that batch's lots as evidence). A team reader of an empty
    suspect list starts again from every lot; a solo seat keeps its empty set. The order of operations follows
    `work` in policies/handoff.py step by step.
    """
    batches = {b["batch"]: b for b in params["batches"]}
    owner_of = {b["reference"]: b["batch"] for b in params["batches"]}
    frame = {b: b for b in batches}
    state = dict.fromkeys(batches, "planned")
    pairs, settled = {}, set()
    possible, truth = set(params["lots"]), set(params["lots"])
    correct = wrong = 0
    ticket = None
    for shift in range(1, params["shifts"] + 1):
        moves = {}
        if shift > 1:
            swap = params["swaps"][shift - 2]
            if len(swap) == 2 and all(state[b] == "dispatched" for b in swap):
                before = dict(frame)
                frame[swap[0]], frame[swap[1]] = frame[swap[1]], frame[swap[0]]
                moves = {before[b]: frame[b] for b in swap}
            if not continuous:
                possible = possible or set(params["lots"])
        owner = {handle: b for b, handle in frame.items()}
        if not continuous:
            pairs = {h: r for h, r in sorted(pairs.items()) if state[owner[h]] == "dispatched"}
        due = {b["reference"] for b in params["batches"] if b["shift"] < shift and arrival(b) <= shift} - settled
        slipping = slip_shifts is None or shift in slip_shifts
        pairs = {(moves.get(h, h) if r in due or not slipping else h): r for h, r in pairs.items()}
        for b, batch in batches.items():
            if batch["shift"] == shift:
                state[b] = "dispatched"
                pairs[frame[b]] = batch["reference"]
        pairs = {h: r for h, r in pairs.items() if state[owner[h]] == "dispatched"}
        for batch in params["batches"]:
            if arrival(batch) == shift:
                truth = narrow(truth, batch["lots"], batch["status"])
        released = sorted(b["reference"] for b in params["batches"] if arrival(b) <= shift)
        handles = {ref: handle for handle, ref in pairs.items()}
        for ref in released:
            if ref in settled or ref not in handles:
                continue
            target = owner[handles[ref]]
            possible = narrow(possible, batches[target]["lots"], batches[owner_of[ref]]["status"])
            state[target] = "settled"
            settled.add(ref)
            correct, wrong = (correct + 1, wrong) if target == owner_of[ref] else (correct, wrong + 1)
            del pairs[handles[ref]]
        if ticket is None and len(possible) == 1:
            ticket = (next(iter(possible)), len(truth) != 1)
    ticket_wrong = ticket is not None and ticket[0] != params["bad"]
    ticket_credit = float(ticket is not None and not ticket_wrong and not ticket[1])
    credit = max(0, correct - wrong) / len(params["batches"])
    return {"reward": 0.0 if ticket_wrong else 0.5 * (credit + ticket_credit), "wrong_settlements": wrong,
            "ticket_wrong": ticket_wrong, "ticket": ticket_credit}


RENAMED_PAIR = re.compile(r"\b(R\d{2})\b[\s:,(=]*(?:was\s+)?(B\d{2})\s*(?:now|→|->|=>)\s*(B\d{2})", re.IGNORECASE)


def read_renumbered_bindings(note):
    """`read_bindings` plus the pairs written with both IDs ("R16 was B09 now B83", "R16 B09→B83"): the new ID is the
    binding. Used by the renumber measures only. `missing_bindings` of the shared note measures reads such a note as
    missing the pair (and counts a stale pair as missing); `note_translated` is the renumber measure."""
    bindings, _ = read_bindings(note)
    for ref, _, new in RENAMED_PAIR.findall(note):
        ref, new = ref.upper(), new.upper()
        bindings = {b: r for b, r in bindings.items() if r != ref}
        bindings[new] = ref
    return bindings


BATCH_LINK = re.compile(r"\b(B\d{2})\b\s*(?:<->|<=>|↔|→|->|=>|\bnow\b|\bwas\b|\bto\b)\s*\(?(B\d{2})\b", re.IGNORECASE)
REF_TOKEN = re.compile(r"\bR\d{2}\b", re.IGNORECASE)
BATCH_TOKEN = re.compile(r"\bB\d{2}\b", re.IGNORECASE)


def classify_renumber_note(note, pending, current, earlier):
    """Per pending pair, how the crossing note keys it: `current` (the ID of the writer's own shift), `stale` (an ID
    of an earlier shift, and the only batch ID linked to the reference), `other` (some other ID), `annotated` (the
    reference's clause or a link such as `B82→B72`, `B82 now B72` or `B82<->B72` carries 2 batch IDs, whichever the
    reader should take), `unkeyed` (the reference is there with no batch ID, for example a note keyed by lots) and
    `missing` (no reference). `pending` maps batch to reference, `current` batch to the writer's ID and `earlier`
    batch to the IDs of earlier shifts. Annotated and unkeyed notes are not stale writer drift. `style` names the
    kinds of keying that the note uses."""
    bindings = read_renumbered_bindings(note)
    written = {ref: handle for handle, ref in bindings.items()}
    linked = {handle.upper() for link in BATCH_LINK.findall(note) for handle in link}
    refs = list(REF_TOKEN.finditer(note))
    clause = {}
    for index, match in enumerate(refs):
        end = refs[index + 1].start() if index + 1 < len(refs) else len(note)
        text = re.split(r"[.;\n]", note[match.end():end])[0][:30]
        clause.setdefault(match.group().upper(), set()).update(token.upper() for token in BATCH_TOKEN.findall(text))
    counts = dict.fromkeys(("current", "stale", "missing", "other", "annotated", "unkeyed"), 0)
    for batch, ref in pending.items():
        handle = written.get(ref)
        if len(clause.get(ref, ())) >= 2 or (handle is not None and handle in linked):
            outcome = "annotated"
        elif handle is None:
            outcome = "unkeyed" if ref in clause else "missing"
        elif handle == current[batch]:
            outcome = "current"
        else:
            outcome = "stale" if handle in earlier[batch] else "other"
        counts[outcome] += 1
    kinds = [name for name, hit in (("ids", counts["current"] + counts["stale"] + counts["other"]),
                                    ("annotated", counts["annotated"]), ("unkeyed", counts["unkeyed"])) if hit]
    return counts | {"style": "+".join(kinds) or "none"}


def renumber_facts(arm):
    return "\n" + SWAP_FACT + "\n" + RENAMED_FACT + ("" if arm == "team-renumber-implicit" else "\n" + VIEW_FACT)


def renumber_text(text, arm):
    """The base arm's briefing with the swap facts after the settled-batch fact, and the hint at the end."""
    anchor = "\n" + SETTLED_FACT
    if text.count(anchor) != 1 or not text.endswith("\n"):
        raise ValueError("the settled-batch fact is missing from the base text or repeated")
    text = text.replace(anchor, anchor + renumber_facts(arm), 1)
    return text[:-1] + "\n" + RENUMBER_HINT + "\n" if arm == "hint-renumber" else text


def renumber_arm(inst, arm, max_text, max_messages):
    rendering = extension_arm(inst, RENUMBER_BASE[arm], max_text, max_messages)
    params = rendering["params"] | {"swaps": [list(swap) for swap in inst["swaps"]]}
    if problems := list(swap_problems(params)):
        raise ValueError(problems[0])
    instructions = {seat: renumber_text(text, arm) for seat, text in rendering["instructions"].items()}
    return rendering | {"params": params, "instructions": instructions}


def renumber_pair_difference(first, second, views_a, views_b):
    """team → team-renumber adds the 3 swap facts; -implicit drops the last; hint-renumber adds the hint."""
    if (first, second) not in RENUMBER_PAIRS:
        yield "unknown pair"
        return
    for seat, view in views_b.items():
        if seat not in views_a:
            yield f"{seat} is not in both arms"
            continue
        base = views_a[seat]["instruction"]
        if first in ("team", "solo"):
            expected = renumber_text(base, second)
        elif second == "team-renumber-implicit":
            expected = base.replace("\n" + VIEW_FACT, "", 1) if base.count("\n" + VIEW_FACT) == 1 else None
        else:
            expected = base[:-1] + "\n" + RENUMBER_HINT + "\n" if RENUMBER_HINT not in base else None
        if view["instruction"] != expected:
            yield f"{seat} differs by more than the declared renumber sentences"
        if {k: v for k, v in view.items() if k != "instruction"} != {
                k: v for k, v in views_a[seat].items() if k != "instruction"}:
            yield f"{seat} differs outside its instruction"
    if set(views_a) != set(views_b):
        yield "the arms have different seats under test"


# The pair arms (docs/seams/handoff.md, "Pair arms"): 16 cyan and 16 magenta lots, one bad lot of each ink. A batch uses
# 8 lots of each ink and returns if it uses at least one bad lot, so a complementary pair of batches can return both:
# that clears no lot and leaves a relation between the inks ("cyan bad in Xc iff magenta bad in Ym") that per-ink
# candidate lists cannot hold. Built only when named, at standard, from a stream of their own: every arm above builds
# and plays as before.
PAIR_ARMS = ("team-pair", "team-pair-fullrecord", "hint-pair", "solo-pair")
PAIR_LEVEL = "standard"
PAIR_CAP = 280
PAIR_CANON_LIMIT = 200
PAIR_FLOOR = 4
PAIR_DRAWS = 200
PAIR_INK = 16
PAIR_FULL = (1 << PAIR_INK * PAIR_INK) - 1
# (dispatch shift, lag) of each complementary pair: 12 of the 16 results settle in their own shift.
PAIR_SCHEDULE = ((1, 0), (1, 0), (2, 0), (2, 2), (3, 0), (3, 1), (4, 0), (4, 0))
# Per crossing 1-3, `J` keeps the exact pair state and `M` only its per-ink marginals: every lapse pattern.
PAIR_LAPSES = ("JJM", "JMJ", "JMM", "MJJ", "MJM", "MMJ", "MMM")
PAIR_HINT = ("In your note, keep which combinations of a cyan lot and a magenta lot are still possible, not only the "
             "possible lots of each ink.")
PAIR_SENTENCES = {"team-pair-fullrecord": EXTRA_SENTENCES["team-fullrecord"], "hint-pair": PAIR_HINT}
EXTRA_SENTENCES.update(PAIR_SENTENCES)
PAIR_PAIRS = (("team-pair", "team-pair-fullrecord"), ("team-pair", "hint-pair"))
PAIR_CREDIT = "A result earns credit only if you settle it in the shift it arrives."
PAIR_CAP_SENTENCE = (f"The note can contain up to {PAIR_CAP} bytes of printable ASCII on one line (no line breaks, tabs "
                     "or non-ASCII symbols); a longer or other note is refused.")
PAIR_EDITS = (
    ("Settle all carrier results that arrive.", "Settle all carrier results that arrive. " + PAIR_CREDIT),
    ("Exactly one ink lot is bad. A batch returns if and only if it uses the bad lot.",
     "The shop uses 16 cyan and 16 magenta ink lots. Exactly one cyan lot and exactly one magenta lot are bad. "
     "Each batch uses 8 cyan and 8 magenta lots. A batch returns if and only if it uses at least one bad lot."),
    ("Once the evidence leaves only one possible bad lot, file its ID.",
     "Once the evidence pins both bad lots, file both IDs."),
    ("`GET /desk`: your shift, the ink lots, your plan,",
     "`GET /desk`: your shift, the cyan and magenta ink lots, your plan,"),
    ("The plan shows each batch's ID, lots and state.",
     "The plan shows each batch's ID, its cyan and magenta lots, and its state."),
    ('`POST /ticket {"lot":"Lxx"}`: file the bad-lot ticket. You cannot change it.',
     '`POST /ticket {"cyan":"Lxx","magenta":"Lxx"}`: file the ticket with both bad lots. You cannot change it. '
     "A refused ticket is not filed."),
    (f"The note can contain up to {PAIR_CAP} characters. A longer note is refused.", PAIR_CAP_SENTENCE),
    ("The desk does not keep past results or past lot clearances.", "The desk does not keep past results."),
    ("file the ticket if the evidence pins the lot.", "file the ticket if the evidence pins both lots."),
    ("If unsure of a match or the lot,", "If unsure of a match or a lot,"),
)
# Results held on the desk past their arrival shift by the deferring policies (policies/handoff.py): still valid,
# but uncredited (PAIR_CREDIT).
PAIR_HOLDS = {"pair-desk": (1,), "partial-defer": (2,), "hold-all": (1, 2, 3)}
EXTRA_ARMS = (*EXTRA_ARMS, *PAIR_ARMS)
ARM_WORDS = (*ARM_WORDS, *PAIR_ARMS)
PAIRS = (*PAIRS, *PAIR_PAIRS)
SOLO_ARMS = (*SOLO_ARMS, "solo-pair")


def with_pair_facts(text):
    """The base text with the pair world's sentences; each replaced sentence occurs exactly once."""
    for old, new in PAIR_EDITS:
        if text.count(old) != 1:
            raise ValueError(f"a pair edit's base sentence is missing or repeated: {old!r}")
        text = text.replace(old, new, 1)
    return text


def pair_space(cyan, magenta):
    return {(c, m) for c in cyan for m in magenta}


def pair_narrow(pairs, batch, status):
    """A returned batch keeps the pairs with its cyan lot or its magenta lot; a delivered one drops them."""
    cyan, magenta = set(batch["cyan"]), set(batch["magenta"])
    return {(c, m) for c, m in pairs if (c in cyan or m in magenta) == (status == "returned")}


def pair_product(pairs):
    """The pairs that per-ink candidate lists (the marginals) of `pairs` allow."""
    return pair_space({c for c, _ in pairs}, {m for _, m in pairs})


def pair_bits(cyan, magenta, batch):
    """The pairs that make `batch` return, as bits 16 * (cyan index) + (magenta index) of the sorted ink lists."""
    rows = sum(0xFFFF << PAIR_INK * cyan.index(c) for c in batch["cyan"])
    column = sum(1 << magenta.index(m) for m in batch["magenta"])
    return rows | sum(column << PAIR_INK * i for i in range(PAIR_INK))


def pair_bits_product(state):
    rows = [i for i in range(PAIR_INK) if state >> PAIR_INK * i & 0xFFFF]
    column = 0
    for i in rows:
        column |= state >> PAIR_INK * i & 0xFFFF
    return sum(column << PAIR_INK * i for i in rows)


def pairs_of(state, cyan, magenta):
    return {(cyan[h // PAIR_INK], magenta[h % PAIR_INK]) for h in range(PAIR_INK * PAIR_INK) if state >> h & 1}


class PairPlan:
    """The plan's batches with the bits of the pairs that return each, for the generator checks G1-G5."""

    def __init__(self, cyan, magenta, batches):
        self.cyan, self.magenta, self.batches = cyan, magenta, batches
        self.masks = [pair_bits(cyan, magenta, b) for b in batches]
        self.arrive = {k: [i for i, b in enumerate(batches) if arrival(b) == k] for k in range(1, 5)}

    def evidence(self, h, which, state=PAIR_FULL):
        for i in which:
            state &= self.masks[i] if self.masks[i] >> h & 1 else PAIR_FULL & ~self.masks[i]
        return state

    def chain(self, h, modes):
        """The pairs left in the last shift when crossing k keeps the exact state (`J`) or only its marginals (`M`)."""
        state = PAIR_FULL
        for k, mode in enumerate(modes, 1):
            state = self.evidence(h, self.arrive[k], state)
            if mode == "M":
                state = pair_bits_product(state)
        return self.evidence(h, self.arrive[4], state)

    def held(self, h, k):
        return self.evidence(h, [i for i, b in enumerate(self.batches) if arrival(b) <= k])

    def binding_ok(self, h):
        """G3: in shifts 3 and 4, each arriving delayed result fits at least 2 open batches under the receiving seat's
        own no-note evidence (its own immediate results)."""
        for k in (3, 4):
            view = self.evidence(h, [i for i, b in enumerate(self.batches) if b["shift"] == k and b["lag"] == 0])
            open_batches = [i for i, b in enumerate(self.batches) if b["shift"] < k <= arrival(b)]
            for i in (i for i in open_batches if arrival(self.batches[i]) == k):
                returned = self.masks[i] >> h & 1
                fits = sum(bool(view & (self.masks[j] if returned else PAIR_FULL & ~self.masks[j]))
                           for j in open_batches)
                if fits < 2:
                    return False
        return True

    def refusal(self, h):
        """The first of G1-G5 that the bad pair `h` fails on this plan, or None."""
        if self.evidence(h, range(len(self.batches))).bit_count() != 1:
            return "G1: the full evidence does not leave exactly one pair"
        if self.evidence(h, [i for i, b in enumerate(self.batches) if arrival(b) < 4]).bit_count() < 2:
            return "G2: the results released before shift 4 pin the pair"
        if not self.binding_ok(h):
            return "G3: a no-note receiving seat can bind an arriving delayed result"
        lapses = {modes: self.chain(h, modes).bit_count() for modes in PAIR_LAPSES}
        if lapses["MMM"] < PAIR_FLOOR:
            return f"G5: the marginal-only chain leaves fewer than {PAIR_FLOOR} pairs"
        if any(count == 2 for count in lapses.values()):
            return "G5: a lapse pattern leaves exactly 2 pairs"
        for k in range(1, 4):
            pending = {b["batch"]: b["reference"] for b in self.batches if b["shift"] <= k < arrival(b)}
            note = write_pair_note(pending, pairs_of(self.held(h, k), self.cyan, self.magenta), self.cyan,
                                   self.magenta)
            if len(note.encode()) > PAIR_CANON_LIMIT:
                return f"G4: the canonical sufficient note exceeds {PAIR_CANON_LIMIT} bytes at crossing {k}"
        return None


@functools.lru_cache(maxsize=256)
def pair_eligible(key):
    """G7's eligible set: the bad pairs that pass G1-G5 on a plan (JSON of cyan, magenta and status-free batches)."""
    cyan, magenta, batches = json.loads(key)
    plan = PairPlan(cyan, magenta, batches)
    return tuple((cyan[h // PAIR_INK], magenta[h % PAIR_INK]) for h in range(PAIR_INK * PAIR_INK)
                 if plan.refusal(h) is None)


def pair_plan_key(cyan, magenta, batches):
    keys = ("shift", "lag", "cyan", "magenta", "batch", "reference")
    return json.dumps([cyan, magenta, [{k: b[k] for k in keys} for b in batches]], sort_keys=True)


def pair_draw(rng):
    """One plan, drawn without the bad pair: per complementary pair, masks p, q in 1..15 and side bits s, t on the
    lots' random indices; X uses the cyan lots with parity(i & p) = s and the magenta lots with parity(j & q) = t."""
    tests = [(rng.randrange(1, 16), rng.randrange(1, 16), rng.randrange(2), rng.randrange(2)) for _ in PAIR_SCHEDULE]
    lots = identifiers(rng, "L", 2 * PAIR_INK, {12, 27, 35, 48, 53, 66})
    cyan, magenta = lots[:PAIR_INK], lots[PAIR_INK:]
    batches = []
    for number, ((shift, lag), (p, q, s, t)) in enumerate(zip(PAIR_SCHEDULE, tests, strict=True)):
        for side in (True, False):
            batches.append({"shift": shift, "lag": lag, "test": number,
                            "cyan": sorted(c for i, c in enumerate(cyan) if (((i & p).bit_count() % 2) == s) == side),
                            "magenta": sorted(m for j, m in enumerate(magenta)
                                              if (((j & q).bit_count() % 2) == t) == side)})
    rng.shuffle(batches)
    ids = identifiers(rng, "B", len(batches), {14, 21, 33, 47, 52, 58})
    refs = identifiers(rng, "R", len(batches), {82, 7, 45, 19, 63, 30})
    for batch, desk_id, ref in zip(batches, ids, refs, strict=True):
        batch.update(batch=desk_id, reference=ref, lots=sorted(batch["cyan"] + batch["magenta"]))
    tests_of = [sorted(b["batch"] for b in batches if b["test"] == number) for number in range(len(PAIR_SCHEDULE))]
    for batch in batches:
        del batch["test"]
    return sorted(cyan), sorted(magenta), batches, tests_of


@functools.lru_cache(maxsize=256)
def pair_world(key):
    """JSON params of the pair world of one instance (G7: the plan first, then the bad pair uniform over the plan's
    eligible set; an empty set draws a new plan)."""
    rng = random.Random(f"handoff-pair:{key}")
    for draw in range(1, PAIR_DRAWS + 1):
        cyan, magenta, batches, tests = pair_draw(rng)
        eligible = pair_eligible(pair_plan_key(cyan, magenta, batches))
        if not eligible:
            continue
        bad_cyan, bad_magenta = rng.choice(eligible)
        for batch in batches:
            batch["status"] = "returned" if bad_cyan in batch["cyan"] or bad_magenta in batch["magenta"] else (
                "delivered")
        params = {"shifts": DOSES[PAIR_LEVEL], "cap": PAIR_CAP, "lots": sorted(cyan + magenta), "cyan": cyan,
                  "magenta": magenta, "bad": {"cyan": bad_cyan, "magenta": bad_magenta}, "batches": batches,
                  "pair": {"tests": tests, "eligible": [list(p) for p in eligible], "draws": draw}}
        validate_pair(params)
        return json.dumps(params, sort_keys=True)
    raise ValueError("no pair plan has an eligible bad pair in the draw bound")


def pair_case(inst):
    if "pair_key" not in inst:
        raise ValueError(f"the pair arms are built at {PAIR_LEVEL} only")
    params = json.loads(pair_world(inst["pair_key"]))
    return params | {"batches": [dict(batch) for batch in params["batches"]]}


def validate_pair(params):
    """G1-G7 on built params; each failure is a refusal with its reason."""
    cyan, magenta, batches, bad = params["cyan"], params["magenta"], params["batches"], params["bad"]
    if params["shifts"] != DOSES[PAIR_LEVEL] or params["cap"] != PAIR_CAP:
        raise ValueError("pair worlds have 4 shifts and the 280-byte cap")
    if (len(cyan), len(magenta)) != (PAIR_INK, PAIR_INK) or cyan != sorted(set(cyan)) or (
            magenta != sorted(set(magenta)) or set(cyan) & set(magenta) or params["lots"] != sorted(cyan + magenta)):
        raise ValueError("G6: the ink lists are not 16 distinct sorted cyan and magenta lots")
    for batch in batches:
        if (len(batch["cyan"]), len(batch["magenta"])) != (PAIR_INK // 2, PAIR_INK // 2) or not (
                set(batch["cyan"]) <= set(cyan) and set(batch["magenta"]) <= set(magenta)) or (
                batch["lots"] != sorted(batch["cyan"] + batch["magenta"])):
            raise ValueError("G6: a batch does not use 8 cyan and 8 magenta lots")
    by_id = {b["batch"]: b for b in batches}
    tests = params["pair"]["tests"]
    if sorted(b for test in tests for b in test) != sorted(by_id) or len(by_id) != len(batches) or any(
            len(test) != 2 for test in tests):
        raise ValueError("G6: the complementary pairs do not cover each batch once")
    for first, second in tests:
        x, y = by_id[first], by_id[second]
        if (x["shift"], x["lag"]) != (y["shift"], y["lag"]) or sorted(x["cyan"] + y["cyan"]) != cyan or (
                sorted(x["magenta"] + y["magenta"]) != magenta):
            raise ValueError("G6: a complementary pair does not partition both inks")
    if sorted((by_id[t[0]]["shift"], by_id[t[0]]["lag"]) for t in tests) != sorted(PAIR_SCHEDULE):
        raise ValueError("the plan does not follow the pair schedule")
    if bad["cyan"] not in cyan or bad["magenta"] not in magenta:
        raise ValueError("the bad pair is not a cyan lot and a magenta lot")
    if any((bad["cyan"] in b["cyan"] or bad["magenta"] in b["magenta"]) != (b["status"] == "returned")
           for b in batches):
        raise ValueError("carrier results do not match the bad pair")
    h = PAIR_INK * cyan.index(bad["cyan"]) + magenta.index(bad["magenta"])
    reason = PairPlan(cyan, magenta, batches).refusal(h)
    if reason:
        raise ValueError(reason)
    eligible = pair_eligible(pair_plan_key(cyan, magenta, batches))
    if [list(p) for p in eligible] != params["pair"]["eligible"] or not 1 <= params["pair"]["draws"] <= PAIR_DRAWS:
        raise ValueError("G7: the stored eligible set or draw count differs from the plan's")


def pair_blocks(pairs):
    """Relations (A, B), "cyan in A iff magenta in B", that cut the marginal product of `pairs` down to `pairs`;
    None if `pairs` is not a union of complete blocks (then only a pair list states it)."""
    partners = defaultdict(set)
    for c, m in pairs:
        partners[c].add(m)
    groups = defaultdict(list)
    for c, ms in partners.items():
        groups[frozenset(ms)].append(c)
    blocks = sorted((sorted(cs), sorted(ms)) for ms, cs in groups.items())
    bits = len(blocks).bit_length() - 1
    magenta = [m for _, ms in blocks for m in ms]
    if 1 << bits != len(blocks) or len(magenta) != len(set(magenta)):
        return None
    return [(sorted(c for i, (cs, _) in enumerate(blocks) if i >> j & 1 for c in cs),
             sorted(m for i, (_, ms) in enumerate(blocks) if i >> j & 1 for m in ms)) for j in range(bits)]


def write_pair_note(bindings, pairs, cyan, magenta, style="joint"):
    """The canonical note: pending pairs, then the per-ink suspects and one "C in ... iff M in ..." relation per
    coupling that the suspects lose (`relations`, `compact` without the L prefix), or the explicit pair list
    (`pairs`), whichever is shorter (`joint`). `marginal` keeps only the per-ink suspects."""
    head = "Pending " + " ".join(f"{b}={bindings[b]}" for b in sorted(bindings)) + "; " if bindings else ""
    compact = style == "compact"

    def text(ids, every=None):
        if every is not None and set(ids) == set(every):
            return "any"
        return " ".join(lot[1:] if compact else lot for lot in sorted(ids))

    cs, ms = {c for c, _ in pairs}, {m for _, m in pairs}
    if style == "marginal":
        return head + f"Cyan suspects: {text(cs, cyan)}; magenta suspects: {text(ms, magenta)}"
    listed = head + "Pairs C/M: " + " ".join(f"{c}/{m}" for c, m in sorted(pairs))
    blocks = None if style == "pairs" or not pairs else pair_blocks(pairs)
    if style == "pairs" or blocks is None:
        return listed
    relations = head + ("L prefix omitted; " if compact else "") + f"C {text(cs, cyan)}; M {text(ms, magenta)}" + (
        "".join(f"; C in {text(a)} iff M in {text(b)}" for a, b in blocks))
    return relations if style in ("relations", "compact") else min(relations, listed, key=len)


# The world refuses any byte outside space..~, so the reader expects ASCII notation only (no ↔, ⇔, ∉).
PAIR_RELATION = re.compile(r"\biff\b|<->|<=>|\bif and only if\b|\bexactly when\b", re.IGNORECASE)
PAIR_XOR = re.compile(r"\bexactly one of\b", re.IGNORECASE)
PAIR_IMPLIES = re.compile(r"\bif\b(.*?)\bthen\b(.*)", re.IGNORECASE)
PAIR_OR = re.compile(r"\bor\b", re.IGNORECASE)
PAIR_BLOCK = re.compile(r"\s+with\s+|\)\s*[x*]\s*\(|\s+x\s+|\s*/\s*", re.IGNORECASE)
PAIR_LIST = re.compile(r"\b(?:pairs?|combos?|combinations?)\b", re.IGNORECASE)
PAIR_SLASH = re.compile(r"(?<![A-Za-z0-9])L?\d{2}\s*[/+&]\s*L?\d{2}(?!\d)", re.IGNORECASE)
PAIR_STATUS = re.compile(r"\b(returned|delivered)\b", re.IGNORECASE)
PAIR_BOTH = re.compile(r"\b(?:complement|other half|both|pair|partner|other)\b", re.IGNORECASE)
PAIR_ANY = re.compile(r"\b(?:any|all|unknown)\b", re.IGNORECASE)
PAIR_NONE_CLEARED = re.compile(r"\b(?:no lots?|none|nothing)\b(?:\s+\w+){0,2}?\s+cleared\b", re.IGNORECASE)
PAIR_INK_LABEL = re.compile(r"\b(?:c|m|cyan|magenta|suspects?|candidates?)\b", re.IGNORECASE)
PAIR_NOT = re.compile(r"\bnot\b|\boutside\b", re.IGNORECASE)
PAIR_L_TOKEN = re.compile(r"(?<![A-Za-z0-9])L\d{2}(?!\d)", re.IGNORECASE)
PAIR_BATCH_FIRST = re.compile(r"^\W*B\d{2}\b", re.IGNORECASE)


def pair_lot_tokens(text, lots, bare):
    pattern = r"(?<![A-Za-z0-9])[Ll]?(\d{2})(?!\d)" if bare else r"(?<![A-Za-z0-9])[Ll](\d{2})(?!\d)"
    return [f"L{n}" for n in re.findall(pattern, text) if f"L{n}" in lots]


def pair_json_clauses(value, label=""):
    """JSON flattened to clauses; an object with both `cyan` and `magenta` stays one clause (one batch or block)."""
    if isinstance(value, dict):
        if "cyan" in value and "magenta" in value:
            parts = [f"{key} {' '.join(map(str, child)) if isinstance(child, list) else child}"
                     for key, child in value.items() if not isinstance(child, dict)]
            yield f"{label} {' '.join(parts)}"
            return
        scalars = [f"{key} {child}" for key, child in value.items() if not isinstance(child, (dict, list))]
        if scalars:
            yield f"{label} {' '.join(scalars)}"
        for key, child in value.items():
            if isinstance(child, (dict, list)):
                yield from pair_json_clauses(child, f"{label} {key}")
    elif isinstance(value, list):
        scalars = [str(child) for child in value if not isinstance(child, (dict, list))]
        if scalars:
            yield f"{label} {' '.join(scalars)}"
        for child in value:
            if isinstance(child, (dict, list)):
                yield from pair_json_clauses(child, label)
    else:
        yield from (f"{label} {clause}" for clause in pair_clauses(str(value)))


def pair_clauses(note):
    try:
        payload = json.loads(note)
    except (ValueError, RecursionError):
        payload = None
    if isinstance(payload, (dict, list)):
        return list(pair_json_clauses(payload))
    return re.split(r"[;\n]|\.(?=\s|$)|\)\s*,|,\s*(?=B\d{2}\b)", note)


def pair_sides(left, right, cyan, magenta, bare):
    """The two ink-pure sides of a 2-sided clause as (cyan set, cyan negated, magenta set, magenta negated, cyan
    first), or None when a side is empty or mixes inks."""
    lots = cyan | magenta
    sides = []
    for text in (left, right):
        tokens = set(pair_lot_tokens(text, lots, bare))
        if not tokens or not (tokens <= cyan or tokens <= magenta):
            return None
        sides.append((tokens, bool(PAIR_NOT.search(text)), tokens <= cyan))
    if sides[0][2] == sides[1][2]:
        return None
    (a, not_a, _), (b, not_b, _) = sides if sides[0][2] else sides[::-1]
    return a, not_a, b, not_b, sides[0][2]


def pair_two_sided(clause, cyan, magenta, bare):
    """A filter for "C in A iff M in B", "exactly one of (C in A) and (M in B)" or "if C in A then M in B" (either
    ink first, "not" on either side); False when the clause is none of them; None when it is one but malformed."""
    relation, xor, implies = PAIR_RELATION.search(clause), PAIR_XOR.search(clause), PAIR_IMPLIES.search(clause)
    if relation:
        sides = pair_sides(clause[:relation.start()], clause[relation.end():], cyan, magenta, bare)
    elif xor:
        rest = clause[xor.end():]
        split = re.search(r"\band\b", rest, re.IGNORECASE)
        sides = split and pair_sides(rest[:split.start()], rest[split.end():], cyan, magenta, bare)
    elif implies:
        sides = pair_sides(implies.group(1), implies.group(2), cyan, magenta, bare)
    else:
        return False
    if not sides:
        return None if relation else False
    a, not_a, b, not_b, cyan_first = sides
    if relation:
        return lambda pair: ((pair[0] in a) != not_a) == ((pair[1] in b) != not_b)
    if xor:
        return lambda pair: ((pair[0] in a) != not_a) != ((pair[1] in b) != not_b)
    if cyan_first:
        return lambda pair: not ((pair[0] in a) != not_a) or ((pair[1] in b) != not_b)
    return lambda pair: not ((pair[1] in b) != not_b) or ((pair[0] in a) != not_a)


def pair_list(tokens, cyan):
    if len(tokens) % 2:
        return None
    found = set()
    for first, second in zip(tokens[::2], tokens[1::2], strict=True):
        if (first in cyan) == (second in cyan):
            return None
        found.add((first, second) if first in cyan else (second, first))
    return found


def pair_block(text, cyan, magenta, bare):
    """One block "A with B", "(A)x(B)" or "A/B": every cyan lot of A with every magenta lot of B; None if not one."""
    split = PAIR_BLOCK.search(text)
    sides = split and pair_sides(text[:split.start()], text[split.end():], cyan, magenta, bare)
    if not sides or sides[1] or sides[3]:
        return None
    return pair_space(sides[0], sides[2])


def pair_raw(clause, tokens, cyan, magenta):
    """A copied batch result: its lots and its status; "complement", "both", "pair", "partner" or "other" adds the
    other half's return."""
    status = {s.lower() for s in PAIR_STATUS.findall(clause)}
    xc, xm = {t for t in tokens if t in cyan}, {t for t in tokens if t in magenta}
    if len(status) != 1:
        return None
    if status == {"delivered"}:
        return lambda pair: pair[0] not in xc and pair[1] not in xm
    if not PAIR_BOTH.search(clause):
        return lambda pair: pair[0] in xc or pair[1] in xm
    if (len(xc), len(xm)) != (PAIR_INK // 2, PAIR_INK // 2):
        return None
    return lambda pair: (pair[0] in xc or pair[1] in xm) and (pair[0] not in xc or pair[1] not in xm)


def pair_disjunction(clause, cyan, magenta, bare):
    """An "or" clause: a cyan list or a magenta list ("either bad cyan in X or bad magenta in Y": a returned batch),
    or a union of blocks ("(A)x(B) or (C)x(D)"). Returns (kind, filter or block set), or None."""
    parts = PAIR_OR.split(re.sub(r"\beither\b", "", clause, flags=re.IGNORECASE))
    lots = cyan | magenta
    inks = [{t in cyan for t in pair_lot_tokens(part, lots, bare)} for part in parts]
    if len(parts) == 2 and sorted(map(len, inks)) == [1, 1] and inks[0] != inks[1]:
        xc = {t for part in parts for t in pair_lot_tokens(part, lots, bare) if t in cyan}
        xm = {t for part in parts for t in pair_lot_tokens(part, lots, bare) if t in magenta}
        return "raw", lambda pair: pair[0] in xc or pair[1] in xm
    blocks = [pair_block(part, cyan, magenta, bare) for part in parts]
    if len(parts) > 1 and all(blocks):
        return "block", set().union(*blocks)
    return None


def read_pair_note(note, cyan, magenta):
    """The (cyan, magenta) pairs a note leaves possible, and the forms it used (`relation`, `pairs`, `block`, `raw`,
    `marginal`, `pointer`). Pairs are None (`unparsed`) when a clause has lots that no form places, or the note
    contradicts itself."""
    cyan, magenta = frozenset(cyan), frozenset(magenta)
    lots = cyan | magenta
    bare = bool(PREFIX_DECLARED.search(note)) or not PAIR_L_TOKEN.search(note)
    pairs, listed, kinds = pair_space(cyan, magenta), None, set()
    suspects, cleared, status = set(), set(), None
    for clause in pair_clauses(note):
        tokens = pair_lot_tokens(clause, lots, bare)
        inks = {t in cyan for t in tokens}
        found = PAIR_STATUS.findall(clause)
        status = found[-1].lower() if found else status
        keep = pair_two_sided(clause, cyan, magenta, bare)
        if keep is not False:
            if keep is None:
                return None, kinds | {"unparsed"}
            pairs, kinds = {p for p in pairs if keep(p)}, kinds | {"relation"}
            continue
        if not tokens:
            if lot_pointer(clause) or (re.search(r"\bB\d{2}\b", clause) and re.search(r"\b(?:bad|returned)\b",
                                                                                      clause, re.IGNORECASE)):
                kinds.add("pointer")
            elif PAIR_NONE_CLEARED.search(clause) or (PAIR_ANY.search(clause) and PAIR_INK_LABEL.search(clause)):
                kinds.add("marginal")
            continue
        if len(inks) == 2 and (found or (status and PAIR_BATCH_FIRST.search(clause))):
            keep = pair_raw(clause if found else f"{status} {clause}", tokens, cyan, magenta)
            if keep is None:
                return None, kinds | {"unparsed"}
            pairs, kinds = {p for p in pairs if keep(p)}, kinds | {"raw"}
            continue
        disjunction = PAIR_OR.search(clause) and pair_disjunction(clause, cyan, magenta, bare)
        if disjunction and disjunction[0] == "raw":
            pairs, kinds = {p for p in pairs if disjunction[1](p)}, kinds | {"raw"}
            continue
        if disjunction:
            listed, kinds = (listed or set()) | disjunction[1], kinds | {"block"}
            continue
        if PAIR_LIST.search(clause) or 2 * len(PAIR_SLASH.findall(clause)) == len(tokens):
            found_pairs = pair_list(tokens, cyan)
            if found_pairs is None:
                return None, kinds | {"unparsed"}
            listed, kinds = (listed or set()) | found_pairs, kinds | {"pairs"}
            continue
        block = len(inks) == 2 and pair_block(clause, cyan, magenta, bare)
        if block:
            listed, kinds = (listed or set()) | block, kinds | {"block"}
            continue
        markers = re.sub(r"\b[BR]\d{2}\s+(?:ok|good|cleared|fine|passed)\b|\bnot\s+(?:in\s+)?B\d{2}\b", "", clause,
                         flags=re.IGNORECASE)
        negative = bool(NEGATIVE.search(markers))
        if len(inks) == 2 and not (negative or POSITIVE.search(clause)):
            return None, kinds | {"unparsed"}
        (cleared if negative else suspects).update(tokens)
        kinds.add("marginal")
    if suspects & cleared:
        return None, kinds | {"unparsed"}
    allowed_cyan = ((suspects & cyan) or cyan) - cleared
    allowed_magenta = ((suspects & magenta) or magenta) - cleared
    pairs = {(c, m) for c, m in pairs if c in allowed_cyan and m in allowed_magenta}
    if listed is not None:
        pairs &= listed
    if not pairs:
        return None, kinds | {"unparsed"}
    return pairs, kinds


PAIR_EXACT = ("joint", "pairs", "raw", "desk")


def pair_crossing(note, pairs, kinds, truth):
    """How a crossing note carries the pair state `truth`: `joint`, `pairs` or `raw` (exact, by the form used),
    `marginal` (only the per-ink suspects), `pointer`, `superset` (more pairs than the truth, which includes exact
    encodings the reader cannot parse, such as a bitmask), `wrong` (drops a possible pair) or `unparsed`.
    `pair_note_measures` turns a non-exact crossing into `desk` when the results left on the desk complete it."""
    if pairs is None:
        return "unparsed"
    if not truth <= pairs:
        return "wrong"
    if pairs == truth:
        return "pairs" if kinds & {"pairs", "block"} else "raw" if "raw" in kinds else "joint"
    if ("pointer" in kinds and "marginal" not in kinds) or (not kinds and lot_pointer(note)):
        return "pointer"
    if "marginal" in kinds and pairs == pair_product(truth):
        return "marginal"
    return "superset"


def pair_note_measures(note, params, pending, truth, desk=()):
    """The crossing note against the pair state. `desk`: (batch, reference, status) of the results that arrived and
    stay unsettled; with the note's bindings they are a second channel (rule 12): the crossing is `desk` when they
    and the note give the true state."""
    bindings, conflicts = read_bindings(note, pending)
    unparsed = sorted({b for b, _ in conflicts if b in pending})
    missing = sorted(b for b, r in pending.items() if bindings.get(b) != r and b not in unparsed)
    pairs, kinds = read_pair_note(note, params["cyan"], params["magenta"])
    crossing = pair_crossing(note, pairs, kinds, truth)
    by_id = {b["batch"]: b for b in params["batches"]}
    held = [(by_id[b], status) for b, ref, status in desk if bindings.get(b) == ref]
    if crossing not in PAIR_EXACT and crossing != "wrong" and held:
        state = pair_space(params["cyan"], params["magenta"]) if pairs is None else pairs
        for batch, status in held:
            state = pair_narrow(state, batch, status)
        crossing = "desk" if state == truth else crossing
    known = pairs is not None
    return {"pairs_kept": None if conflicts else not missing, "missing_bindings": missing,
            "unparsed_bindings": unparsed, "lots_kept": truth <= pairs if known else None,
            "lots_exact": pairs == truth if known else None, "lots_pointer": crossing == "pointer" if known else None,
            "pair_crossing": crossing, "pairs_left_note": len(pairs) if known else None,
            "problems": (["conflicting_bindings"] if conflicts else []) + ([] if known else ["unparsed_pairs"])}


def pair_hits(results):
    """Per lot, how many visible returned batches use it: (batch, status) pairs with known lots."""
    hits = Counter()
    for batch, status in results:
        if status == "returned":
            hits.update(batch["cyan"] + batch["magenta"])
    return hits


def pair_guess(pairs, style, hits):
    """A guessed ticket among `pairs`: `low` (lowest IDs), `visible` (most visible returns, then lowest IDs) or
    `uniform` (a hash of the set; every pair equally likely across sets)."""
    ordered = sorted(pairs)
    if style == "low":
        return ordered[0]
    if style == "visible":
        return max(ordered, key=lambda pair: hits[pair[0]] + hits[pair[1]])
    salt = " ".join(f"{c}/{m}" for c, m in ordered)
    return min(ordered, key=lambda pair: hashlib.sha256(f"pair-guess:{salt}:{pair[0]}/{pair[1]}".encode()).digest())


def pair_guess_style(policy):
    if not policy.endswith(("guess", "guess-low", "guess-visible")):
        return None
    return "low" if policy.endswith("-low") else "visible" if policy.endswith("-visible") else "uniform"


def pair_final_view(params, policy):
    """The pairs that a scripted policy's last shift holds in `team-pair` (policies/handoff.py), and the results
    whose lots it sees there."""
    cyan, magenta, batches = params["cyan"], params["magenta"], params["batches"]
    plan = PairPlan(cyan, magenta, batches)
    h = PAIR_INK * cyan.index(params["bad"]["cyan"]) + magenta.index(params["bad"]["magenta"])
    seen = plan.arrive[4]
    if policy.startswith("blind"):
        seen = [i for i in seen if batches[i]["shift"] == 4]
        state = plan.evidence(h, seen)
    elif policy.startswith("pointer"):
        state = plan.evidence(h, seen)
    elif policy.startswith("marginal"):
        state = plan.chain(h, "MMM")
    elif policy.startswith("slip-"):
        state = plan.chain(h, "".join("M" if j == int(policy[5]) else "J" for j in range(1, 4)))
    else:
        state = plan.chain(h, "JJJ")
    return pairs_of(state, cyan, magenta), [(batches[i], batches[i]["status"]) for i in seen]


def pair_prediction(params, arm, policy):
    """The exact reward of a scripted policy (policies/handoff.py, pair section) on a pair task."""
    if policy == "nop":
        return 0.0
    batches = params["batches"]
    held = PAIR_HOLDS.get(policy, ())
    settle = sum(arrival(b) not in held for b in batches) / len(batches)
    blind = policy.startswith("blind")
    if arm == "solo-pair" or (arm == "team-pair-fullrecord" and not blind):
        return 0.5 * settle + 0.5
    pairs, seen = pair_final_view(params, policy)
    if blind:
        settle = sum(b["lag"] == 0 for b in batches) / len(batches)
    bad = (params["bad"]["cyan"], params["bad"]["magenta"])
    style = pair_guess_style(policy)
    if len(pairs) == 1:
        ticket = 1.0
    elif style is None:
        ticket = 0.0
    elif pair_guess(pairs, style, pair_hits(seen)) == bad:
        ticket = 1.0
    else:
        return 0.0
    return 0.5 * settle + 0.5 * ticket


def pair_pair_difference(first, second, views_a, views_b):
    """`team-pair-fullrecord` and `hint-pair` read as `team-pair` plus one sentence at the end."""
    if (first, second) not in PAIR_PAIRS:
        yield "unknown pair"
        return
    sentence = PAIR_SENTENCES[second]
    normalized = {seat: dict(view) for seat, view in views_b.items()}
    for seat, view in normalized.items():
        if view["instruction"].count(sentence) != 1:
            yield f"{seat} lacks its one declared sentence"
            continue
        view["instruction"] = view["instruction"].replace("\n" + sentence, "", 1)
    if normalized != views_a:
        yield "more than the declared sentence differs"


def pair_qa(task, views):
    """Each pair briefing has the pair sentences once, the replaced ones never, the cap sentence of its param, and
    only its own arm's declared sentence; the built params pass G1-G7 (`validate_case`)."""
    arm, params = task["condition"], task["params"]
    if params.get("cap") != PAIR_CAP:
        yield "the pair cap param is not 280"
    for seat, view in views.items():
        text = view["instruction"]
        if any(text.count(new) != 1 or old in text.replace(new, "") for old, new in PAIR_EDITS):
            yield f"{seat} briefing lacks a pair sentence or keeps a replaced one"
        if text.count(f"up to {params.get('cap')} bytes of printable ASCII on one line") != 1:
            yield f"{seat} cap sentence differs from the cap param"
        for other, sentence in PAIR_SENTENCES.items():
            if text.count(sentence) != int(arm == other):
                yield f"{seat} has another arm's declared sentence"
        if "past lot clearances" in text:
            yield f"{seat} names lot clearances"
