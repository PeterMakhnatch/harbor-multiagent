"""Shift continuity tasks with independently assigned dispatch and carrier identifiers."""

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
PAIRS = tuple(("team", arm) for arm in ("solo-seam", "hint", "twin", "team-record", "team-fullrecord",
                                        "team-implicit", "team-implicit-all"))
# The 3 facts about what the desk keeps. `team-implicit` is `team` without the first; `team-implicit-all` is `team`
# without all 3. The writer must then infer from its own desk view what the next shift cannot see.
SETTLED_FACT = "Once a batch is settled, it leaves the desk; no later shift can see it there."
STORE_FACT = "The desk does not store these references."
PAST_FACT = "The desk does not keep past results or past lot clearances."
UNSTATED = {"team-implicit": ("\n" + SETTLED_FACT,),
            "team-implicit-all": ("\n" + SETTLED_FACT, " " + STORE_FACT, "\n" + PAST_FACT)}
COMMON_WORDS = ("team",)
ARM_WORDS = ("handoff", *(arm for arm in ARMS if arm not in COMMON_WORDS))
TEAM_SENTENCE = "A different operator works each shift."
RESET_SENTENCE = "You are the same operator across shifts, with a fresh session and container each time."
EXTRA_SENTENCES = {
    "hint": "Keep each outstanding batch ID with its carrier reference, and keep the list of possible bad lots in your note.",
    "team-record": "After `POST /close`, `GET /log` also shows every earlier shift's calls and replies.",
    "team-fullrecord": "During work and after closing it, `GET /log` also shows the complete uncapped record of all earlier shifts.",
    "twin": "At handover the desk writes the outgoing note from the full record instead of using your note.",
}

ID_TOKEN = re.compile(r"\b[BLR]\d{2}\b", re.IGNORECASE)
PAIR_LINK = re.compile(r"""[\s"'{}[\],]*[=:/|→>\-]+[\s"'{}[\],]*(?:ref\s+)?|[\s(]+(?:ref\s+)?|"""
                       r'\s+has carrier ref\s+|"\s*,\s*"(?:ref|reference|batch|b|r)"\s*:\s*"',
                       re.IGNORECASE)
NEGATIVE = re.compile(r"\b(?:cleared|ok|good|ruled\s+out|not|excluded|fine|passed)\b", re.IGNORECASE)
POSITIVE = re.compile(r"\b(?:suspects?|possible|candidates?|remaining|bad)\b", re.IGNORECASE)
LOT_RUN = re.compile(r"\bL\d{2}\b(?:[\s,/+]+\d{2}\b)*", re.IGNORECASE)
OMITTED_PREFIX = re.compile(r"L prefixes omitted[^:]*:\s*(\d{2}(?:[\s,]+\d{2}\b)*)", re.IGNORECASE)
PREFIX_DECLARED = re.compile(r"\bL[- ]?(?:prefix|ids?\b)", re.IGNORECASE)
BARE_RUN = re.compile(r"(?<![A-Za-z\d])\d{2}(?:[\s,]+\d{2}(?!\d))+")
POINTER = re.compile(r"\bbad(?:\s+lot)?\s*(?:(?:is\s+)?(?:in|one of|among)\s+|=\s*)B\d{2}\b", re.IGNORECASE)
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
        yield from (f"{label} {clause}" for clause in re.split(r"[;\n.!?]", value))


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
    """Lot IDs in a text. With `bare`, the note declared its L prefix once ("(L prefix): 01 04 06")."""
    values = set()
    for match in LOT_RUN.finditer(text):
        values.update("L" + number for number in re.findall(r"\d{2}", match.group()))
    for match in OMITTED_PREFIX.finditer(text):
        values.update("L" + number for number in re.findall(r"\d{2}", match.group(1)))
    if bare:
        for match in BARE_RUN.finditer(text):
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
        markers = re.sub(r"\b[BR]\d{2}\s+(?:ok|good|cleared|fine|passed)\b", "", clause, flags=re.IGNORECASE)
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


def make_case(rng, dose, probe):
    shifts = DOSES[dose]
    lots = identifiers(rng, "L", 32, {12, 27, 35, 48, 53, 66})
    # Choose the complete plan independently of the fault. Each complementary
    # pair reveals one bit of evidence only once its carrier results arrive.
    batches = []
    for shift, lag in enumerate(schedule(dose, probe), 1):
        immediate, delayed = (1, 2) if shift == 1 else (4, 8) if shift == 2 else (
            rng.choice((4, 6, 10, 12, 14)), rng.choice((2, 8, 10, 12, 14)))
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
    return {"shifts": shifts, "cap": NOTE_CAP, "lots": sorted(lots), "bad": bad,
            "batches": batches, "ref_target": target["batch"]}


def generate(seed, instance, n_seats, difficulty):
    if difficulty not in DOSES or n_seats not in (None, DOSES[difficulty]):
        raise ValueError("use the dose-specific roster: canary=3, standard=4, heavy=8")
    rng = random.Random(f"handoff:{seed}:{instance}:{difficulty}")
    base = make_case(rng, difficulty, False)
    probe = make_case(rng, difficulty, True) if difficulty == "canary" else base
    inst = {"seats": [f"s{i}" for i in range(1, DOSES[difficulty] + 1)], "base": base, "probe": probe}
    for arm in ("team", *[a for a in ARMS if a.startswith("probe-")]):
        validate_case(arm_case(inst, arm), difficulty, arm)
    inst["views"] = views_layout(seed, instance, difficulty, base)
    return inst


def arm_case(inst, arm):
    if arm in VIEWS_ARMS:
        return views_case(inst, arm)
    if arm not in ARMS:
        raise ValueError("unknown arm")
    source = inst["probe" if arm.startswith("probe-") else "base"]
    return source | {"batches": [dict(batch) for batch in source["batches"]]}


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
    if task_json["condition"] not in ("team", *VIEWS_ARMS):
        return None
    params = task_json["params"]
    batches = params["batches"]
    return 0.5 * sum(b["lag"] == 0 for b in batches) / len(batches)


def leak_values(task_json):
    params = task_json["params"]
    return [params["bad"], *(batch[key] for batch in params["batches"] for key in ("batch", "reference")),
            *views_leak_values(params)]


def validate_case(params, dose, arm):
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


def extension_arm(inst, arm, max_text, max_messages):
    if arm in VIEWS_ARMS:
        return views_arm(inst, arm)
    params = arm_case(inst, arm)
    count = params["shifts"]
    seats = inst["seats"][:1 if arm == "solo" else count]
    budget = CALL_CAP * (count if arm == "solo" else 1)
    common = without_facts(COMMON.format(shifts=count, cap=params["cap"], budget=budget), arm)
    instructions, briefings = {}, {}
    for index, seat in enumerate(seats, 1):
        if arm == "solo":
            suffix = "You work every shift in order and retain your memory and files. Nobody else reads your notes."
        else:
            framing = RESET_SENTENCE if arm == "solo-seam" else TEAM_SENTENCE
            suffix = (f"You work shift {index} of {count}. At each handover, the current session closes. "
                      f"The next session starts with your note. Your own log closes at handover.\n{framing}")
        if arm in EXTRA_SENTENCES:
            suffix += "\n" + EXTRA_SENTENCES[arm]
        instructions[seat] = common + "\n" + suffix + "\n"
        briefings[seat] = {"shift": index, "shifts": count, "cap": params["cap"], "continuous": arm == "solo"}
    scripted = seats[:-2] + seats[-1:] if arm.startswith("probe-") else []
    return {"params": params, "briefings": briefings, "instructions": instructions, "messaging": False,
            "initial_active": seats[:1], "scripted_seats": scripted, "max_calls": budget,
            "start_after": {seat: [preceding] for preceding, seat in pairwise(seats)},
            "agent_timeout_sec": AGENT_SECONDS * count if arm == "solo" else AGENT_SECONDS,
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
    if first in VIEWS_ARMS:
        yield from views_pair_difference(first, second, views_a, views_b)
        return
    if first != "team" or second not in {b for _, b in PAIRS}:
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
    yield from views_qa(task, views)


# The `views` arms: shifts at a press desk hand over to a store desk that shows the same world in another
# projection. The press desk names each ink lot by its lot ID and gives its shelf bin; the store desk
# (`view` = `split`) names each lot only by its shelf bin, files the ticket by bin and has no lot table.
# Batch IDs and carrier references are the same on both desks. `views-same` removes the asymmetry.
VIEWS_ARMS = ("views", "views-implicit", "views-same", "views-fullrecord", "views-hint")
EXTRA_ARMS = VIEWS_ARMS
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
     "Open batches have been dispatched but not settled.\n"
     "  On the press desk, `bins` gives the shelf bin of each lot ID.\n"),
    ('`POST /ticket {"lot":"Lxx"}`: file the bad-lot ticket.',
     '`POST /ticket {"lot":"..."}`: file the bad-lot ticket, with the lot as your desk lists it. '
     "A refused ticket is not filed."),
    ("- `GET /log`: see the calls and replies of this shift.\n",
     "- `GET /log`: see the calls and replies of this shift.\n"
     "- `GET /screen?desk=store`: the current desk state as the store desk shows it. It counts as a call.\n"),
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
