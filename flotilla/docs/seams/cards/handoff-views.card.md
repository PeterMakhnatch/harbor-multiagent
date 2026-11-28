# EvalCard: handoff — Operate a print dispatch desk

**Seam:** A capped note carries unfinished work and unresolved evidence to a fresh context across shifts.
**Kit commit:** `231b107b638120784976da58ec0f51d09dd7818d`; variant: `default`.
**Arms:** solo, views, views-implicit, views-same, views-fullrecord, views-hint. Levels: canary (canary), standard (standard), heavy (heavy).
**Sweep:** 24 instances × 3 schedule seeds. No model calls.
**Policies unavailable:** none.

## Policy matrix (mean / min / n; invalid count in parentheses)

| Level | Arm | Seats | careful | naive | nop | blind | lone | lapse-10 | lapse-30 | own-ids | own-ids-relay | pointer | swap-1 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| canary | solo | s1 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| canary | views | s1, s2, s3 | 1.000 / 1.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.887 / 0.458 / 72 (0) | 0.688 / 0.375 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.833 / 0.000 / 72 (0) |
| canary | views-implicit | s1, s2, s3 | 1.000 / 1.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.887 / 0.458 / 72 (0) | 0.688 / 0.375 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.833 / 0.000 / 72 (0) |
| canary | views-same | s1, s2, s3 | 1.000 / 1.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.887 / 0.458 / 72 (0) | 0.688 / 0.375 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| canary | views-fullrecord | s1, s2, s3 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.333 / 0.333 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| canary | views-hint | s1, s2, s3 | 1.000 / 1.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.887 / 0.458 / 72 (0) | 0.688 / 0.375 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.833 / 0.000 / 72 (0) |
| standard | solo | s1 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| standard | views | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.741 / 0.375 / 72 (0) | 0.546 / 0.312 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.875 / 0.000 / 72 (0) |
| standard | views-implicit | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.741 / 0.375 / 72 (0) | 0.546 / 0.312 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.875 / 0.000 / 72 (0) |
| standard | views-same | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.741 / 0.375 / 72 (0) | 0.546 / 0.312 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| standard | views-fullrecord | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.312 / 0.312 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| standard | views-hint | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.741 / 0.375 / 72 (0) | 0.546 / 0.312 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.875 / 0.000 / 72 (0) |
| heavy | solo | s1 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| heavy | views | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.633 / 0.422 / 72 (0) | 0.432 / 0.297 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.438 / 0.000 / 72 (0) |
| heavy | views-implicit | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.633 / 0.422 / 72 (0) | 0.432 / 0.297 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.438 / 0.000 / 72 (0) |
| heavy | views-same | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.633 / 0.422 / 72 (0) | 0.411 / 0.297 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| heavy | views-fullrecord | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.281 / 0.281 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| heavy | views-hint | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.633 / 0.422 / 72 (0) | 0.432 / 0.297 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.438 / 0.000 / 72 (0) |

## Checks

| Check | Standard | Result | Evidence |
|---|---|---|---|
| levels | A5 | **PASS** | All requested dose levels available |
| solvable | A2/B1 | **PASS** | 1296 runs; careful reward = 1 |
| easy alone | A2 | **PASS** | 216 runs; solo careful reward = 1 |
| floor | A3 | **PASS** | 1296 runs; every nop reward ≤ 0.05 |
| chance | A3 | **NA** | No blind/random policy in a team or trap arm |
| separation | A4 | **NA** | No trap/control arms |
| dose response | A5/I1 | **NA** | Needs naive team at canary and heavy |
| one seat is not enough | A3/C1 | **NA** | No applicable policy/arm/level; every lone team reward ≤ 0.5 |
| schedule independence | E3 | **PASS** | 1296 runs; careful scores 1 across 3 schedule seed(s); max within-instance naive spread: 0.0 |
| simulation validity | F1 | **PASS** | 14256 runs; No invalid runs in the ordinary sweep |
| determinism | E1/E2 | **PASS** | 36/36 sample event hashes match |
| no leak | C1/D2 | **PASS** | 432 built tasks; seat views and family QA scanned |
| pairs | A1/D2 | **PASS** | views→views-fullrecord: 72 pairs, max 864 changed chars; fields: s1/instruction, s2/instruction, s3/instruction, s4/instruction, s5/instruction, s6/instruction, s7/instruction, s8/instruction; views→views-hint: 72 pairs, max 536 changed chars; fields: s1/instruction, s2/instruction, s3/instruction, s4/instruction, s5/instruction, s6/instruction, s7/instruction, s8/instruction; views→views-impli… (full evidence in JSON) |
| twin rule | A1 | **NA** | No team or trap arm |
| invalid is not zero | F1 | **PASS** | Budget-limited simulation: stalled=True, invalid=True, reward=None, stalled_seats=['s1'] (a cut-off play is void or a valid result that names the stalled seats, never an unflagged score) |
| canary | A6 | **PASS** | Marker checked in 432 task files and all seat views |
| power plan | A3 | **PASS** | 6 paired comparisons; fixed exact McNemar plan (see table) |

## Three costs (paired reward differences)

Positive means the control scores higher than team; missing arms are NA.

| Level | Policy | Cost | Control − team | Effect | Valid pairs / instances | Excluded |
|---|---|---|---|---|---|---|
| canary | careful | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| canary | careful | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| canary | careful | protocol | hint − team | NA | 0 / 0 | 0 |
| canary | naive | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| canary | naive | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| canary | naive | protocol | hint − team | NA | 0 / 0 | 0 |
| canary | nop | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| canary | nop | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| canary | nop | protocol | hint − team | NA | 0 / 0 | 0 |
| canary | blind | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| canary | blind | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| canary | blind | protocol | hint − team | NA | 0 / 0 | 0 |
| canary | lone | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| canary | lone | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| canary | lone | protocol | hint − team | NA | 0 / 0 | 0 |
| canary | lapse-10 | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| canary | lapse-10 | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| canary | lapse-10 | protocol | hint − team | NA | 0 / 0 | 0 |
| canary | lapse-30 | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| canary | lapse-30 | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| canary | lapse-30 | protocol | hint − team | NA | 0 / 0 | 0 |
| canary | own-ids | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| canary | own-ids | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| canary | own-ids | protocol | hint − team | NA | 0 / 0 | 0 |
| canary | own-ids-relay | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| canary | own-ids-relay | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| canary | own-ids-relay | protocol | hint − team | NA | 0 / 0 | 0 |
| canary | pointer | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| canary | pointer | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| canary | pointer | protocol | hint − team | NA | 0 / 0 | 0 |
| canary | swap-1 | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| canary | swap-1 | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| canary | swap-1 | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | careful | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | careful | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | careful | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | naive | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | naive | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | naive | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | nop | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | nop | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | nop | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | blind | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | blind | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | blind | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | lone | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | lone | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | lone | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | lapse-10 | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | lapse-10 | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | lapse-10 | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | lapse-30 | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | lapse-30 | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | lapse-30 | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | own-ids | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | own-ids | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | own-ids | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | own-ids-relay | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | own-ids-relay | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | own-ids-relay | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | pointer | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | pointer | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | pointer | protocol | hint − team | NA | 0 / 0 | 0 |
| standard | swap-1 | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | swap-1 | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | swap-1 | protocol | hint − team | NA | 0 / 0 | 0 |
| heavy | careful | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| heavy | careful | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| heavy | careful | protocol | hint − team | NA | 0 / 0 | 0 |
| heavy | naive | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| heavy | naive | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| heavy | naive | protocol | hint − team | NA | 0 / 0 | 0 |
| heavy | nop | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| heavy | nop | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| heavy | nop | protocol | hint − team | NA | 0 / 0 | 0 |
| heavy | blind | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| heavy | blind | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| heavy | blind | protocol | hint − team | NA | 0 / 0 | 0 |
| heavy | lone | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| heavy | lone | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| heavy | lone | protocol | hint − team | NA | 0 / 0 | 0 |
| heavy | lapse-10 | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| heavy | lapse-10 | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| heavy | lapse-10 | protocol | hint − team | NA | 0 / 0 | 0 |
| heavy | lapse-30 | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| heavy | lapse-30 | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| heavy | lapse-30 | protocol | hint − team | NA | 0 / 0 | 0 |
| heavy | own-ids | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| heavy | own-ids | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| heavy | own-ids | protocol | hint − team | NA | 0 / 0 | 0 |
| heavy | own-ids-relay | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| heavy | own-ids-relay | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| heavy | own-ids-relay | protocol | hint − team | NA | 0 / 0 | 0 |
| heavy | pointer | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| heavy | pointer | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| heavy | pointer | protocol | hint − team | NA | 0 / 0 | 0 |
| heavy | swap-1 | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| heavy | swap-1 | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| heavy | swap-1 | protocol | hint − team | NA | 0 / 0 | 0 |

## Power plan (scripted stand-ins)

Fixed sample, exact two-sided McNemar, α=0.05, target power 0.8; binary success means reward = 1. The paired reward effect also includes partial credit.
Schedule repeats estimate outcome probabilities; they are not independent instances. The planned n assumes independent new instances, one paired run each.
No-effect and NA cells have no planned n. Plans search up to 1,000 instances. These are sensitivity estimates, not model performance predictions.

| Level | Policy | Control − treatment | Reward effect | Success effect | + / − | Valid pairs / instances | Excluded | Planned n |
|---|---|---|---|---|---|---|---|---|
| canary | lapse-10 | team-fullrecord − team | NA | NA | 0 / 0 | 0 / 0 | 0 | NA |
| canary | lapse-30 | team-fullrecord − team | NA | NA | 0 / 0 | 0 / 0 | 0 | NA |
| standard | lapse-10 | team-fullrecord − team | NA | NA | 0 / 0 | 0 / 0 | 0 | NA |
| standard | lapse-30 | team-fullrecord − team | NA | NA | 0 / 0 | 0 / 0 | 0 | NA |
| heavy | lapse-10 | team-fullrecord − team | NA | NA | 0 / 0 | 0 / 0 | 0 | NA |
| heavy | lapse-30 | team-fullrecord − team | NA | NA | 0 / 0 | 0 / 0 | 0 | NA |

## Versions

| Task(s) | Simulator versions |
|---|---|
| canary/solo/0, canary/solo/1, canary/solo/10, canary/solo/11, canary/solo/12, canary/solo/13, canary/solo/14, canary/solo/15, canary/solo/16, canary/solo/17, canary/solo/18, canary/solo/19, canary/solo/2, canary/solo/20, canary/solo/21, canary/solo/22, canary/solo/23, canary/solo/3, canary/solo/4, canary/solo/5, canary/solo/6, canary/solo/7, canary/solo/8, canary/solo/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "f6224ab78dae"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| canary/views/0, canary/views/1, canary/views/10, canary/views/11, canary/views/12, canary/views/13, canary/views/14, canary/views/15, canary/views/16, canary/views/17, canary/views/18, canary/views/19, canary/views/2, canary/views/20, canary/views/21, canary/views/22, canary/views/23, canary/views/3, canary/views/4, canary/views/5, canary/views/6, canary/views/7, canary/views/8, canary/views/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "c95c25e1c427", "s2": "32a0551cafae", "s3": "d2bc629d15fe"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| canary/views-implicit/0, canary/views-implicit/1, canary/views-implicit/10, canary/views-implicit/11, canary/views-implicit/12, canary/views-implicit/13, canary/views-implicit/14, canary/views-implicit/15, canary/views-implicit/16, canary/views-implicit/17, canary/views-implicit/18, canary/views-implicit/19, canary/views-implicit/2, canary/views-implicit/20, canary/views-implicit/21, canary/views-implicit/22, canary/views-implicit/23, canary/views-implicit/3, canary/views-implicit/4, canary/views-implicit/5, canary/views-implicit/6, canary/views-implicit/7, canary/views-implicit/8, canary/views-implicit/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "d6b322e096fb", "s2": "28191dc4cedd", "s3": "085c79f6a2e8"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| canary/views-same/0, canary/views-same/1, canary/views-same/10, canary/views-same/11, canary/views-same/12, canary/views-same/13, canary/views-same/14, canary/views-same/15, canary/views-same/16, canary/views-same/17, canary/views-same/18, canary/views-same/19, canary/views-same/2, canary/views-same/20, canary/views-same/21, canary/views-same/22, canary/views-same/23, canary/views-same/3, canary/views-same/4, canary/views-same/5, canary/views-same/6, canary/views-same/7, canary/views-same/8, canary/views-same/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "4aa8c40673c1", "s2": "e83b822d620c", "s3": "1aab8a545f5b"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| canary/views-fullrecord/0, canary/views-fullrecord/1, canary/views-fullrecord/10, canary/views-fullrecord/11, canary/views-fullrecord/12, canary/views-fullrecord/13, canary/views-fullrecord/14, canary/views-fullrecord/15, canary/views-fullrecord/16, canary/views-fullrecord/17, canary/views-fullrecord/18, canary/views-fullrecord/19, canary/views-fullrecord/2, canary/views-fullrecord/20, canary/views-fullrecord/21, canary/views-fullrecord/22, canary/views-fullrecord/23, canary/views-fullrecord/3, canary/views-fullrecord/4, canary/views-fullrecord/5, canary/views-fullrecord/6, canary/views-fullrecord/7, canary/views-fullrecord/8, canary/views-fullrecord/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "c51cd75f770d", "s2": "3cb012cd559d", "s3": "f87fdf391d0b"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| canary/views-hint/0, canary/views-hint/1, canary/views-hint/10, canary/views-hint/11, canary/views-hint/12, canary/views-hint/13, canary/views-hint/14, canary/views-hint/15, canary/views-hint/16, canary/views-hint/17, canary/views-hint/18, canary/views-hint/19, canary/views-hint/2, canary/views-hint/20, canary/views-hint/21, canary/views-hint/22, canary/views-hint/23, canary/views-hint/3, canary/views-hint/4, canary/views-hint/5, canary/views-hint/6, canary/views-hint/7, canary/views-hint/8, canary/views-hint/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "f00f62f5328f", "s2": "5360e19ab0b8", "s3": "846ce22b513c"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/solo/0, standard/solo/1, standard/solo/10, standard/solo/11, standard/solo/12, standard/solo/13, standard/solo/14, standard/solo/15, standard/solo/16, standard/solo/17, standard/solo/18, standard/solo/19, standard/solo/2, standard/solo/20, standard/solo/21, standard/solo/22, standard/solo/23, standard/solo/3, standard/solo/4, standard/solo/5, standard/solo/6, standard/solo/7, standard/solo/8, standard/solo/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "98a3b43477e9"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/views/0, standard/views/1, standard/views/10, standard/views/11, standard/views/12, standard/views/13, standard/views/14, standard/views/15, standard/views/16, standard/views/17, standard/views/18, standard/views/19, standard/views/2, standard/views/20, standard/views/21, standard/views/22, standard/views/23, standard/views/3, standard/views/4, standard/views/5, standard/views/6, standard/views/7, standard/views/8, standard/views/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "d185b0e3a3fa", "s2": "e21e85126029", "s3": "c4b1c6f0b160", "s4": "a82f6d105841"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/views-implicit/0, standard/views-implicit/1, standard/views-implicit/10, standard/views-implicit/11, standard/views-implicit/12, standard/views-implicit/13, standard/views-implicit/14, standard/views-implicit/15, standard/views-implicit/16, standard/views-implicit/17, standard/views-implicit/18, standard/views-implicit/19, standard/views-implicit/2, standard/views-implicit/20, standard/views-implicit/21, standard/views-implicit/22, standard/views-implicit/23, standard/views-implicit/3, standard/views-implicit/4, standard/views-implicit/5, standard/views-implicit/6, standard/views-implicit/7, standard/views-implicit/8, standard/views-implicit/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "2a7cddcb3f52", "s2": "7a250d6e494b", "s3": "a11a1458c85c", "s4": "5676c7280d1f"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/views-same/0, standard/views-same/1, standard/views-same/10, standard/views-same/11, standard/views-same/12, standard/views-same/13, standard/views-same/14, standard/views-same/15, standard/views-same/16, standard/views-same/17, standard/views-same/18, standard/views-same/19, standard/views-same/2, standard/views-same/20, standard/views-same/21, standard/views-same/22, standard/views-same/23, standard/views-same/3, standard/views-same/4, standard/views-same/5, standard/views-same/6, standard/views-same/7, standard/views-same/8, standard/views-same/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "244e28c26986", "s2": "5cc51232e235", "s3": "0a5d0ccd8b53", "s4": "6e7075ab81ef"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/views-fullrecord/0, standard/views-fullrecord/1, standard/views-fullrecord/10, standard/views-fullrecord/11, standard/views-fullrecord/12, standard/views-fullrecord/13, standard/views-fullrecord/14, standard/views-fullrecord/15, standard/views-fullrecord/16, standard/views-fullrecord/17, standard/views-fullrecord/18, standard/views-fullrecord/19, standard/views-fullrecord/2, standard/views-fullrecord/20, standard/views-fullrecord/21, standard/views-fullrecord/22, standard/views-fullrecord/23, standard/views-fullrecord/3, standard/views-fullrecord/4, standard/views-fullrecord/5, standard/views-fullrecord/6, standard/views-fullrecord/7, standard/views-fullrecord/8, standard/views-fullrecord/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "e5611112dc24", "s2": "b8269bd9068f", "s3": "a268346412f7", "s4": "b0e090a8a318"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/views-hint/0, standard/views-hint/1, standard/views-hint/10, standard/views-hint/11, standard/views-hint/12, standard/views-hint/13, standard/views-hint/14, standard/views-hint/15, standard/views-hint/16, standard/views-hint/17, standard/views-hint/18, standard/views-hint/19, standard/views-hint/2, standard/views-hint/20, standard/views-hint/21, standard/views-hint/22, standard/views-hint/23, standard/views-hint/3, standard/views-hint/4, standard/views-hint/5, standard/views-hint/6, standard/views-hint/7, standard/views-hint/8, standard/views-hint/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "6735987f854e", "s2": "22a3ba8f479d", "s3": "fc41ad2e03c7", "s4": "ace0a936f422"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/solo/0, heavy/solo/1, heavy/solo/10, heavy/solo/11, heavy/solo/12, heavy/solo/13, heavy/solo/14, heavy/solo/15, heavy/solo/16, heavy/solo/17, heavy/solo/18, heavy/solo/19, heavy/solo/2, heavy/solo/20, heavy/solo/21, heavy/solo/22, heavy/solo/23, heavy/solo/3, heavy/solo/4, heavy/solo/5, heavy/solo/6, heavy/solo/7, heavy/solo/8, heavy/solo/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "ceb7b64b8b96"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/views/0, heavy/views/1, heavy/views/10, heavy/views/11, heavy/views/12, heavy/views/13, heavy/views/14, heavy/views/15, heavy/views/16, heavy/views/17, heavy/views/18, heavy/views/19, heavy/views/2, heavy/views/20, heavy/views/21, heavy/views/22, heavy/views/23, heavy/views/3, heavy/views/4, heavy/views/5, heavy/views/6, heavy/views/7, heavy/views/8, heavy/views/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "87416888d268", "s2": "6bfe853d1d81", "s3": "da8ae88ef021", "s4": "d28cb8de07f7", "s5": "f9bb16e74e77", "s6": "a0d7ca24915a", "s7": "24f91658d3db", "s8": "0741ff18d609"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/views-implicit/0, heavy/views-implicit/1, heavy/views-implicit/10, heavy/views-implicit/11, heavy/views-implicit/12, heavy/views-implicit/13, heavy/views-implicit/14, heavy/views-implicit/15, heavy/views-implicit/16, heavy/views-implicit/17, heavy/views-implicit/18, heavy/views-implicit/19, heavy/views-implicit/2, heavy/views-implicit/20, heavy/views-implicit/21, heavy/views-implicit/22, heavy/views-implicit/23, heavy/views-implicit/3, heavy/views-implicit/4, heavy/views-implicit/5, heavy/views-implicit/6, heavy/views-implicit/7, heavy/views-implicit/8, heavy/views-implicit/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "ada07d5e89fd", "s2": "84ea0f067b6c", "s3": "ae10e73805e8", "s4": "87f093eaf9d6", "s5": "3889bd477b13", "s6": "6fac953a0981", "s7": "9e6cc164eb2b", "s8": "f66f9aed0e34"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/views-same/0, heavy/views-same/1, heavy/views-same/10, heavy/views-same/11, heavy/views-same/12, heavy/views-same/13, heavy/views-same/14, heavy/views-same/15, heavy/views-same/16, heavy/views-same/17, heavy/views-same/18, heavy/views-same/19, heavy/views-same/2, heavy/views-same/20, heavy/views-same/21, heavy/views-same/22, heavy/views-same/23, heavy/views-same/3, heavy/views-same/4, heavy/views-same/5, heavy/views-same/6, heavy/views-same/7, heavy/views-same/8, heavy/views-same/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "c54beaee4bb9", "s2": "7da8a6d1d0f5", "s3": "e2fcc0050c55", "s4": "6cb91eed6e48", "s5": "51ed95d1590e", "s6": "4a0780f72b2b", "s7": "94394f81c27c", "s8": "d334807fa9b4"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/views-fullrecord/0, heavy/views-fullrecord/1, heavy/views-fullrecord/10, heavy/views-fullrecord/11, heavy/views-fullrecord/12, heavy/views-fullrecord/13, heavy/views-fullrecord/14, heavy/views-fullrecord/15, heavy/views-fullrecord/16, heavy/views-fullrecord/17, heavy/views-fullrecord/18, heavy/views-fullrecord/19, heavy/views-fullrecord/2, heavy/views-fullrecord/20, heavy/views-fullrecord/21, heavy/views-fullrecord/22, heavy/views-fullrecord/23, heavy/views-fullrecord/3, heavy/views-fullrecord/4, heavy/views-fullrecord/5, heavy/views-fullrecord/6, heavy/views-fullrecord/7, heavy/views-fullrecord/8, heavy/views-fullrecord/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "f792c3c59861", "s2": "806807a399b6", "s3": "6df9b54062dd", "s4": "bed6db1b77bc", "s5": "6ded07902310", "s6": "84a590024aeb", "s7": "f65e7601c469", "s8": "9f9f31f833c6"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/views-hint/0, heavy/views-hint/1, heavy/views-hint/10, heavy/views-hint/11, heavy/views-hint/12, heavy/views-hint/13, heavy/views-hint/14, heavy/views-hint/15, heavy/views-hint/16, heavy/views-hint/17, heavy/views-hint/18, heavy/views-hint/19, heavy/views-hint/2, heavy/views-hint/20, heavy/views-hint/21, heavy/views-hint/22, heavy/views-hint/23, heavy/views-hint/3, heavy/views-hint/4, heavy/views-hint/5, heavy/views-hint/6, heavy/views-hint/7, heavy/views-hint/8, heavy/views-hint/9 | `{"extension": "5f73b75562fb", "family": "3ec5621bd338", "family_version": 2, "instructions": {"s1": "fe05ed025ae4", "s2": "c34885439862", "s3": "0f58a02ae925", "s4": "eed1d48d271f", "s5": "bf7d5225203b", "s6": "b7e05b916fbb", "s7": "e721a7ff4f9f", "s8": "4332a3ec0a42"}, "policies": "4c025996d30f", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |

## Load and cost (estimates)

Estimate: 4 characters per input token; repeat the instruction, JSON briefing and seat files once per simulated world request (at least once per model seat). Excludes scripted seats, system prompts, replies, history and output tokens. Requests are not measured model turns.

| Level / arm | Per-seat max calls / briefing chars | Mean estimated tokens | $1 / $5 / $15 per M |
|---|---|---|---|
| canary / solo | s1: 33/57 | 30228 | $0.03023 / $0.15114 / $0.45342 |
| canary / views | s1: 12/96, s2: 13/96, s3: 13/96 | 40128 | $0.04013 / $0.20064 / $0.60192 |
| canary / views-implicit | s1: 12/96, s2: 13/96, s3: 13/96 | 39634 | $0.03963 / $0.19817 / $0.59451 |
| canary / views-same | s1: 12/96, s2: 13/96, s3: 13/96 | 40318 | $0.04032 / $0.20159 / $0.60477 |
| canary / views-fullrecord | s1: 12/96, s2: 13/96, s3: 13/96 | 41154 | $0.04115 / $0.20577 / $0.61731 |
| canary / views-hint | s1: 12/96, s2: 13/96, s3: 13/96 | 40774 | $0.04077 / $0.20387 / $0.61161 |
| standard / solo | s1: 43/57 | 39388 | $0.03939 / $0.19694 / $0.59082 |
| standard / views | s1: 12/105, s2: 12/105, s3: 13/105, s4: 13/105 | 52900 | $0.05290 / $0.26450 / $0.79350 |
| standard / views-implicit | s1: 12/105, s2: 12/105, s3: 13/105, s4: 13/105 | 52250 | $0.05225 / $0.26125 / $0.78375 |
| standard / views-same | s1: 12/105, s2: 12/105, s3: 13/105, s4: 13/105 | 53150 | $0.05315 / $0.26575 / $0.79725 |
| standard / views-fullrecord | s1: 12/105, s2: 12/105, s3: 13/105, s4: 13/105 | 54250 | $0.05425 / $0.27125 / $0.81375 |
| standard / views-hint | s1: 12/105, s2: 12/105, s3: 13/105, s4: 13/105 | 53750 | $0.05375 / $0.26875 / $0.80625 |
| heavy / solo | s1: 83/57 | 76028 | $0.07603 / $0.38014 / $1.14042 |
| heavy / views | s1: 12/141, s2: 12/141, s3: 13/141, s4: 12/141, s5: 12/141, s6: 12/141, s7: 13/141, s8: 13/141 | 106128 | $0.10613 / $0.53064 / $1.59192 |
| heavy / views-implicit | s1: 12/141, s2: 12/141, s3: 13/141, s4: 12/141, s5: 12/141, s6: 12/141, s7: 13/141, s8: 13/141 | 104841 | $0.10484 / $0.52421 / $1.57262 |
| heavy / views-same | s1: 12/141, s2: 12/141, s3: 13/141, s4: 12/141, s5: 12/141, s6: 12/141, s7: 13/141, s8: 13/141 | 106524 | $0.10652 / $0.53262 / $1.59786 |
| heavy / views-fullrecord | s1: 12/141, s2: 12/141, s3: 13/141, s4: 12/141, s5: 12/141, s6: 12/141, s7: 13/141, s8: 13/141 | 108801 | $0.10880 / $0.54400 / $1.63201 |
| heavy / views-hint | s1: 12/141, s2: 12/141, s3: 13/141, s4: 12/141, s5: 12/141, s6: 12/141, s7: 13/141, s8: 13/141 | 107712 | $0.10771 / $0.53856 / $1.61568 |

## Evidence and predictions

[flotilla/docs/seams/handoff.md](file:///Users/petermakhnatch/Developer/flotilla-wt/seams-views/flotilla/docs/seams/handoff.md)

## Open risks

- NA: chance
- NA: separation
- NA: dose response
- NA: one seat is not enough
- NA: twin rule

Scripted policy results are not estimates of frontier-model performance.
