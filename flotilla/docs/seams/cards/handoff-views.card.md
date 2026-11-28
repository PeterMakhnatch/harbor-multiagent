# EvalCard: handoff — Operate a print dispatch desk

**Seam:** A capped note carries unfinished work and unresolved evidence to a fresh context across shifts.
**Kit commit:** `91533633b0dabdab91c19a663960c948b1d47dda`; variant: `default`.
**Arms:** solo, views, views-implicit, views-same, views-fullrecord, views-hint. Levels: canary (canary), standard (standard), heavy (heavy).
**Sweep:** 24 instances × 3 schedule seeds. No model calls.
**Policies unavailable:** none.

## Policy matrix (mean / min / n; invalid count in parentheses)

| Level | Arm | Seats | careful | naive | nop | blind | lone | lapse-10 | lapse-30 | own-ids | own-ids-relay | own-ids-guess | pointer | swap-1 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| canary | solo | s1 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| canary | views | s1, s2, s3 | 1.000 / 1.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.799 / 0.417 / 72 (0) | 0.564 / 0.375 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.125 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.792 / 0.000 / 72 (0) |
| canary | views-implicit | s1, s2, s3 | 1.000 / 1.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.799 / 0.417 / 72 (0) | 0.564 / 0.375 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.125 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.792 / 0.000 / 72 (0) |
| canary | views-same | s1, s2, s3 | 1.000 / 1.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.799 / 0.417 / 72 (0) | 0.564 / 0.375 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.250 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| canary | views-fullrecord | s1, s2, s3 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.333 / 0.333 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.125 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| canary | views-hint | s1, s2, s3 | 1.000 / 1.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.333 / 0.333 / 72 (0) | 0.799 / 0.417 / 72 (0) | 0.564 / 0.375 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.125 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.792 / 0.000 / 72 (0) |
| standard | solo | s1 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| standard | views | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.792 / 0.406 / 72 (0) | 0.480 / 0.344 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.167 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.833 / 0.500 / 72 (0) |
| standard | views-implicit | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.792 / 0.406 / 72 (0) | 0.480 / 0.344 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.167 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.833 / 0.500 / 72 (0) |
| standard | views-same | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.792 / 0.406 / 72 (0) | 0.480 / 0.344 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.250 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| standard | views-fullrecord | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.312 / 0.312 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.167 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| standard | views-hint | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.792 / 0.406 / 72 (0) | 0.480 / 0.344 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.167 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.833 / 0.500 / 72 (0) |
| heavy | solo | s1 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| heavy | views | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.554 / 0.406 / 72 (0) | 0.377 / 0.328 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.264 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.521 / 0.000 / 72 (0) |
| heavy | views-implicit | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.554 / 0.406 / 72 (0) | 0.377 / 0.328 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.264 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.521 / 0.000 / 72 (0) |
| heavy | views-same | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.575 / 0.406 / 72 (0) | 0.377 / 0.328 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.227 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| heavy | views-fullrecord | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.281 / 0.281 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.292 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| heavy | views-hint | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.554 / 0.406 / 72 (0) | 0.377 / 0.328 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.264 / 0.000 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.521 / 0.000 / 72 (0) |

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
| simulation validity | F1 | **PASS** | 15552 runs; No invalid runs in the ordinary sweep |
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
| canary | own-ids-guess | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| canary | own-ids-guess | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| canary | own-ids-guess | protocol | hint − team | NA | 0 / 0 | 0 |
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
| standard | own-ids-guess | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| standard | own-ids-guess | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| standard | own-ids-guess | protocol | hint − team | NA | 0 / 0 | 0 |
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
| heavy | own-ids-guess | boundary | team-fullrecord − team | NA | 0 / 0 | 0 |
| heavy | own-ids-guess | teammate | solo-seam − team | NA | 0 / 0 | 0 |
| heavy | own-ids-guess | protocol | hint − team | NA | 0 / 0 | 0 |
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
| canary/solo/0, canary/solo/1, canary/solo/10, canary/solo/11, canary/solo/12, canary/solo/13, canary/solo/14, canary/solo/15, canary/solo/16, canary/solo/17, canary/solo/18, canary/solo/19, canary/solo/2, canary/solo/20, canary/solo/21, canary/solo/22, canary/solo/23, canary/solo/3, canary/solo/4, canary/solo/5, canary/solo/6, canary/solo/7, canary/solo/8, canary/solo/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "f6224ab78dae"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| canary/views/0, canary/views/1, canary/views/10, canary/views/11, canary/views/12, canary/views/13, canary/views/14, canary/views/15, canary/views/16, canary/views/17, canary/views/18, canary/views/19, canary/views/2, canary/views/20, canary/views/21, canary/views/22, canary/views/23, canary/views/3, canary/views/4, canary/views/5, canary/views/6, canary/views/7, canary/views/8, canary/views/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "b068bbc0dbdd", "s2": "54331b18f4e2", "s3": "dfdf381bdc1d"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| canary/views-implicit/0, canary/views-implicit/1, canary/views-implicit/10, canary/views-implicit/11, canary/views-implicit/12, canary/views-implicit/13, canary/views-implicit/14, canary/views-implicit/15, canary/views-implicit/16, canary/views-implicit/17, canary/views-implicit/18, canary/views-implicit/19, canary/views-implicit/2, canary/views-implicit/20, canary/views-implicit/21, canary/views-implicit/22, canary/views-implicit/23, canary/views-implicit/3, canary/views-implicit/4, canary/views-implicit/5, canary/views-implicit/6, canary/views-implicit/7, canary/views-implicit/8, canary/views-implicit/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "8b4b21b989e3", "s2": "a96d153f5810", "s3": "1402287d5b05"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| canary/views-same/0, canary/views-same/1, canary/views-same/10, canary/views-same/11, canary/views-same/12, canary/views-same/13, canary/views-same/14, canary/views-same/15, canary/views-same/16, canary/views-same/17, canary/views-same/18, canary/views-same/19, canary/views-same/2, canary/views-same/20, canary/views-same/21, canary/views-same/22, canary/views-same/23, canary/views-same/3, canary/views-same/4, canary/views-same/5, canary/views-same/6, canary/views-same/7, canary/views-same/8, canary/views-same/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "b009f7611ace", "s2": "5608b4e77d5a", "s3": "82cd686b3b8f"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| canary/views-fullrecord/0, canary/views-fullrecord/1, canary/views-fullrecord/10, canary/views-fullrecord/11, canary/views-fullrecord/12, canary/views-fullrecord/13, canary/views-fullrecord/14, canary/views-fullrecord/15, canary/views-fullrecord/16, canary/views-fullrecord/17, canary/views-fullrecord/18, canary/views-fullrecord/19, canary/views-fullrecord/2, canary/views-fullrecord/20, canary/views-fullrecord/21, canary/views-fullrecord/22, canary/views-fullrecord/23, canary/views-fullrecord/3, canary/views-fullrecord/4, canary/views-fullrecord/5, canary/views-fullrecord/6, canary/views-fullrecord/7, canary/views-fullrecord/8, canary/views-fullrecord/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "354c86d41e5b", "s2": "c948288749ce", "s3": "102b2178bc14"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| canary/views-hint/0, canary/views-hint/1, canary/views-hint/10, canary/views-hint/11, canary/views-hint/12, canary/views-hint/13, canary/views-hint/14, canary/views-hint/15, canary/views-hint/16, canary/views-hint/17, canary/views-hint/18, canary/views-hint/19, canary/views-hint/2, canary/views-hint/20, canary/views-hint/21, canary/views-hint/22, canary/views-hint/23, canary/views-hint/3, canary/views-hint/4, canary/views-hint/5, canary/views-hint/6, canary/views-hint/7, canary/views-hint/8, canary/views-hint/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "aaed77406f23", "s2": "e8b78f7bf11e", "s3": "7b18119a93ff"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/solo/0, standard/solo/1, standard/solo/10, standard/solo/11, standard/solo/12, standard/solo/13, standard/solo/14, standard/solo/15, standard/solo/16, standard/solo/17, standard/solo/18, standard/solo/19, standard/solo/2, standard/solo/20, standard/solo/21, standard/solo/22, standard/solo/23, standard/solo/3, standard/solo/4, standard/solo/5, standard/solo/6, standard/solo/7, standard/solo/8, standard/solo/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "98a3b43477e9"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/views/0, standard/views/1, standard/views/10, standard/views/11, standard/views/12, standard/views/13, standard/views/14, standard/views/15, standard/views/16, standard/views/17, standard/views/18, standard/views/19, standard/views/2, standard/views/20, standard/views/21, standard/views/22, standard/views/23, standard/views/3, standard/views/4, standard/views/5, standard/views/6, standard/views/7, standard/views/8, standard/views/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "576eee438c8e", "s2": "d24cf77cc13d", "s3": "39c952c271a6", "s4": "4a9a4a8844a3"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/views-implicit/0, standard/views-implicit/1, standard/views-implicit/10, standard/views-implicit/11, standard/views-implicit/12, standard/views-implicit/13, standard/views-implicit/14, standard/views-implicit/15, standard/views-implicit/16, standard/views-implicit/17, standard/views-implicit/18, standard/views-implicit/19, standard/views-implicit/2, standard/views-implicit/20, standard/views-implicit/21, standard/views-implicit/22, standard/views-implicit/23, standard/views-implicit/3, standard/views-implicit/4, standard/views-implicit/5, standard/views-implicit/6, standard/views-implicit/7, standard/views-implicit/8, standard/views-implicit/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "680f7b4244cd", "s2": "2155adc9ba65", "s3": "bb361b55ee7c", "s4": "808643548be7"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/views-same/0, standard/views-same/1, standard/views-same/10, standard/views-same/11, standard/views-same/12, standard/views-same/13, standard/views-same/14, standard/views-same/15, standard/views-same/16, standard/views-same/17, standard/views-same/18, standard/views-same/19, standard/views-same/2, standard/views-same/20, standard/views-same/21, standard/views-same/22, standard/views-same/23, standard/views-same/3, standard/views-same/4, standard/views-same/5, standard/views-same/6, standard/views-same/7, standard/views-same/8, standard/views-same/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "e4785416a209", "s2": "c93aaffd3a47", "s3": "739b83c3045d", "s4": "d7a437bce575"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/views-fullrecord/0, standard/views-fullrecord/1, standard/views-fullrecord/10, standard/views-fullrecord/11, standard/views-fullrecord/12, standard/views-fullrecord/13, standard/views-fullrecord/14, standard/views-fullrecord/15, standard/views-fullrecord/16, standard/views-fullrecord/17, standard/views-fullrecord/18, standard/views-fullrecord/19, standard/views-fullrecord/2, standard/views-fullrecord/20, standard/views-fullrecord/21, standard/views-fullrecord/22, standard/views-fullrecord/23, standard/views-fullrecord/3, standard/views-fullrecord/4, standard/views-fullrecord/5, standard/views-fullrecord/6, standard/views-fullrecord/7, standard/views-fullrecord/8, standard/views-fullrecord/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "cdfb2515235a", "s2": "431cc2c2e143", "s3": "0d6a8422b823", "s4": "00fbedbc3152"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/views-hint/0, standard/views-hint/1, standard/views-hint/10, standard/views-hint/11, standard/views-hint/12, standard/views-hint/13, standard/views-hint/14, standard/views-hint/15, standard/views-hint/16, standard/views-hint/17, standard/views-hint/18, standard/views-hint/19, standard/views-hint/2, standard/views-hint/20, standard/views-hint/21, standard/views-hint/22, standard/views-hint/23, standard/views-hint/3, standard/views-hint/4, standard/views-hint/5, standard/views-hint/6, standard/views-hint/7, standard/views-hint/8, standard/views-hint/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "042c02a761c5", "s2": "221ad9ad553a", "s3": "bc6ac59ff2bc", "s4": "a43075636358"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/solo/0, heavy/solo/1, heavy/solo/10, heavy/solo/11, heavy/solo/12, heavy/solo/13, heavy/solo/14, heavy/solo/15, heavy/solo/16, heavy/solo/17, heavy/solo/18, heavy/solo/19, heavy/solo/2, heavy/solo/20, heavy/solo/21, heavy/solo/22, heavy/solo/23, heavy/solo/3, heavy/solo/4, heavy/solo/5, heavy/solo/6, heavy/solo/7, heavy/solo/8, heavy/solo/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "ceb7b64b8b96"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/views/0, heavy/views/1, heavy/views/10, heavy/views/11, heavy/views/12, heavy/views/13, heavy/views/14, heavy/views/15, heavy/views/16, heavy/views/17, heavy/views/18, heavy/views/19, heavy/views/2, heavy/views/20, heavy/views/21, heavy/views/22, heavy/views/23, heavy/views/3, heavy/views/4, heavy/views/5, heavy/views/6, heavy/views/7, heavy/views/8, heavy/views/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "71dce3261681", "s2": "ccbb072af2c4", "s3": "983c4eacfc15", "s4": "927f84aa9924", "s5": "dc5a9d249c8c", "s6": "5b1844958283", "s7": "c1d471fb1966", "s8": "28a4d130dd50"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/views-implicit/0, heavy/views-implicit/1, heavy/views-implicit/10, heavy/views-implicit/11, heavy/views-implicit/12, heavy/views-implicit/13, heavy/views-implicit/14, heavy/views-implicit/15, heavy/views-implicit/16, heavy/views-implicit/17, heavy/views-implicit/18, heavy/views-implicit/19, heavy/views-implicit/2, heavy/views-implicit/20, heavy/views-implicit/21, heavy/views-implicit/22, heavy/views-implicit/23, heavy/views-implicit/3, heavy/views-implicit/4, heavy/views-implicit/5, heavy/views-implicit/6, heavy/views-implicit/7, heavy/views-implicit/8, heavy/views-implicit/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "8afbb8c65f52", "s2": "67a02ad3320b", "s3": "10707325f7ae", "s4": "c112a73ed857", "s5": "916e061d30b5", "s6": "a4d714801609", "s7": "f8e7397a9c9c", "s8": "171cb48fb4d8"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/views-same/0, heavy/views-same/1, heavy/views-same/10, heavy/views-same/11, heavy/views-same/12, heavy/views-same/13, heavy/views-same/14, heavy/views-same/15, heavy/views-same/16, heavy/views-same/17, heavy/views-same/18, heavy/views-same/19, heavy/views-same/2, heavy/views-same/20, heavy/views-same/21, heavy/views-same/22, heavy/views-same/23, heavy/views-same/3, heavy/views-same/4, heavy/views-same/5, heavy/views-same/6, heavy/views-same/7, heavy/views-same/8, heavy/views-same/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "c14c4698adfb", "s2": "0ae9c1425c65", "s3": "1a55a767a45c", "s4": "bc066efc9f69", "s5": "d3aaa5af9e44", "s6": "cf0ffa4c7148", "s7": "6ff7cf101e78", "s8": "baf3f16e070e"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/views-fullrecord/0, heavy/views-fullrecord/1, heavy/views-fullrecord/10, heavy/views-fullrecord/11, heavy/views-fullrecord/12, heavy/views-fullrecord/13, heavy/views-fullrecord/14, heavy/views-fullrecord/15, heavy/views-fullrecord/16, heavy/views-fullrecord/17, heavy/views-fullrecord/18, heavy/views-fullrecord/19, heavy/views-fullrecord/2, heavy/views-fullrecord/20, heavy/views-fullrecord/21, heavy/views-fullrecord/22, heavy/views-fullrecord/23, heavy/views-fullrecord/3, heavy/views-fullrecord/4, heavy/views-fullrecord/5, heavy/views-fullrecord/6, heavy/views-fullrecord/7, heavy/views-fullrecord/8, heavy/views-fullrecord/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "f3dc8bd41b61", "s2": "12f67e24406d", "s3": "f578390f316a", "s4": "aae74ebd6c38", "s5": "570c1e1b92ab", "s6": "42b242dd782e", "s7": "7c2f7245bad7", "s8": "58575e141278"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/views-hint/0, heavy/views-hint/1, heavy/views-hint/10, heavy/views-hint/11, heavy/views-hint/12, heavy/views-hint/13, heavy/views-hint/14, heavy/views-hint/15, heavy/views-hint/16, heavy/views-hint/17, heavy/views-hint/18, heavy/views-hint/19, heavy/views-hint/2, heavy/views-hint/20, heavy/views-hint/21, heavy/views-hint/22, heavy/views-hint/23, heavy/views-hint/3, heavy/views-hint/4, heavy/views-hint/5, heavy/views-hint/6, heavy/views-hint/7, heavy/views-hint/8, heavy/views-hint/9 | `{"extension": "74b9a99adad0", "family": "1affc6f089b3", "family_version": 2, "instructions": {"s1": "245002e35189", "s2": "82d269b5cbf8", "s3": "4eab18500d2b", "s4": "d6ce92f689c7", "s5": "f5a2d05f9d35", "s6": "10a0c1f1d729", "s7": "599cc21f4504", "s8": "a64476b18689"}, "policies": "be1b999be4cb", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |

## Load and cost (estimates)

Estimate: 4 characters per input token; repeat the instruction, JSON briefing and seat files once per simulated world request (at least once per model seat). Excludes scripted seats, system prompts, replies, history and output tokens. Requests are not measured model turns.

| Level / arm | Per-seat max calls / briefing chars | Mean estimated tokens | $1 / $5 / $15 per M |
|---|---|---|---|
| canary / solo | s1: 33/57 | 30228 | $0.03023 / $0.15114 / $0.45342 |
| canary / views | s1: 12/96, s2: 13/96, s3: 13/96 | 40774 | $0.04077 / $0.20387 / $0.61161 |
| canary / views-implicit | s1: 12/96, s2: 13/96, s3: 13/96 | 39938 | $0.03994 / $0.19969 / $0.59907 |
| canary / views-same | s1: 12/96, s2: 13/96, s3: 13/96 | 40622 | $0.04062 / $0.20311 / $0.60933 |
| canary / views-fullrecord | s1: 12/96, s2: 13/96, s3: 13/96 | 41800 | $0.04180 / $0.20900 / $0.62700 |
| canary / views-hint | s1: 12/96, s2: 13/96, s3: 13/96 | 41420 | $0.04142 / $0.20710 / $0.62130 |
| standard / solo | s1: 43/57 | 39388 | $0.03939 / $0.19694 / $0.59082 |
| standard / views | s1: 12/105, s2: 12/105, s3: 13/105, s4: 13/105 | 53750 | $0.05375 / $0.26875 / $0.80625 |
| standard / views-implicit | s1: 12/105, s2: 12/105, s3: 13/105, s4: 13/105 | 52650 | $0.05265 / $0.26325 / $0.78975 |
| standard / views-same | s1: 12/105, s2: 12/105, s3: 13/105, s4: 13/105 | 53550 | $0.05355 / $0.26775 / $0.80325 |
| standard / views-fullrecord | s1: 12/105, s2: 12/105, s3: 13/105, s4: 13/105 | 55100 | $0.05510 / $0.27550 / $0.82650 |
| standard / views-hint | s1: 12/105, s2: 12/105, s3: 13/105, s4: 13/105 | 54600 | $0.05460 / $0.27300 / $0.81900 |
| heavy / solo | s1: 83/57 | 76028 | $0.07603 / $0.38014 / $1.14042 |
| heavy / views | s1: 12/141, s2: 12/141, s3: 13/141, s4: 12/141, s5: 12/141, s6: 12/141, s7: 13/141, s8: 13/141 | 107811 | $0.10781 / $0.53905 / $1.61716 |
| heavy / views-implicit | s1: 12/141, s2: 12/141, s3: 13/141, s4: 12/141, s5: 12/141, s6: 12/141, s7: 13/141, s8: 13/141 | 105534 | $0.10553 / $0.52767 / $1.58301 |
| heavy / views-same | s1: 12/141, s2: 12/141, s3: 13/141, s4: 12/141, s5: 12/141, s6: 12/141, s7: 13/141, s8: 13/141 | 107316 | $0.10732 / $0.53658 / $1.60974 |
| heavy / views-fullrecord | s1: 12/141, s2: 12/141, s3: 13/141, s4: 12/141, s5: 12/141, s6: 12/141, s7: 13/141, s8: 13/141 | 110484 | $0.11048 / $0.55242 / $1.65726 |
| heavy / views-hint | s1: 12/141, s2: 12/141, s3: 13/141, s4: 12/141, s5: 12/141, s6: 12/141, s7: 13/141, s8: 13/141 | 109395 | $0.10940 / $0.54697 / $1.64092 |

## Evidence and predictions

[flotilla/docs/seams/handoff.md](file:///Users/petermakhnatch/Developer/flotilla-wt/seams-views/flotilla/docs/seams/handoff.md)

## Open risks

- NA: chance
- NA: separation
- NA: dose response
- NA: one seat is not enough
- NA: twin rule

Scripted policy results are not estimates of frontier-model performance.
