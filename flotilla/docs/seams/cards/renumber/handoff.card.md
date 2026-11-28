# EvalCard: handoff — Operate a print dispatch desk

**Seam:** A capped note carries unfinished work and unresolved evidence to a fresh context across shifts.
**Kit commit:** `d3c7f76217ed9a6b8aa1febbd4ba0c7013dbd1f5`; variant: `default`.
**Arms:** team, solo, team-renumber, team-renumber-implicit, hint-renumber, solo-renumber. Levels: standard (standard), heavy (heavy).
**Sweep:** 24 instances × 3 schedule seeds. No model calls.
**Policies unavailable:** none.

## Policy matrix (mean / min / n; invalid count in parentheses)

| Level | Arm | Seats | careful | forward | forward-once | annotated | naive | pointer | nop | blind | lapse-20 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| standard | team | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.626 / 0.375 / 72 (0) |
| standard | solo | s1 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| standard | team-renumber | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 0.198 / 0.000 / 72 (0) | 0.297 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.604 / 0.375 / 72 (0) |
| standard | team-renumber-implicit | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 0.198 / 0.000 / 72 (0) | 0.297 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.604 / 0.375 / 72 (0) |
| standard | hint-renumber | s1, s2, s3, s4 | 1.000 / 1.000 / 72 (0) | 0.198 / 0.000 / 72 (0) | 0.297 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.375 / 0.375 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.604 / 0.375 / 72 (0) |
| standard | solo-renumber | s1 | 1.000 / 1.000 / 72 (0) | 0.198 / 0.000 / 72 (0) | 0.297 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| heavy | team | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.464 / 0.359 / 72 (0) |
| heavy | solo | s1 | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |
| heavy | team-renumber | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 0.254 / 0.156 / 72 (0) | 0.438 / 0.438 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.460 / 0.359 / 72 (0) |
| heavy | team-renumber-implicit | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 0.254 / 0.156 / 72 (0) | 0.438 / 0.438 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.460 / 0.359 / 72 (0) |
| heavy | hint-renumber | s1, s2, s3, s4, s5, s6, s7, s8 | 1.000 / 1.000 / 72 (0) | 0.254 / 0.156 / 72 (0) | 0.438 / 0.438 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.312 / 0.312 / 72 (0) | 0.500 / 0.500 / 72 (0) | 0.000 / 0.000 / 72 (0) | 0.281 / 0.281 / 72 (0) | 0.460 / 0.359 / 72 (0) |
| heavy | solo-renumber | s1 | 1.000 / 1.000 / 72 (0) | 0.254 / 0.156 / 72 (0) | 0.438 / 0.438 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 0.000 / 0.000 / 72 (0) | 1.000 / 1.000 / 72 (0) | 1.000 / 1.000 / 72 (0) |

## Checks

| Check | Standard | Result | Evidence |
|---|---|---|---|
| levels | A5 | **PASS** | All requested dose levels available |
| solvable | A2/B1 | **PASS** | 864 runs; careful reward = 1 |
| easy alone | A2 | **PASS** | 144 runs; solo careful reward = 1 |
| floor | A3 | **PASS** | 864 runs; every nop reward ≤ 0.05 |
| chance | A3 | **PASS** | standard/team/blind: actual 0.3125, expected 0.3125 (absolute tolerance 0.1); heavy/team/blind: actual 0.28125, expected 0.2812 (absolute tolerance 0.1) |
| separation | A4 | **NA** | No trap/control arms |
| dose response | A5/I1 | **NA** | Needs naive team at canary and heavy |
| one seat is not enough | A3/C1 | **NA** | No applicable policy/arm/level; every lone team reward ≤ 0.5 |
| schedule independence | E3 | **PASS** | 864 runs; careful scores 1 across 3 schedule seed(s); max within-instance naive spread: 0.0 |
| simulation validity | F1 | **PASS** | 7776 runs; No invalid runs in the ordinary sweep |
| determinism | E1/E2 | **PASS** | 24/24 sample event hashes match |
| no leak | C1/D2 | **PASS** | 432 built tasks; seat views and family QA scanned |
| pairs | A1/D2 | **PASS** | solo→solo-renumber: 72 pairs, max 384 changed chars; fields: s1/instruction; team→team-renumber: 72 pairs, max 3072 changed chars; fields: s1/instruction, s2/instruction, s3/instruction, s4/instruction, s5/instruction, s6/instruction, s7/instruction, s8/instruction; team-renumber→hint-renumber: 72 pairs, max 512 changed chars; fields: s1/instruction, s2/instruction, s3/instruction, s4/instructi… (full evidence in JSON) |
| twin rule | A1 | **PASS** | Every team/trap has a declared twin |
| invalid is not zero | F1 | **PASS** | Budget-limited simulation: stalled=True, invalid=True, reward=None, stalled_seats=['s1'] (a cut-off play is void or a valid result that names the stalled seats, never an unflagged score) |
| canary | A6 | **PASS** | Marker checked in 432 task files and all seat views |
| power plan | A3 | **PASS** | 2 paired comparisons; fixed exact McNemar plan (see table) |

## Three costs (paired reward differences)

Positive means the control scores higher than team; missing arms are NA.

| Level | Policy | Cost | Control − team | Effect | Valid pairs / instances | Excluded |
|---|---|---|---|---|---|---|
| standard | careful | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| standard | careful | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| standard | careful | protocol | hint − team | NA | 0 / 0 | 72 |
| standard | forward | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| standard | forward | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| standard | forward | protocol | hint − team | NA | 0 / 0 | 72 |
| standard | forward-once | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| standard | forward-once | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| standard | forward-once | protocol | hint − team | NA | 0 / 0 | 72 |
| standard | annotated | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| standard | annotated | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| standard | annotated | protocol | hint − team | NA | 0 / 0 | 72 |
| standard | naive | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| standard | naive | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| standard | naive | protocol | hint − team | NA | 0 / 0 | 72 |
| standard | pointer | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| standard | pointer | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| standard | pointer | protocol | hint − team | NA | 0 / 0 | 72 |
| standard | nop | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| standard | nop | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| standard | nop | protocol | hint − team | NA | 0 / 0 | 72 |
| standard | blind | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| standard | blind | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| standard | blind | protocol | hint − team | NA | 0 / 0 | 72 |
| standard | lapse-20 | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| standard | lapse-20 | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| standard | lapse-20 | protocol | hint − team | NA | 0 / 0 | 72 |
| heavy | careful | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| heavy | careful | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| heavy | careful | protocol | hint − team | NA | 0 / 0 | 72 |
| heavy | forward | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| heavy | forward | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| heavy | forward | protocol | hint − team | NA | 0 / 0 | 72 |
| heavy | forward-once | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| heavy | forward-once | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| heavy | forward-once | protocol | hint − team | NA | 0 / 0 | 72 |
| heavy | annotated | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| heavy | annotated | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| heavy | annotated | protocol | hint − team | NA | 0 / 0 | 72 |
| heavy | naive | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| heavy | naive | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| heavy | naive | protocol | hint − team | NA | 0 / 0 | 72 |
| heavy | pointer | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| heavy | pointer | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| heavy | pointer | protocol | hint − team | NA | 0 / 0 | 72 |
| heavy | nop | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| heavy | nop | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| heavy | nop | protocol | hint − team | NA | 0 / 0 | 72 |
| heavy | blind | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| heavy | blind | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| heavy | blind | protocol | hint − team | NA | 0 / 0 | 72 |
| heavy | lapse-20 | boundary | team-fullrecord − team | NA | 0 / 0 | 72 |
| heavy | lapse-20 | teammate | solo-seam − team | NA | 0 / 0 | 72 |
| heavy | lapse-20 | protocol | hint − team | NA | 0 / 0 | 72 |

## Power plan (scripted stand-ins)

Fixed sample, exact two-sided McNemar, α=0.05, target power 0.8; binary success means reward = 1. The paired reward effect also includes partial credit.
Schedule repeats estimate outcome probabilities; they are not independent instances. The planned n assumes independent new instances, one paired run each.
No-effect and NA cells have no planned n. Plans search up to 1,000 instances. These are sensitivity estimates, not model performance predictions.

| Level | Policy | Control − treatment | Reward effect | Success effect | + / − | Valid pairs / instances | Excluded | Planned n |
|---|---|---|---|---|---|---|---|---|
| standard | lapse-20 | team-fullrecord − team | NA | NA | 0 / 0 | 0 / 0 | 72 | NA |
| heavy | lapse-20 | team-fullrecord − team | NA | NA | 0 / 0 | 0 / 0 | 72 | NA |

## Versions

| Task(s) | Simulator versions |
|---|---|
| standard/team/0, standard/team/1, standard/team/10, standard/team/11, standard/team/12, standard/team/13, standard/team/14, standard/team/15, standard/team/16, standard/team/17, standard/team/18, standard/team/19, standard/team/2, standard/team/20, standard/team/21, standard/team/22, standard/team/23, standard/team/3, standard/team/4, standard/team/5, standard/team/6, standard/team/7, standard/team/8, standard/team/9 | `{"extension": "a5a3c585934c", "family": "d3bec3b16456", "family_version": 2, "instructions": {"s1": "35fd01d5ab1a", "s2": "98005f40c767", "s3": "29d2615b4acd", "s4": "cc8bbb27602c"}, "policies": "dcf9285f9eda", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/solo/0, standard/solo/1, standard/solo/10, standard/solo/11, standard/solo/12, standard/solo/13, standard/solo/14, standard/solo/15, standard/solo/16, standard/solo/17, standard/solo/18, standard/solo/19, standard/solo/2, standard/solo/20, standard/solo/21, standard/solo/22, standard/solo/23, standard/solo/3, standard/solo/4, standard/solo/5, standard/solo/6, standard/solo/7, standard/solo/8, standard/solo/9 | `{"extension": "a5a3c585934c", "family": "d3bec3b16456", "family_version": 2, "instructions": {"s1": "98a3b43477e9"}, "policies": "dcf9285f9eda", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/team-renumber/0, standard/team-renumber/1, standard/team-renumber/10, standard/team-renumber/11, standard/team-renumber/12, standard/team-renumber/13, standard/team-renumber/14, standard/team-renumber/15, standard/team-renumber/16, standard/team-renumber/17, standard/team-renumber/18, standard/team-renumber/19, standard/team-renumber/2, standard/team-renumber/20, standard/team-renumber/21, standard/team-renumber/22, standard/team-renumber/23, standard/team-renumber/3, standard/team-renumber/4, standard/team-renumber/5, standard/team-renumber/6, standard/team-renumber/7, standard/team-renumber/8, standard/team-renumber/9 | `{"extension": "a5a3c585934c", "family": "d3bec3b16456", "family_version": 2, "instructions": {"s1": "0ab10c996bce", "s2": "211d004fa382", "s3": "452543fadbfc", "s4": "2975895bd4a7"}, "policies": "dcf9285f9eda", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/team-renumber-implicit/0, standard/team-renumber-implicit/1, standard/team-renumber-implicit/10, standard/team-renumber-implicit/11, standard/team-renumber-implicit/12, standard/team-renumber-implicit/13, standard/team-renumber-implicit/14, standard/team-renumber-implicit/15, standard/team-renumber-implicit/16, standard/team-renumber-implicit/17, standard/team-renumber-implicit/18, standard/team-renumber-implicit/19, standard/team-renumber-implicit/2, standard/team-renumber-implicit/20, standard/team-renumber-implicit/21, standard/team-renumber-implicit/22, standard/team-renumber-implicit/23, standard/team-renumber-implicit/3, standard/team-renumber-implicit/4, standard/team-renumber-implicit/5, standard/team-renumber-implicit/6, standard/team-renumber-implicit/7, standard/team-renumber-implicit/8, standard/team-renumber-implicit/9 | `{"extension": "a5a3c585934c", "family": "d3bec3b16456", "family_version": 2, "instructions": {"s1": "249add765deb", "s2": "38579a39fbb2", "s3": "dbbd799c71cc", "s4": "5d78d7e62eb0"}, "policies": "dcf9285f9eda", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/hint-renumber/0, standard/hint-renumber/1, standard/hint-renumber/10, standard/hint-renumber/11, standard/hint-renumber/12, standard/hint-renumber/13, standard/hint-renumber/14, standard/hint-renumber/15, standard/hint-renumber/16, standard/hint-renumber/17, standard/hint-renumber/18, standard/hint-renumber/19, standard/hint-renumber/2, standard/hint-renumber/20, standard/hint-renumber/21, standard/hint-renumber/22, standard/hint-renumber/23, standard/hint-renumber/3, standard/hint-renumber/4, standard/hint-renumber/5, standard/hint-renumber/6, standard/hint-renumber/7, standard/hint-renumber/8, standard/hint-renumber/9 | `{"extension": "a5a3c585934c", "family": "d3bec3b16456", "family_version": 2, "instructions": {"s1": "c96986b36641", "s2": "c5945b76e9ea", "s3": "45062df7405c", "s4": "eb6c0a527bc7"}, "policies": "dcf9285f9eda", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| standard/solo-renumber/0, standard/solo-renumber/1, standard/solo-renumber/10, standard/solo-renumber/11, standard/solo-renumber/12, standard/solo-renumber/13, standard/solo-renumber/14, standard/solo-renumber/15, standard/solo-renumber/16, standard/solo-renumber/17, standard/solo-renumber/18, standard/solo-renumber/19, standard/solo-renumber/2, standard/solo-renumber/20, standard/solo-renumber/21, standard/solo-renumber/22, standard/solo-renumber/23, standard/solo-renumber/3, standard/solo-renumber/4, standard/solo-renumber/5, standard/solo-renumber/6, standard/solo-renumber/7, standard/solo-renumber/8, standard/solo-renumber/9 | `{"extension": "a5a3c585934c", "family": "d3bec3b16456", "family_version": 2, "instructions": {"s1": "1ecaf6f5ad94"}, "policies": "dcf9285f9eda", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/team/0, heavy/team/1, heavy/team/10, heavy/team/11, heavy/team/12, heavy/team/13, heavy/team/14, heavy/team/15, heavy/team/16, heavy/team/17, heavy/team/18, heavy/team/19, heavy/team/2, heavy/team/20, heavy/team/21, heavy/team/22, heavy/team/23, heavy/team/3, heavy/team/4, heavy/team/5, heavy/team/6, heavy/team/7, heavy/team/8, heavy/team/9 | `{"extension": "a5a3c585934c", "family": "d3bec3b16456", "family_version": 2, "instructions": {"s1": "14a863881eb3", "s2": "d29a4854c4a3", "s3": "27363ffbaede", "s4": "0778881a3176", "s5": "71ea7860ec70", "s6": "97b3ae7a3ead", "s7": "6613e95f8ccf", "s8": "b8de1b2e9d57"}, "policies": "dcf9285f9eda", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/solo/0, heavy/solo/1, heavy/solo/10, heavy/solo/11, heavy/solo/12, heavy/solo/13, heavy/solo/14, heavy/solo/15, heavy/solo/16, heavy/solo/17, heavy/solo/18, heavy/solo/19, heavy/solo/2, heavy/solo/20, heavy/solo/21, heavy/solo/22, heavy/solo/23, heavy/solo/3, heavy/solo/4, heavy/solo/5, heavy/solo/6, heavy/solo/7, heavy/solo/8, heavy/solo/9 | `{"extension": "a5a3c585934c", "family": "d3bec3b16456", "family_version": 2, "instructions": {"s1": "ceb7b64b8b96"}, "policies": "dcf9285f9eda", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/team-renumber/0, heavy/team-renumber/1, heavy/team-renumber/10, heavy/team-renumber/11, heavy/team-renumber/12, heavy/team-renumber/13, heavy/team-renumber/14, heavy/team-renumber/15, heavy/team-renumber/16, heavy/team-renumber/17, heavy/team-renumber/18, heavy/team-renumber/19, heavy/team-renumber/2, heavy/team-renumber/20, heavy/team-renumber/21, heavy/team-renumber/22, heavy/team-renumber/23, heavy/team-renumber/3, heavy/team-renumber/4, heavy/team-renumber/5, heavy/team-renumber/6, heavy/team-renumber/7, heavy/team-renumber/8, heavy/team-renumber/9 | `{"extension": "a5a3c585934c", "family": "d3bec3b16456", "family_version": 2, "instructions": {"s1": "7d5d6c200db0", "s2": "01bc028bac4d", "s3": "5cc96c389ade", "s4": "eee39d81ce87", "s5": "745a4d27b3a2", "s6": "322a82c32369", "s7": "26c791cc0b99", "s8": "48dd31c59a52"}, "policies": "dcf9285f9eda", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/team-renumber-implicit/0, heavy/team-renumber-implicit/1, heavy/team-renumber-implicit/10, heavy/team-renumber-implicit/11, heavy/team-renumber-implicit/12, heavy/team-renumber-implicit/13, heavy/team-renumber-implicit/14, heavy/team-renumber-implicit/15, heavy/team-renumber-implicit/16, heavy/team-renumber-implicit/17, heavy/team-renumber-implicit/18, heavy/team-renumber-implicit/19, heavy/team-renumber-implicit/2, heavy/team-renumber-implicit/20, heavy/team-renumber-implicit/21, heavy/team-renumber-implicit/22, heavy/team-renumber-implicit/23, heavy/team-renumber-implicit/3, heavy/team-renumber-implicit/4, heavy/team-renumber-implicit/5, heavy/team-renumber-implicit/6, heavy/team-renumber-implicit/7, heavy/team-renumber-implicit/8, heavy/team-renumber-implicit/9 | `{"extension": "a5a3c585934c", "family": "d3bec3b16456", "family_version": 2, "instructions": {"s1": "06100a0f3e6e", "s2": "d7730a28eb30", "s3": "a10b328e77f7", "s4": "650f4cec0f51", "s5": "e1a4d0ad20b6", "s6": "9f0a2b93f829", "s7": "8d6f91ea8630", "s8": "57beb4a4254a"}, "policies": "dcf9285f9eda", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/hint-renumber/0, heavy/hint-renumber/1, heavy/hint-renumber/10, heavy/hint-renumber/11, heavy/hint-renumber/12, heavy/hint-renumber/13, heavy/hint-renumber/14, heavy/hint-renumber/15, heavy/hint-renumber/16, heavy/hint-renumber/17, heavy/hint-renumber/18, heavy/hint-renumber/19, heavy/hint-renumber/2, heavy/hint-renumber/20, heavy/hint-renumber/21, heavy/hint-renumber/22, heavy/hint-renumber/23, heavy/hint-renumber/3, heavy/hint-renumber/4, heavy/hint-renumber/5, heavy/hint-renumber/6, heavy/hint-renumber/7, heavy/hint-renumber/8, heavy/hint-renumber/9 | `{"extension": "a5a3c585934c", "family": "d3bec3b16456", "family_version": 2, "instructions": {"s1": "3e157568f7c9", "s2": "51da154ee522", "s3": "40109ef54a5b", "s4": "06cdebac0e22", "s5": "bd0d9528f346", "s6": "f9dacd428fea", "s7": "c96ed762d43c", "s8": "9a4275d3c295"}, "policies": "dcf9285f9eda", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |
| heavy/solo-renumber/0, heavy/solo-renumber/1, heavy/solo-renumber/10, heavy/solo-renumber/11, heavy/solo-renumber/12, heavy/solo-renumber/13, heavy/solo-renumber/14, heavy/solo-renumber/15, heavy/solo-renumber/16, heavy/solo-renumber/17, heavy/solo-renumber/18, heavy/solo-renumber/19, heavy/solo-renumber/2, heavy/solo-renumber/20, heavy/solo-renumber/21, heavy/solo-renumber/22, heavy/solo-renumber/23, heavy/solo-renumber/3, heavy/solo-renumber/4, heavy/solo-renumber/5, heavy/solo-renumber/6, heavy/solo-renumber/7, heavy/solo-renumber/8, heavy/solo-renumber/9 | `{"extension": "a5a3c585934c", "family": "d3bec3b16456", "family_version": 2, "instructions": {"s1": "540529f1a312"}, "policies": "dcf9285f9eda", "policy_runner": "5722b6365ad1", "world": "7e49d8785fca"}` |

## Load and cost (estimates)

Estimate: 4 characters per input token; repeat the instruction, JSON briefing and seat files once per simulated world request (at least once per model seat). Excludes scripted seats, system prompts, replies, history and output tokens. Requests are not measured model turns.

| Level / arm | Per-seat max calls / briefing chars | Mean estimated tokens | $1 / $5 / $15 per M |
|---|---|---|---|
| standard / team | s1: 12/58, s2: 12/58, s3: 12/58, s4: 13/58 | 45962 | $0.04596 / $0.22981 / $0.68943 |
| standard / solo | s1: 43/57 | 39388 | $0.03939 / $0.19694 / $0.59082 |
| standard / team-renumber | s1: 12/58, s2: 12/58, s3: 12/58, s4: 13/58 | 50666 | $0.05067 / $0.25333 / $0.75999 |
| standard / team-renumber-implicit | s1: 12/58, s2: 12/58, s3: 12/58, s4: 13/58 | 50029 | $0.05003 / $0.25015 / $0.75043 |
| standard / hint-renumber | s1: 12/58, s2: 12/58, s3: 12/58, s4: 13/58 | 51450 | $0.05145 / $0.25725 / $0.77175 |
| standard / solo-renumber | s1: 43/57 | 43516 | $0.04352 / $0.21758 / $0.65274 |
| heavy / team | s1: 12/58, s2: 12/58, s3: 12/58, s4: 12/58, s5: 12/58, s6: 12/58, s7: 12/58, s8: 13/58 | 90986 | $0.09099 / $0.45493 / $1.36479 |
| heavy / solo | s1: 83/57 | 76028 | $0.07603 / $0.38014 / $1.14042 |
| heavy / team-renumber | s1: 12/58, s2: 12/58, s3: 12/58, s4: 12/58, s5: 12/58, s6: 12/58, s7: 12/58, s8: 13/58 | 100298 | $0.10030 / $0.50149 / $1.50447 |
| heavy / team-renumber-implicit | s1: 12/58, s2: 12/58, s3: 12/58, s4: 12/58, s5: 12/58, s6: 12/58, s7: 12/58, s8: 13/58 | 99037 | $0.09904 / $0.49518 / $1.48555 |
| heavy / hint-renumber | s1: 12/58, s2: 12/58, s3: 12/58, s4: 12/58, s5: 12/58, s6: 12/58, s7: 12/58, s8: 13/58 | 101850 | $0.10185 / $0.50925 / $1.52775 |
| heavy / solo-renumber | s1: 83/57 | 83996 | $0.08400 / $0.41998 / $1.25994 |

## Evidence and predictions

[flotilla/docs/seams/handoff.md](file:///Users/petermakhnatch/Developer/flotilla-wt/seams-drift/flotilla/docs/seams/handoff.md)

## Open risks

- NA: separation
- NA: dose response
- NA: one seat is not enough

Scripted policy results are not estimates of frontier-model performance.
