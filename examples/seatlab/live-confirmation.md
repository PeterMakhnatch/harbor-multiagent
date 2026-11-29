# Does better team context improve Harbor reward?

None of the 3 original comparisons below established higher native reward across 48 new teams. A later receiver replay isolated a different question: [does the dispatcher use the bay IDs in a peer’s reports?](#do-the-bay-ids-in-a-peers-reports-help-the-dispatcher) It did. This is not a new team reward.

## Does a flag help the dispatcher avoid an unsupported choice?

**No. On these 8 sources, the flag made the decisions worse.** We gave 2 groups of receivers the same reports, local utilities, and task. One group also saw a Boolean for each shipment: did the latest visible report list its highest-utility bay? The flag used no hidden stock information.

| First-reply outcome | Original reports | Same reports plus flags |
|---|---:|---:|
| Chose a top bay absent from the opened report | 10/36 | 25/36 |
| Chose a top bay absent from an unopened shipment's older report | 11/60 | 51/60 |
| Selected a stock-optimal bay, across all shipments | 146/192 | 120/192 |

The flag increased unsupported top choices by **55/96 (57.3 percentage points)**. All 8 worlds moved in that direction. The exact two-sided sign-flip test by world gave **p = 1/128**. The [registered test](https://github.com/PeterMakhnatch/harbor-multiagent/pull/75#issuecomment-7062397891) required fewer unsupported choices and no loss of stock-optimal decisions. Both conditions failed.

An absent bay is not always infeasible: an unopened report can be stale. The stock grader, not the flag, determined which choices were optimal. Four new decisions per format per source produced 64 valid first replies. An independent calculation matched all 384 shipment grades. The 64 direct calls cost **$0.003409728**. No call required a retry.

**Practical use:** keep the original reports for this dispatcher. Do not assume that a flag helps because it is correct. This study tests the final decision on fixed reports, not the reward of a new team. It does not explain why the receiver changed its choice.

[Runnable comparison](replication.md#test-whether-a-receiver-uses-a-visible-conflict) · [All first replies scored, without reply text](results/dispatch-claim-conflicts.json) · [Every charge](results/dispatch-claim-conflicts-cost.json).

### Can the receiver catch a bad shipment before it submits?

**Yes, when the current report is trustworthy.** The receiver can compare its proposed bay with the latest inventory report. If revision 2 excludes that bay, the check selects the best bay the report lists. It does not change a supported proposal. It does nothing without revision 2. It never reads hidden inventory.

| DeepSeek receiver input | Optimal before | Optimal after the check | Incorrect choices repaired | Correct choices lost |
|---|---:|---:|---:|---:|
| Original reports | 146/192 | 156/192 | 10 | 0 |
| Same reports plus flags | 120/192 | 145/192 | 25 | 0 |

The flagged receiver recovered 25 of the 26 decisions it lost **in aggregate**. The unflagged receiver with the same check still did better. Across both groups, the check left all 256 shipments without an opened update alone.

The published record keeps grades, not model reply text. For each reply, the audit enumerates every legal allocation consistent with its recorded grades. It scores the alternatives with the original stock grader. All consistent allocations gave the same counts above. This is a replay result on 8 worlds, not a gain measured in new live teams.

**Why the revision matters:** letting an older report veto the proposal breaks **8–9** previously correct choices in the flagged group and **3–7** in the other group. Even a current report can be false. In a separate scripted control, a false two-bay report turned 4 correct allocations into 4 wrong ones. Use the check for advice when the sender is not trusted.

Run from the checkout root with Python 3.12+. No API key, model, Docker, or third-party package is required:

```sh
python3.12 -BS -m examples.seatlab.dispatch_guard audit --require-gate
python3.12 -BS -m examples.seatlab.dispatch_guard packets
python3.12 -BS -m examples.seatlab.dispatch_guard apply --view dispatch-view.json --draft proposal.json
```

`audit` checks for at least 20 repairs in the flagged group, no lost correct choices, and no edits without a current report. Exit `0` means pass, `1` means fail, `2` means invalid evidence, and `3` means missing or invalid first replies. `packets` replays actual recorded actions from **8 separate native teams**. The check made no edits there: **25/32** optimal before and after. `apply` emits a native dispatch submission, not an explanation or a grade. Use `apply --explain` to inspect changes before submitting. Use `example` to print a valid view and proposal.

### Run the check on an actual two-seat team

The dispatcher receives only the delivery view and produces one draft. In `raw`, the world receives that draft. In `guarded`, the check can correct the draft before the world receives it. The inventory seat remains independent. Neither seat sees the trial arm in its prompt. The collector keeps the first draft, the actual submission, both view acknowledgments and the stock reward. It never treats an unfinished trial as a loss.

Try both arms without a model or an API key. Use this fork's Python environment and a running Docker daemon:

```sh
root=$(mktemp -d)
mod=examples.seatlab.dispatch_guard
python -m "$mod.reference_command" commands > "$root/seats.json"
for arm in raw guarded; do
  python -m "$mod.live" stage "$root/910099-$arm" --seed 910099 --arm "$arm"
  python -m "$mod.live" run "$root/910099-$arm" --seat-commands "$root/seats.json"
done
python -m "$mod.live_report" collect "$root" --seeds 910099 \
  --episodes 8 --condition reordered --out "$root/native.json"
python3.12 -BS -m "$mod.live_report" report "$root/native.json"
```

The reference inventory copies its bulletins. The reference dispatcher selects its favorite bay before the check. This control tests the integration, not model skill. Supply two trusted seat commands instead to test your own agents. A command reads one JSON frame with `schema` and `prompt` on stdin and returns one JSON object with `text` on stdout. Only explicitly named environment variables reach that command. Model credentials do not belong in the task or the result.

On seed 910099, these 2 native teams shipped **3/8** and **8/8** orders to the best available bay. The check corrected 5 choices in the dispatcher's draft. To reproduce the comparison without Docker, pass the [two recorded teams](results/dispatch-commit-control.json) to `live_report report`. One pair does not pass the model study's statistical test.

For paid commands, verify spending separately from the team result. The public cost reader rebuilds both seat prompts from their native views. It matches the original model proposals, not the dispatcher's corrected submissions. It recomputes the charge from input, cached input and output tokens. An unpriced call leaves the total unknown.

```sh
python -m "$mod.live_cost_export" "$root/native.json" "$journal" \
  --registration "$registration_sha256" --out "$root/charges.json"
python3.12 -BS -m "$mod.live_cost" "$root/native.json" "$root/charges.json" \
  --ledger-pin "$printed_sha256"
```

Use the export command only with the registered OpenRouter journal format. It opens the journal read-only. Publish the two JSON files, not the journal. The public check requires no network or credentials. A digest binds the published files; it is not the provider's signature.

Use a fresh directory per team. Supply every registered seed to `collect`, including failed runs. The report compares **separate teams** by seed for the native reward. It separately grades both possible submissions of **the same draft** to count repairs and damage. `report --require-gain` requires a complete cohort, positive paired mean gain, a one-sided sign test at 0.05 or below, and no correct draft broken by the check. `report` exits `3` when any team lacks a native reward.

### Result with independent MiMo teams

Across **16 matched seeds**, the raw teams made **115/128** optimal shipments. The guarded teams made **121/128**. The guarded team scored higher on 3 seeds, lower on 0 and the same on 13. The paired gain was 4.69 percentage points. The prespecified one-sided sign test gave **p = 0.125**. The study did **not** establish a team reward improvement.

The recorded drafts answer a narrower question without model variance. Both groups proposed 256 shipments in total. The check corrected **6** wrong choices and broke **0** correct ones on those exact drafts. Only the 3 corrections in the guarded arm reached the live world. Neither inventory group sent a false current report. Do not infer that the check is safe with a misleading teammate.

All **32 native first attempts** completed, and all **64 paid calls** have known charges. The model was `xiaomi/mimo-v2.6-flash`, served by `cohere/fp8`. The total was **$0.005226816**. The reader binds each charge to the native sender or receiver’s original proposal.

```sh
mod=examples.seatlab.dispatch_guard
r=examples/seatlab/results/dispatch-native-commit
python3.12 -BS -m "$mod.live_report" report "$r.json" \
  --pin dc4e2a608293fc3f52b9e381666930e4fbc7cfdfc3ad510ecafbd64b17e1f6fd
python3.12 -BS -m "$mod.live_cost" "$r.json" "$r-cost.json" \
  --ledger-pin a76ef5ca3341f084ad2003818692098a7250ee22955e0a31bbf5c68b6298ea5d
```

[Native outcomes and drafts](results/dispatch-native-commit.json) · [Itemized token counts and charges](results/dispatch-native-commit-cost.json). No participant sessions, Docker, or API keys are needed to reproduce these numbers.

### What failed in those 32 teams?

The inventory agents sent correct current reports for all 256 shipments. Of the 23 wrong first proposals, **6** named a bay the current report ruled out. The other **17** named an available bay, but the dispatcher’s own utilities ranked the other available bay higher. The deployed check detects only the first kind. The issue was not a missing message in this cohort.

Run `python3.12 -BS -m examples.seatlab.dispatch_guard.incidents "$r.json"` to classify all drafts. Add `--phase submitted` to classify the actual commitments. Add `--case 912001 raw 0` to inspect one miss: the report listed B and C, the dispatcher valued C more, and it chose B. The output keeps the evidence available at decision time separate from evidence only the scorer sees.

As an offline comparison, ranking the options in the actual current reports changes **233/256** optimal first proposals to **256/256**. This is a task-specific reference policy, **not a new team result**. Without a current report, the reference keeps the draft. With a false report, the same rule can break a correct decision. The report counts both repairs and damage instead of assigning blame from a failed stock reward alone.

### When can the dispatcher skip its model call?

**On 16 new matched warehouse worlds, the hybrid used half as many paid calls and made 11 more optimal shipments.** Inventory still ran MiMo on both arms. The hybrid replaced the dispatch call only when every shipment had a current report. It ranked the reported bays by the dispatcher's own utilities. It never received the true stock.

| On the 16 worlds per arm | Two MiMo seats | MiMo inventory + dispatch router |
|---|---:|---:|
| Optimal shipments | 117/128 | 128/128 |
| Paid calls | 32 | 16 |
| Metered USD | 0.002872064 | 0.001472864 |

Each arm received its own first-attempt team on the same seed. The hybrid won on 8 worlds, tied on 8, and lost on 0. The [registered test](results/dispatch-routed-registration.json) required no loss on any seed, fewer actual calls, lower cost, and no missing teams or charges. All conditions passed. Both arms used `xiaomi/mimo-v2.6-flash` on the same `cohere/fp8` route. The 48 paid calls cost **$0.004344928** combined. The measured saving was **48.7%** on this workload.

**Use this only when the reports are trustworthy.** All 256 current reports were true on this cohort. Completeness and revision numbers do not establish truth. Missing or stale reports fall back to the receiver model. Separate native controls exercised both fallback paths. Neither the savings nor the score increase is an estimate for other tasks.

The [native results and itemized provider charges](results/dispatch-routed-native.json) can be verified without keys, Docker, or Harbor:

```sh
python3.12 -BS -m examples.seatlab.dispatch_guard.routing \
  examples/seatlab/results/dispatch-routed-native.json \
  --pin f65424896a5942d967689254f0c261e62c43a3406babbf47aac7d0433d2f9f92 --require-gate
```

To try the hybrid with your own seat commands, stage the existing `examples.seatlab.dispatch_guard.live` runner with `--arm routed`. Use `raw` for the ordinary two-model team. Keep the same native task, seed, and model route.

### Did the flag make every favorite more attractive?

No general increase was established. When the peer already listed the favorite, the original receiver chose it **94/96** times. The flagged receiver chose it **96/96** times. That left little room for a gain. The 8-world test gave **p = 1** for that difference.

When the report excluded the favorite, choices of that favorite rose from **21/96 to 76/96**. Choices of the best bay the report *did* list fell from **58/96 to 17/96**. These are decisions from the same 64 replies, not another sample. The counts locate the change; they do not identify its cause.

[Follow-up rule, recorded before the breakdown](https://github.com/PeterMakhnatch/harbor-multiagent/pull/75#issuecomment-7062915556) · [Counts by world and report status](results/dispatch-favorite-strata.json). Two independent decoders agreed on all 384 choices. No new model or container ran.

## Can a third agent choose between two proposed answers?

**Check whether either proposal can succeed before adding a reviewer.** On scheduling, not one of the 48 proposed times booked the meeting. On Dispatch, the reviewer recovered most of the available gain, but it did not reliably select the same proposal after we reversed their order.

Two real receivers had independently answered each of 32 original inputs. Where their answers differed, a fresh DeepSeek reviewer saw the same input and both proposals. We tested each display order twice. Identical proposals required no call. We scored the chosen proposal with the original task, not with a model judge.

| Measure | Scheduling | Dispatch |
|---|---:|---:|
| Sources with different proposals | 17/24 | 3/8 |
| Same proposal chosen with the same display order | 16/34 | 6/6 |
| Same proposal chosen after reversing display order | 36/68 | 8/12 |
| Correct units from a uniform choice, in expectation | 0/24 meetings | 34/48 shipments |
| Correct units with the reviewer, averaged over 4 selections | 0/24 | 35.5/48 |
| Highest possible grade from selecting whole proposals | 0/24 | 36/48 |

Neither task passed the [registered rule](https://github.com/PeterMakhnatch/harbor-multiagent/pull/75#issuecomment-7061395832): 80% agreement after reversal and a grade no worse than a uniform choice. On Dispatch world `6804`, all 4 reviewers chose the second proposal on the screen. Reversing the order reversed the answer. The other 2 disputed Dispatch worlds always selected the better proposal. On scheduling, even repeated calls in the *same* order often disagreed. Variation alone does not establish an order bias.

The 80 new reviewer calls cost **$0.004044552**. All returned valid first replies. The comparisons share calls and cover only 3 scheduling worlds and 8 Dispatch worlds. These are receiver decisions on fixed team evidence, not new Harbor team rewards.

[Run the same check on your own two receivers](replication.md#let-a-third-agent-select-between-two-receivers) · [Per-source decisions, grades, and costs](results/public-peer-choice-live.json) · [Cost log](https://github.com/PeterMakhnatch/harbor-multiagent/pull/75#issuecomment-7061479840).

## Naming changed shipment reports

**The names changed what the team read. The native reward improvement did not pass the registered test.**

Each Dispatch Handoff team had two real DeepSeek seats. Inventory submitted two revisions for each of six shipments. Dispatch could open two current reports before selecting a bay for every shipment. Both arms saw the number of changed reports. Only the named arm saw which shipment reports changed. The final decision call saw the opened reports, not the notice.

| First-attempt result across eight worlds | Count only | Count and names |
|---|---:|---:|
| Completed native teams | 8/8 | 8/8 |
| Reads that opened a changed report | 6/16 | 16/16 |
| Reads where the best bay actually changed | 3/16 | 11/16 |
| Optimal shipment decisions | 31/48 | 36/48 |
| Mean native team reward | 0.6458 | 0.7500 |

The paired reward increased by **10.42 percentage points**. Five worlds improved, one declined, and two tied. The one-sided exact sign test gave **p = 7/64 (0.1094)**. The [registration](https://github.com/PeterMakhnatch/harbor-multiagent/pull/73#issuecomment-7058189600) required all eight pairs, a positive mean, and p ≤ 0.05. The study did not establish a reward gain. It did not establish equivalence either.

The arms used independent model calls on matched worlds. Neither inventory seat made a source-copy error. The 48 shipments per arm are not 48 independent teams. For a harness with a two-read limit, the evidence supports naming revisions to direct reads. It does not support promising a higher team score.

The [native receipt](https://github.com/PeterMakhnatch/harbor-multiagent/blob/0cfaab3f21/examples/seatlab/results/attention-confirmation-live.json) contains each world and turn. The [cost record](https://github.com/PeterMakhnatch/harbor-multiagent/pull/74#issuecomment-7058608137) lists each team's token-priced cost. All 48 calls settled at **$0.004705728** in total. No trial was replaced.

An [earlier shipment study](https://github.com/PeterMakhnatch/harbor-multiagent/pull/66) also favored names: 38/72 versus 49/72 optimal decisions. It used six other worlds, with two repetitions each. We did not pool those results with the new worlds.

For the same changed-report notice on a second native task, see [Flotilla scheduling](calendar-notice-result.md).

The earlier [2/24 → 17/24 result](https://github.com/PeterMakhnatch/harbor-multiagent/pull/72) tested a different intervention. A scheduler saw or did not see two actual answers from its teammate. Those were replay decisions, not native team rewards.

## Two answers about meeting times

Each live Flotilla scheduler chose two times to ask about. Its teammate received both questions and sent its availability through the native message channel. The final scheduler saw either both answers or neither. It selected a meeting time in both arms.

| First-attempt result across eight calendar worlds | Answers withheld | Answers visible |
|---|---:|---:|
| Completed native teams | 8/8 | 8/8 |
| Teams that asked about the only mutually available time | 0/8 | 0/8 |
| Answers correct about the peer's availability | 10/16 | 15/16 |
| Teams that booked a mutually available time | 0/8 | 1/8 |

Only world 06 improved. The paired reward increased by **12.5 percentage points**, with seven ties and a one-sided **p = 0.5**. No team asked about the only time both participants could attend. The one successful team selected that time without receiving a positive answer about it. In the earlier replay, 6/12 dialogues asked about the shared time, and the very same dialogue fed both final conditions. Here every question and answer came from a new team. The two studies do not isolate a model or task difference.

The [native receipts](results/live-confirmation.json) include the 48 calendar calls. All settled at **$0.001984539**. Neither this result nor the shipment result below established that the answer effect transfers across tasks.

## Two answers about shipment eligibility

The dispatcher asked whether a specific bay was eligible for each of two shipments. Inventory answered both questions. Only the visible arm included the answers in the final decision context. The agents used a host-scoped channel for this exchange. The native verifier scored the bay choices against final inventory.

| First-attempt result across eight new worlds | Answers withheld | Answers visible |
|---|---:|---:|
| Completed native teams | 8/8 | 8/8 |
| Answers correct against final stock | 15/16 | 16/16 |
| Optimal shipment decisions | 25/48 | 22/48 |
| Mean native team reward | 0.5208 | 0.4583 |

The paired reward changed by **−6.25 percentage points**. One world improved, four declined, and three tied. The one-sided sign test for a gain gave **p = 31/32 (0.9688)**. All answers delivered to the final decision call were correct. That was not sufficient to increase team reward in this sample. This does not establish that delivering answers generally hurts.

**What failed after delivery?** In a post-hoc check, inventory said “no” to 11 visible questions. Dispatch still chose that exact bay for that shipment 7 times. All 11 negative answers were true. Seven of the 16 visible questions concerned a bay whose eligibility had changed. This locates a concrete failure without attributing intent. The next live test should ask whether showing a conflicting answer again before submission improves the native reward.

The [world and turn receipts](https://github.com/PeterMakhnatch/harbor-multiagent/blob/faf0a5bf61/examples/seatlab/results/dispatch-answer-transfer.json) cover 16 native teams and 96 choices. The [cost record](https://github.com/PeterMakhnatch/harbor-multiagent/pull/76#issuecomment-7058634259) accounts for all 64 calls: **$0.005766912**. No registered team was replaced.

## Do the bay IDs in a peer’s reports help the dispatcher?

**Yes, on these 8 native Dispatch worlds.** We kept each inventory submission, the dispatcher’s own utility tables, and its 2 opened revisions fixed. One arm showed the actual bay IDs. The other replaced only those IDs with `?`. Each shown prompt matched the one used by the original native dispatcher.

| Outcome from fresh first replies | IDs masked | IDs shown |
|---|---:|---:|
| Optimal shipments | 52/96 | 68/96 |
| Feasible shipments | 52/96 | 81/96 |
| Optimal among shipments with an opened revision | 14/32 | 22/32 |
| Optimal among shipments without an opened revision | 38/64 | 46/64 |

The model made 2 first replies per arm per world. Each reply covered 6 shipments. Showing IDs gained 16 optimal choices: 5 worlds improved, 3 tied, and none declined. The registered minimum was 12 choices. The exact test swapped both replies and all shipments together by world. Its one-sided p-value was **8/256 = 1/32**.

The 4 unopened shipments still had initial reports. The result does not show that their final revisions reached the receiver. A simple receiver that picked the highest-utility bay in the latest visible report scored 44/48 with IDs. The same receiver picked by utility alone with IDs masked and scored 26/48. These controls used one choice per shipment, not a new model draw.

**Harness implication:** preserve action IDs when shortening reports. A message count cannot tell a dispatcher which bay the sender listed. This test changed the receiver input only. It did not rerun inventory, measure live exchange, or establish a team reward gain. The [calendar replay](calendar-notice-result.md#did-the-receiver-use-the-peers-actual-start-ids) tests the same question on a different task. We did not pool their results.

[Registration](https://github.com/PeterMakhnatch/harbor-multiagent/pull/75#issuecomment-7060559857) · [Native source and no-key controls](https://github.com/PeterMakhnatch/harbor-multiagent/pull/75#issuecomment-7060590629) · [First-reply receipt](results/dispatch-peer-payload-replay.json) · [32 direct charges: $0.001948416 total, 0 holds](https://github.com/PeterMakhnatch/harbor-multiagent/pull/75#issuecomment-7060705269).

To check the world test, token costs, and prompt commitments without credentials:

```sh
python3.12 -BS examples/seatlab/dispatch_payload_score.py --receipt examples/seatlab/results/dispatch-peer-payload-replay.json
```

## Give another receiver one real Dispatch input

You can use 8 native Dispatch worlds without the original trial folders, a Harbor install, Docker, or an API key. Start in this fork checkout with Python 3.12 or later:

```sh
work=$(mktemp -d)
python3.12 -BS -m examples.seatlab.dispatch_peer_case check
python3.12 -BS -m examples.seatlab.dispatch_peer_case prompt --world 6801 --arm shown > "$work/6801.shown.txt"
```

Give the receiver only the file contents. Use `Answer only with JSON.` as its system instruction. Use `--arm masked` to hide the peer’s bay IDs. The shipment aliases, utilities, read choices, and number of bays in each report stay fixed. Assign a different world to each worker (`6801` through `6808`). Keep the scorer and the fixture outside the receiver’s environment.

Save the receiver’s first reply unchanged, then score it in a separate process:

```sh
python3.12 -BS -m examples.seatlab.dispatch_peer_case score --world 6801 < "$work/6801.reply.json"
```

The reader checks the [public source commitments](results/dispatch-peer-sources.json) before it releases a prompt. For these 8 worlds, the public generator reproduces the inventory seat’s **actual submitted rows**, not just a plausible inventory. Both prompt hashes must also match. The score evaluates a new receiver against the stock task. It does not create a native team trial.

**Use this evidence to decide whether another model call is worth buying.** A [16-world follow-up on Peter’s fork](https://github.com/PeterMakhnatch/harbor-multiagent/blob/42b686c7dd4b379da9c3503f5f8e511bac61c0ed/examples/seatlab/native-model-results.md#does-ranking-the-peers-reported-options-improve-team-reward) separates native teams, fixed-input receivers, and selective correction. Ranking reports left native reward unchanged at 70/96 optimal choices in both groups. A second receiver kept all six disputed choices; the free rule recovered five optimal choices on these proposals. [Run the comparison on one public input or your own native trial.](https://github.com/PeterMakhnatch/harbor-multiagent/blob/42b686c7dd4b379da9c3503f5f8e511bac61c0ed/examples/seatlab/replication.md#compare-receivers-on-one-real-dispatch-decision)

## Reproduce the comparison without a model

The [native receipt](results/live-confirmation.json) covers 48 distinct teams, 96 live seats, and 160 settled calls. The total token-priced cost was **$0.012457179**. The [process receipt](results/live-confirmation-process.json) gives question, answer, read, and action counts. Both files exclude private prompts and trial paths.

From a checkout of the fork's `experiments/seatlab-live-confirmation` branch, run:

```sh
python3.12 -S examples/seatlab/confirmation_summary.py
```

Add `--json` for exact fractions, paired world scores, and missing-reward bounds. The command reads the published receipt. It does not start containers, use an API key, or install a package. The bounds are not a confidence interval.

Each world contributed a new team per arm. Treatment ran first in alternate worlds. The order was balanced, not randomized. Each sign test assumes the two arms are exchangeable within a world under the null. Do not pool the tasks or treat shipments from one team as independent trials.
