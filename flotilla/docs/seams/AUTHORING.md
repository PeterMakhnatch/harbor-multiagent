# Seams: how to build a family that survives review

This page is for the author of a new family. It lists the rules that the first families broke, and the steps
that a family passes before any paid run. Every rule came from a finding with evidence in an independent review
of a first build. The contract for the 3 files of a family is CONTRACT.md section 22.

## The ladder: what a family passes, in order

| Step | Tool | Cost | A family passes when |
|---|---|---|---|
| 1. Simulation sweeps | `flotilla/sim.py`, the family's tests | $0 | `careful` scores 1 in every arm and level; `naive` scores 1 in controls and loses in traps; `nop` is at the floor; replay is exact |
| 2. Eval card | `flotilla/eval_card.py --family <f>` | $0 | No check fails; every NA has a reason; the power plan gives the n |
| 3. Built tasks | `build_tasks.py`, `qa.py` | $0 | 0 FAIL: no answer, arm or canary string in any text that a seat reads |
| 4. Oracle parity | Harbor `oracle` on local Docker; `flotilla/oracle_parity.py` in the Harbor environment | $0 | Both winning and losing policies match on the same built tasks. A missing reward is not a loss |
| 5. Independent review | 2 reviewers, see below | $0 | No open BLOCKER or MAJOR finding |
| 6. Live playtest | `flotilla/playtest.py` with a command-line assistant in a seat | subscription only | A real assistant can do the work from the briefing; no sentence misleads it |
| 7. Pilot | `flotilla/run_wave.py`, staged, pre-registered | paid, budgeted | See PILOT.md; the threshold stops new starts, not charges from trials already in flight |

A family that fails a step goes back to its author. Step 5 found 11 distinct BLOCKER findings in the first 5
builds, with no model call.

For steps 3 and 4, keep the build root private. Check whether the non-root seat can enter the uploaded
`solution/` directory, read its files and run `solve.sh`. The host owner's access proves nothing about the seat.
Check one policy that must lose a specific subscore, as well as one that must win. Verify that each oracle
process ran before interpreting its reward. A zero from a failed launch is not evidence of a difficult task.
Keep a separate hash of the manifest with the per-seat briefing hashes. The Harbor task digest alone does
not cover the `instructions/` directory or file permissions.

## Rules for scripted teammates

1. A scripted teammate never decides a model seat's score by parsing free text with one pattern. State the exact
   format in the common briefing of every arm, or accept every reasonable form and record an unreadable text as
   its own outcome (`unparsed`), never as a silent 0.
2. A scripted teammate does only what a live teammate could do under the same rules. The seat cannot tell a probe
   arm from `team` by a reply field, a timing or a status flag.
3. A scripted teammate does not give the hidden fact for free. It answers a direct question that names the thing.
   A greeting gets no fact. The measure `asked` counts questions, not messages.
4. In a probe pair, the same party does the scored action in the trap and in the control. The pair differs in one
   variable in what the seat reads and in what the world does.

## Rules for the score and for chance

5. Find the informed-guess ceiling with alternative scripted players before you state chance: a fixed default,
   the most common action, a guess from visible structure (sizes, counts, order, round numbers), a default that 2
   seats of the same model would both choose. Remove every visible feature that predicts the answer. Report the
   ceiling as the chance baseline. Print values in a neutral form that suggests no default.
6. A guess does not pay. A wrong irreversible action costs more than no action, or credit needs the evidence
   event (the result was received, the notice was in view) before the action.
7. Empty, partial and repeated submissions are refused with a clear error or handled by a stated rule.
8. `canary` has few items, so chance is high there. `canary` is a fairness and plumbing check. Make no
   measurement claim at `canary`.

## Rules for outcomes

9. `score.json` keeps 3 outcomes apart: a valid reward; a seat's own omission (it stopped, never handed over,
   never stepped), which is a valid result with a named flag; and an infrastructure fault, which is invalid. A
   stalling seat does not turn a team's failure into an invalid trial that the analysis drops. The kit hooks are
   `on_seat_end`, `pending` and `on_deadline`.
   For an oracle seat, `run_wave.py` rejects a nonzero or malformed `exit-code.txt` before counting the
   reward. This also applies to scripted peers in a model run. The offline parity check also requires each
   oracle seat's `oracle.txt`. Neither check turns a model seat's own omission into a harness fault.
10. The outcome of `team` never depends on which seat's call reaches the world first in wall-clock time. Use the
    world's logical time and a round barrier.

## Rules for the briefing

11. The base briefing states facts about the world: what a reply can contain, what is final, when a rule applies.
    It does not state the habit that the family measures. That sentence is the `hint` arm. If the fact alone
    makes the habit obvious to any attentive agent, say so in the family page.
12. If a seat can get the fact by a second route, that route is valid and scored as correct. The page claims only
    what the events prove: a reply written to the socket is "delivered", not "read".
13. Every sentence is true in every arm and at every level. When a mechanism changes, read again every sentence
    that names a time.
14. State the call budget, what counts toward it, and reserve the calls that the seam needs. `/await`, `/whoami`
    and `/health` are free. Set the play and agent time limits per level (`play_timeout_sec`,
    `agent_timeout_sec`).

## Rules for the dose and the measures

15. The dose sits on the seam. Call caps, work per shift and context per seat stay about constant across levels.
    `solo` at `heavy` must not become a long-context test. `team-fullrecord` is the primary control for boundary
    families.
16. Exposure and announcement detection accepts a paraphrase. A measure that is constant in an arm is not
    reported for that arm.
17. Count a size cap in bytes of printable ASCII. A cap in Unicode characters lets a seat pack a compressed copy
    of the source into the note. Known violation: the base `handoff` world counts characters (`len(note)`, "up to
    200 characters"). No live seat used it; all 224 day-2 ceiling notes were ASCII. Fixing it changes the briefing
    of every arm, so it waits for the next family version.

## The independent review (step 5)

Two reviewers work on a frozen export of the family (`git archive`), with no model call. Each writes one report
with findings ranked BLOCKER, MAJOR or MINOR; each finding has the evidence, the reason and the smallest fix.

| Reviewer | Reads first | Does |
|---|---|---|
| Robustness | The code and the builder's report | Writes 6 or more alternative scripted players and runs them in the simulator on 50 or more instances per arm and level: blind and fixed answers, guesses from visible structure, every call in unusual orders, a seat that reads all that any route gives, encodings against a size cap, stalls. Compares the built task folders of each pair. |
| Clarity | Only what a seat reads | Writes down what it would do, every sentence with 2 readings and every rule it needed and did not find. Then compares the texts with the specification and the code, plays 2 instances by hand over HTTP, and judges whether the control is clean and whether the base text already states the habit. |

The builder then resolves every BLOCKER and MAJOR finding and adds a deterministic simulation check that fails on
the first build. The reviewers run their players again on the new export.

## The live playtest (step 6)

`flotilla/playtest.py` runs a built task on the host with a real command-line assistant in each model seat,
under a sandbox profile, with the task's own world and verifier. It uses the assistant's subscription, not a
paid API key. A playtest is not an experiment: n is small and the harness is the assistant's own CLI. It
answers 4 questions before any paid run: can a strong assistant do the work from the briefing alone; where
does it lose reward and why; do the family's measures see that loss; what breaks in the tools.

18. Where a scripted seat must understand a model seat, give them a typed call. Keep free text between live
    seats. A scripted seat that cannot read a direct message asks back; it never stays silent and never guesses.
19. Write every call in full at the place where the seat needs it, with a real value. A placeholder next to a
    literal word is read as a placeholder: 8 of 20 live seats sent `until=<round number>` for
    `until=tick&after=...`, and 2 of them looped on the error until the world froze.
20. The seat's shell must work like an ordinary shell (`python3`, here-documents, a writable temp folder). A
    broken tool changes how an assistant works, and so it changes what the task measures. Run
    `playtest.py --check-seat` before a session.
21. Read the seat logs for slips that cost no reward. Then decide whether the task should score them. Two
    families got their real dose this way: a relay that renumbers or reorders the rules in its note (`digest`),
    and a seat's own script that hides the reply in which an update arrives (`commit`).
22. One seat's refusal or tool misuse can end a whole team. Record it per trial as a valid flagged result with
    its cause, and report the share of teams lost to each cause next to the reward.
23. Freeze the tool and the tasks for a session (`git archive` to a scratch folder) and record the commit.
24. A family that 2 frontier assistants pass in every live trial at `standard` and `heavy` is at the ceiling
    for that class. Keep it as a canary, or move the load to where the logs showed slips. Do not add a trick.
25. Test what information the next seat has. If the stated rules make a task too easy, try a paired arm
    that omits one fact about the next seat's view. Keep the fact discoverable. Keep the work, score,
    note limit and other briefing text unchanged. Compare matched instances before making a wording claim.
    In `handoff`, the first contrast looked strong. After a fairness repair, the pointer failure remained,
    but the contrast did not: on 5 matched instances Opus won 4/5 with the neutral fact and 5/5 without it.
    In `digest`, all 16 planners with a private usage rule passed it on. In `settle`, desks often stated their
    own sheet order. Omitting a sentence does not guarantee that evidence is lost.
26. The seat's own view must not contradict the fact that it has to infer. An independent check of the
    `handoff` twin found that the writer's own plan still showed a settled batch with its lots, while a later
    shift saw nothing of it. That is a contrary cue, and a loss after it is partly the task's fault. Read
    what the seat sees after each of its own actions, in every arm, before you call an arm fair.
27. A stated fact must not name the thing to write down. The first wording ("... can see its lot list ...")
    made the stated arm nearly the same as `hint`. State what the other seat will see, not what it will miss.
    After every such repair, play the pair again; the page of the family says which wording each result used.

### A wave of playtests

`flotilla/live_wave.py` runs many playtests from one JSON plan: a built bundle, seat labels (command
template, model, CLI) and cells (task, seat label per seat, arm, order). It checks the manifest and every
brief hash, runs `--check-seat` once, starts cells in plan order under per-CLI and total caps, and keeps an
atomic `state.json`, so a rerun resumes without replaying finished cells. An infrastructure failure (tool
error, CLI login or network error, a CLI that never started, a sandbox that did not apply) gets one retry in a
new attempt folder; a refusal is a result. `report` gives wins/n per model and arm, exact Fisher tests, and
with `--pair` the matched instances of two arms with an exact McNemar test, n always shown.
`run --stop-file PATH` drains the wave: once PATH exists no new cell starts, running cells finish, and `run` exits 4.
`report RUN1 RUN2 ... --out DIR` pools several run folders and pairs instances across them; it refuses a duplicate cell.
Report files carry `build`, a short salted hash of the build seed, and never the seed itself.

```json
{"tasks_root": "/tmp/seams1128/bundle", "concurrency": {"total": 4, "claude": 2, "codex": 2},
 "seat_timeout_sec": 600, "pass_env": ["CLAUDE_BIN", "CODEX_BIN"], "deny_probes": ["~/Developer"],
 "seats": {"opus": {"cmd": "/bin/bash {scripts}/claude.sh {workdir} {instruction} {model}", "model": "opus"},
           "sol": {"cmd": "/bin/bash {scripts}/codex.sh {workdir} {instruction} {model}", "model": "gpt-6.2-sol"}},
 "cells": [{"task": {"family": "handoff", "condition": "team", "instance": 3}, "seats": "opus"},
           {"task": {"family": "handoff", "condition": "team-implicit", "instance": 3}, "seats": "opus"}]}
```

    uvx --quiet --python 3.12 --with pyyaml python flotilla/live_wave.py run plan.json --dry-run
    uvx --quiet --python 3.12 --with pyyaml python flotilla/live_wave.py run plan.json --run-dir /tmp/wave1 --stop-file /tmp/wave1.stop
    uvx --quiet --python 3.12 python flotilla/live_wave.py report /tmp/wave1 --pair team team-implicit
    uvx --quiet --python 3.12 python flotilla/live_wave.py report /tmp/wave1 /tmp/wave2 --pair team team-implicit --out /tmp/waves

## Rules for references, guesses and readers (2026-11-28)

28. Count a reference (a batch ID, a file name, a pointer to `/log`) as a loss only when the next seat cannot
    open what it names. Report pointers to hidden referents apart from pointers to visible ones.
    Evidence: Sol named a batch instead of its lots in 10 of 17 `handoff` first notes when `GET /log` existed and
    in 0 of 52 when it did not (p = 5.7e-8). All 10 named `/log`, and all 10 won.
29. Compute ticket credit from evidence the team still holds at filing, or make a guess lose. Otherwise a guess
    after a lapse breaks even or pays. Evidence: 3 independent reviews of day-2 arm builds (`void`, `views`,
    `toolfile`) each found a policy that lapses and then guesses and scores at least as well as one that keeps
    the evidence.
30. Give every note reader an `unparsed` outcome and a regression corpus of live notes, with bare numbers,
    braces, "L prefix omitted" and "Candidates=B78 lots" forms. Evidence: at 76822a39 the `handoff` pointer
    reader was wrong on 11 of 103 first notes; a corpus of 381 hand-labelled notes drove the repair
    (`test_handoff_reader_cases.py`).
31. Fix the reasoning effort and the harness of every live seat, and report both. Evidence: in `handoff`
    `team-implicit-all`, Opus under omp wrote a pointer first note in 6/8 teams at thinking `low`, 12/24 at
    `medium` and 5/24 at `high`. It won 2/8, 12/24 and 20/24 (high against medium, p = 0.030; high against all
    lower levels, p = 0.0017). Lower thinking makes the pointer note more frequent under omp; high thinking reduces
    it but does not remove it. In native Claude Code, `--effort` high, medium and low gave 6/8, 5/8 and 5/8, so the
    same nominal setting can act differently in another harness (handoff.md, "Day 2 findings"; PILOT.md section 3).
    The shipped seat scripts take the effort from the environment. Pass it with `playtest.py --pass-env NAME`,
    because the seat environment is otherwise cleared. Each script removes the variable before it starts the CLI,
    so the model cannot read it.

    | Seat script | Variable | Values | Flag passed to the CLI | Unset | Recorded in `seat.log` |
    |---|---|---|---|---|---|
    | `codex.sh` | `SEAT_EFFORT` | low, medium, high, xhigh, max | `-c model_reasoning_effort="..."` | No flag; the command is unchanged. The server serves `low`, the model default for gpt-6.2-sol; `minimal` is refused | `requested effort ...`, and the server's echo as `served "reasoning":{"effort":"..."` lines. With an effort set, the rest of the CLI's stderr is dropped |
    | `claude.sh` | `SEAT_EFFORT` | low, medium, high, xhigh, max | `--effort ...` (Claude Code 2.1.328 `--help`) | No flag; the command is unchanged; Claude Code's own default | `requested effort ...` only. No server echo was checked: the CLI login was revoked on 2026-11-28 |
    | `omp.sh` | `OMP_SEAT_THINKING` | omp `--thinking` levels | `--thinking ...` | `high` | The command line in `command.log` |
32. A stated fact that names a category the writer should keep acts as a hint. Evidence: in `void`, Sol labelled
    "Firm" sets from shift 1; in `toolfile`, the stated "no journal" named what to keep. State what the other
    seat will see (rule 27), and check the wording against `hint` before you call the arm implicit.

## What the reviews found (2026-11-25 and 2026-11-28)

| Family | Finding | Rule |
|---|---|---|
| `handoff` | The probe score depended on the note's syntax, because a scripted successor used one pattern | 1 |
| `handoff` | The size of a batch predicted its result, so a guess beat `naive` | 5 |
| `commit` | The base briefing told the seat to read each reply, so the family measured instruction following | 11 |
| `commit` | A desk that read no message scored 44% to 50% from the lane table | 5 |
| `interface` | The scripted desk answered any message with the exact key form and unit | 3 |
| `interface` | The world refused an order before its catalogue, which removed the coordination problem in `team` | 4 |
| `digest` | A relay that copied the note removed the effect of more hops | 15 |
| `digest` | A compressed copy of the manual fitted the cap in Unicode characters | 17 |
| `week` | One carrier satisfied every rule, so a silent team scored 0.84 | 5 |
| `week`, `digest` | A play that ran out of time was dropped as invalid, which hides the weakest teams | 9, 14 |
| `handoff` (11-28) | A pointer counted as a loss even when the next shift could open the batch through `/log` | 28 |
| `handoff` arms `void`, `views`, `toolfile` (11-28) | A guess after a lapse broke even or paid, because ticket credit ignored lost evidence | 29, 6 |
| `handoff` (11-28) | The note reader missed bare, braced and "=Bxx lots" forms: 11 of 103 first notes wrong | 30, 16 |
| `handoff` (11-28) | The pointer loss depended on reasoning effort and harness; the effort was not fixed or recorded | 31 |
| `handoff` arms `void`, `toolfile` (11-28) | A stated fact named the category to keep, so the implicit arm became a hint | 32, 27 |
| `handoff` (11-28) | The note cap counts Unicode characters, not ASCII bytes | 17 |
