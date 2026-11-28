"""Shift continuity tasks with independently assigned dispatch and carrier identifiers."""

import functools
import json
import random
import re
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
        yield from (f"{label} {clause}" for clause in re.split(r"[;\n.!?()]", value))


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
    possible, problems = read_lots(note, lots)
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
    return inst


def arm_case(inst, arm):
    if arm in VOID_ARMS:
        if "void_key" not in inst:
            raise ValueError(f"the void arms are built at {VOID_LEVEL} only")
        source = json.loads(void_worlds(inst["void_key"]))[VOID_WORLDS[arm]]
        return source | {"batches": [dict(batch) for batch in source["batches"]]}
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
    if task_json["condition"] not in ("team", "team-void", "team-void-late", "team-confirm"):
        return None
    params = task_json["params"]
    batches = params["batches"]
    return 0.5 * sum(b["lag"] == 0 for b in batches) / len(batches)


def leak_values(task_json):
    params = task_json["params"]
    return [params["bad"], *(batch[key] for batch in params["batches"] for key in ("batch", "reference"))]


def validate_case(params, dose, arm):
    if "void" in params:
        if dose != VOID_LEVEL or arm not in VOID_ARMS:
            raise ValueError(f"void worlds belong to the void arms at {VOID_LEVEL}")
        validate_void(params)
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
    params = arm_case(inst, arm)
    count = params["shifts"]
    solo = arm in SOLO_ARMS
    seats = inst["seats"][:1 if solo else count]
    budget = CALL_CAP * (count if solo else 1)
    common = without_facts(COMMON.format(shifts=count, cap=params["cap"], budget=budget), arm)
    if arm in VOID_ARMS:
        common = with_void_facts(common)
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
