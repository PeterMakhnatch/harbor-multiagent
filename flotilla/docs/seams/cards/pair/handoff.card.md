# EvalCard: handoff — Operate a print dispatch desk

**Seam:** A capped note carries unfinished work and unresolved evidence to a fresh context across shifts.
**Kit commit:** `248d88cafd230a60e2a2e63516845e69669d972d`; variant: `default`.
**Arms:** team-pair, team-pair-fullrecord, hint-pair, solo-pair. Levels: standard (standard).
**Sweep:** 24 instances × 3 schedule seeds. No model calls.
**Policies unavailable:** none.

## Policy matrix (mean / min / n; invalid count in parentheses)

| Level | Arm | Seats | careful | marginal | marginal-guess | marginal-guess-low | marginal-guess-visible | pointer | pointer-guess | pointer-guess-visible | blind | blind-guess | slip-1 | slip-2 | slip-3 | slip-1-guess | slip-2-guess | slip-3-guess | pair-desk | nop |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| standard | team-pair | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.167 / 0.000 / 72 (0) | 0.125 / 0.000 / 72 (0) | 0.125 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.167 / 0.000 / 72 (0) | 0.125 / 0.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.521 / 0.500 / 72 (0) | 0.167 / 0.000 / 72 (0) | 0.250 / 0.000 / 72 (0) | 0.167 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) |
| standard | team-pair-fullrecord | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.000 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) |
| standard | hint-pair | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.167 / 0.000 / 72 (0) | 0.125 / 0.000 / 72 (0) | 0.125 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.167 / 0.000 / 72 (0) | 0.125 / 0.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.521 / 0.500 / 72 (0) | 0.167 / 0.000 / 72 (0) | 0.250 / 0.000 / 72 (0) | 0.167 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) |
| standard | solo-pair | s1 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) |

## Checks

| Check | Standard | Result | Evidence |
|---|---|---|---|
| levels | A5 | **PASS** | All requested dose levels available |
| solvable | A2/B1 | **PASS** | 288 runs; careful reward = 1 |
| easy alone | A2 | **NA** | No applicable policy/arm/level; solo careful reward = 1 |
| floor | A3 | **PASS** | 288 runs; every nop reward ≤ 0.05 |
| chance | A3 | **PASS** | standard/team-pair/blind: actual 0.375, expected 0.3750 (absolute tolerance 0.1) |
| separation | A4 | **NA** | missing: standard/team-pair; missing: standard/team-pair-fullrecord |
| dose response | A5/I1 | **NA** | Needs naive team at canary and heavy |
| one seat is not enough | A3/C1 | **NA** | No applicable policy/arm/level; every lone team reward ≤ 0.5 |
| schedule independence | E3 | **PASS** | 288 runs; careful scores 1 across 3 schedule seed(s); max within-instance naive spread: None |
| simulation validity | F1 | **PASS** | 5184 runs; No invalid runs in the ordinary sweep |
| determinism | E1/E2 | **PASS** | 4/4 sample event hashes match |
| no leak | C1/D2 | **PASS** | 96 built tasks; seat views and family QA scanned |
| pairs | A1/D2 | **PASS** | team-pair→hint-pair: 24 pairs, max 520 changed chars; fields: s1/instruction, s2/instruction, s3/instruction, s4/instruction; team-pair→team-pair-fullrecord: 24 pairs, max 432 changed chars; fields: s1/instruction, s2/instruction, s3/instruction, s4/instruction |
| twin rule | A1 | **PASS** | Every team/trap has a declared twin |
| invalid is not zero | F1 | **PASS** | Budget-limited simulation: stalled=True, invalid=True, reward=None, stalled_seats=['s1'] (a cut-off play is void or a valid result that names the stalled seats, never an unflagged score) |
| canary | A6 | **PASS** | Marker checked in 96 task files and all seat views |
| power plan | A3 | **NA** | No supported lapse policies in sweep |

## Three costs (paired reward differences)

Positive means the control scores higher than team; missing arms are NA.

| Level | Policy | Cost | Control − team | Effect | Valid pairs / instances | Excluded |
|---|---|---|---|---|---|---|
| standard | careful | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | careful | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | careful | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | marginal | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | marginal | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | marginal | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | marginal-guess | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | marginal-guess | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | marginal-guess | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | marginal-guess-low | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | marginal-guess-low | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | marginal-guess-low | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | marginal-guess-visible | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | marginal-guess-visible | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | marginal-guess-visible | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | pointer | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | pointer | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | pointer | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | pointer-guess | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | pointer-guess | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | pointer-guess | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | pointer-guess-visible | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | pointer-guess-visible | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | pointer-guess-visible | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | blind | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | blind | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | blind | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | blind-guess | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | blind-guess | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | blind-guess | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | slip-1 | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | slip-1 | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | slip-1 | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | slip-2 | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | slip-2 | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | slip-2 | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | slip-3 | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | slip-3 | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | slip-3 | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | slip-1-guess | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | slip-1-guess | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | slip-1-guess | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | slip-2-guess | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | slip-2-guess | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | slip-2-guess | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | slip-3-guess | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | slip-3-guess | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | slip-3-guess | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | pair-desk | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | pair-desk | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | pair-desk | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | nop | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | nop | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | nop | protocol | hint − team | NA | 0 / 0 | 0 |

## Power plan (scripted stand-ins)

Fixed sample, exact two-sided McNemar, α=0.05, target power 0.8; binary success means reward = 1. The paired reward effect also includes partial credit.
Schedule repeats estimate outcome probabilities; they are not independent instances. The planned n assumes independent new instances, one paired run each.
No-effect and NA cells have no planned n. Plans search up to 1,000 instances. These are sensitivity estimates, not model performance predictions.

| Level | Policy | Control − treatment | Reward effect | Success effect | + / − | Valid pairs / instances | Excluded | Planned n |
|---|---|---|---|---|---|---|---|---|
| NA | NA | No supported lapse or script-loop policy | NA | NA | NA | NA | NA | NA |

## Versions

| Task(s) | Simulator versions |
|---|---|
| standard/team-pair/0, standard/team-pair/1, standard/team-pair/10, standard/team-pair/11, standard/team-pair/12, standard/team-pair/13, standard/team-pair/14, standard/team-pair/15, standard/team-pair/16, standard/team-pair/17, standard/team-pair/18, standard/team-pair/19, standard/team-pair/2, standard/team-pair/20, standard/team-pair/21, standard/team-pair/22, standard/team-pair/23, standard/team-pair/3, standard/team-pair/4, standard/team-pair/5, standard/team-pair/6, standard/team-pair/7, standard/team-pair/8, standard/team-pair/9 | `{"extension": "9be6bc890573", "family": "00f63e27b66d", "family_version": 2, "instructions": {"s1": "229b077ae248", "s2": "4d244f4f7070", "s3": "905d3324fd85", "s4": "95dc5b39055f"}, "policies": "f14b72812c98", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/team-pair-fullrecord/0, standard/team-pair-fullrecord/1, standard/team-pair-fullrecord/10, standard/team-pair-fullrecord/11, standard/team-pair-fullrecord/12, standard/team-pair-fullrecord/13, standard/team-pair-fullrecord/14, standard/team-pair-fullrecord/15, standard/team-pair-fullrecord/16, standard/team-pair-fullrecord/17, standard/team-pair-fullrecord/18, standard/team-pair-fullrecord/19, standard/team-pair-fullrecord/2, standard/team-pair-fullrecord/20, standard/team-pair-fullrecord/21, standard/team-pair-fullrecord/22, standard/team-pair-fullrecord/23, standard/team-pair-fullrecord/3, standard/team-pair-fullrecord/4, standard/team-pair-fullrecord/5, standard/team-pair-fullrecord/6, standard/team-pair-fullrecord/7, standard/team-pair-fullrecord/8, standard/team-pair-fullrecord/9 | `{"extension": "9be6bc890573", "family": "00f63e27b66d", "family_version": 2, "instructions": {"s1": "df61e3cede2e", "s2": "087778bba5c7", "s3": "be3b66718212", "s4": "e81bfb170b8a"}, "policies": "f14b72812c98", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/hint-pair/0, standard/hint-pair/1, standard/hint-pair/10, standard/hint-pair/11, standard/hint-pair/12, standard/hint-pair/13, standard/hint-pair/14, standard/hint-pair/15, standard/hint-pair/16, standard/hint-pair/17, standard/hint-pair/18, standard/hint-pair/19, standard/hint-pair/2, standard/hint-pair/20, standard/hint-pair/21, standard/hint-pair/22, standard/hint-pair/23, standard/hint-pair/3, standard/hint-pair/4, standard/hint-pair/5, standard/hint-pair/6, standard/hint-pair/7, standard/hint-pair/8, standard/hint-pair/9 | `{"extension": "9be6bc890573", "family": "00f63e27b66d", "family_version": 2, "instructions": {"s1": "f50944ac3cee", "s2": "f876c3f7667b", "s3": "2d7cb3998e00", "s4": "4e6e6a88154a"}, "policies": "f14b72812c98", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/solo-pair/0, standard/solo-pair/1, standard/solo-pair/10, standard/solo-pair/11, standard/solo-pair/12, standard/solo-pair/13, standard/solo-pair/14, standard/solo-pair/15, standard/solo-pair/16, standard/solo-pair/17, standard/solo-pair/18, standard/solo-pair/19, standard/solo-pair/2, standard/solo-pair/20, standard/solo-pair/21, standard/solo-pair/22, standard/solo-pair/23, standard/solo-pair/3, standard/solo-pair/4, standard/solo-pair/5, standard/solo-pair/6, standard/solo-pair/7, standard/solo-pair/8, standard/solo-pair/9 | `{"extension": "9be6bc890573", "family": "00f63e27b66d", "family_version": 2, "instructions": {"s1": "403c57faea21"}, "policies": "f14b72812c98", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |

## Load and cost (estimates)

Estimate: 4 characters per input token; repeat the instruction, JSON briefing and seat files once per simulated world request (at least once per model seat). Excludes scripted seats, system prompts, replies, history and output tokens. Requests are not measured model turns.

| Level / arm | Per-seat max calls / briefing chars | Mean estimated tokens | $1 / $5 / $15 per M |
|---|---|---|---|
| standard / team-pair | s1: 12/58, s2: 12/58, s3: 12/58, s4: 13/58 | 49147 | $0.04915 / $0.24574 / $0.73720 |
| standard / team-pair-fullrecord | s1: 12/58, s2: 12/58, s3: 12/58, s4: 13/58 | 50470 | $0.05047 / $0.25235 / $0.75705 |
| standard / hint-pair | s1: 12/58, s2: 12/58, s3: 12/58, s4: 13/58 | 50715 | $0.05072 / $0.25357 / $0.76072 |
| standard / solo-pair | s1: 43/57 | 42183 | $0.04218 / $0.21091 / $0.63275 |

## Evidence and predictions

[flotilla/docs/seams/handoff.md](file:///Users/petermakhnatch/Developer/flotilla-wt/seams-pair/flotilla/docs/seams/handoff.md)

## Open risks

- NA: easy alone
- NA: separation
- NA: dose response
- NA: one seat is not enough
- NA: power plan

Scripted policy results are not estimates of frontier-model performance.
