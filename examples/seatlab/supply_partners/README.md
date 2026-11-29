# Mindustry Supply: can a new partner deliver the current order?

One participant receives an updated order. Another participant controls the supply route. Only items in the receiving building at the deadline earn reward. A message is not a delivery. This is a second world for the [calendar partner comparison](../partner_native/README.md), not a new agent framework.

Before running a model, use the [two-task message check](../handoff_channel/README.md) to see what a receiver can do alone. On the 36 revised orders, a true “changed” alert permits at most 18 deliveries. One bit identifying the replacement material permits all 36.

## Regression-test a receiving agent without rerunning its teammate

A handoff tape stores the sender's exact message. The pinned task reconstructs the receiver's original observation. Run a new receiver on that tape. The grader compares deliveries, not message wording. It reports each gain, loss, and missing decision. Replay requires Python 3.12. It needs no credentials, Java, Docker, Harbor installation, or network.

From the fork root on branch `seatlab/supply-native-confirm`:

```sh
bench=examples.seatlab.supply_partners
s=examples/seatlab/supply_partners/samples
tape="$s/mimo-handoff.tape.json"
packet="$s/mimo-handoff.grade.json"
packet_pin=sha256:581f4c89f9d76680e8c4506f68181a76b44bc326bae006847995d384b103b8cc
python3.12 -BS -m "$bench" handoff check --tape "$tape" --packet "$packet" --pin "$packet_pin"
python3.12 -BS -m "$bench" handoff witness --tape "$tape" --packet "$packet" --pin "$packet_pin" --id c01-w1-ordinary
```

**Real model example.** MiMo-V2.6-Flash generated 36 messages across 9 public order scenarios. Two receiver prompts used those same messages. The ordinary receiver delivered 35/36 orders. The receiver asked to check the release time delivered 36/36. In the one changed result, both picked copper. A release at tick 150 put **0 copper** in the vault by the deadline; a release at tick 60 put **3 copper** there. The recorded [call counts, settings and cost](samples/mimo-handoff.receipt.json) cover 108 calls and **$0.002546392**. There were no retries or missing responses. This is one change on repeated maps, not evidence of a general prompt advantage. The model turns ran on the host; Mindustry graded the resulting actions. These were not 72 independent Harbor team trials.

**Try another receiver.** `handoff requests --tape "$tape" --pin sha256:34137814dad79ec2d92871e81249da29827643a9caace6682c82841b86a71141` exports `{id,prompt}` rows. Pass only `prompt` to the model. Keep `id` on the host. Record its first reply if valid, as `{id,lane,release_tick}`. Omit an invalid or missing reply. Do not retry it. Save the actions as a JSON array. Then run:

```sh
python3.12 -BS -m "$bench" handoff compare --tape "$tape" --reference "$packet" \
  --pin "$packet_pin" --reference-arm baseline --candidate new-actions.json --out new-grade.json
```

Use the returned pin with `handoff check`. Exit `0` means complete with no paired loss, even if both receivers failed. Exit `1` means at least one paired loss, `2` means invalid input, and `3` means incomplete with no known loss. A pin checks content, not authorship. See `handoff --help` to register new cases or record new messages.

**How scoring works.** The [2,959-byte stock table](samples/conveyor-stock.json) stores both vault snapshots for **all 3,264 legal physical inputs**. It contains measured inventory, not winning actions. The grader still applies each case's private order. Two full JVM sweeps in different request orders matched exactly. The stock and reward also matched 16 earlier Harbor Docker receipts on 3 distinct actions. `handoff grade --engine jvm` bypasses the table. `handoff recapture` compares a fresh shuffled JVM sweep with the pinned table. Both require the pinned game runtime. If the world changes, the table refuses to load.

**Prevent a measured failure.** The receiver can check the latest safe release using only the visible layout, lane and proposed tick:

```sh
python3.12 -BS -m "$bench" handoff deadline --lanes copper graphite lead --lane 0 --release-tick 150
python3.12 -BS -m "$bench" handoff guard --tape "$tape" --reference "$packet" \
  --pin "$packet_pin" --reference-arm baseline --out assisted-grade.json
```

The guard proposes tick 95 instead of 150. It never chooses a material or reads the private order. Across all **29,322** case/lane/tick combinations, it corrected **4,590 late deliveries**, retained all **5,184** original wins, and left all **19,548 wrong-lane actions** unsuccessful. These are exhaustive simulation inputs, not model trials.

On the 72 actual model decisions above, the guard changed only the one late release. Mindustry confirmed the repaired delivery. The raw model score remains 35/36; 36/36 is the tool-assisted score for that arm. The unchanged arm stayed at 36/36. The guard assumes this fixed game version and layout, not an arbitrary conveyor system.

The [scripted tape](samples/handoff-control.tape.json) and [scripted grade](samples/handoff-control.grade.json) provide a negative control. A receiver that ignores the update delivers only 12/36 orders, with 24 paired losses. Its grade pin is `sha256:db93274edcd4f2f7b380b54de4c6a3375d2b357b90652a1ccc20de885721cf0c`. These scripted outcomes are separate from the model comparison.

## Check the replay against real Harbor trials

The two recorded seats submitted the original actions through the normal game interface. The receiver first checked that it saw the expected message and layout. Harbor ran the game and its verifier in **72 fresh two-seat Docker trials**. Both seats finished every trial. All 72 rewards and both inventory snapshots matched the portable grader, including the late delivery. These were playbacks of 72 model decisions, not 72 new model teams.

**Operating cost:** the 72 Docker trials took 13 minutes 27 seconds across 2 workers, excluding the pause between batches. The portable grader rescored all 72 decisions in **113 ms median** across 15 fresh Python processes on the same Mac. Each process read the inputs and wrote a new grade. Neither timing includes model generation. See the [measurements](samples/mimo-handoff.timing.json).

Use Python alone to check the [original native inventory receipts](samples/mimo-handoff.native.json):

```sh
n=examples.seatlab.supply_partners.handoff_native
archive_pin=sha256:905b969476c1e70b66a1ba0fe05620e8ca6c7149f71e1b77de7aa95d4f4d1abe
python3.12 -BS -m "$n" verify --tape "$tape" --packet "$packet" \
  --archive "$s/mimo-handoff.native.json" --pin "$archive_pin"
```

`verify` matches each trial, vault inventory, and reward to the frozen actions. It rejects missing trials, repeated world IDs, and altered stock. It verifies the published receipt bytes, not who created them. The private Harbor outputs contain machine paths. The archive includes their hashes, not their contents.

To reproduce the incident in Docker, use this fork's installed Python environment. Run from the checkout root with the variables above:

```sh
work=$(mktemp -d)
python -m "$n" emit --tape "$tape" --packet "$packet" --grade-pin "$packet_pin" \
  --id c01-w1-ordinary --out "$work/study" > "$work/issued.json"
registration=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["registration_pin"])' "$work/issued.json")
python -m "$n" worklist --study "$work/study" --pin "$registration" --shard 0/1
```

For each listed ticket, run `python -m "$n" run --study "$work/study" --pin "$registration" --ticket TICKET`. Then run `python -m "$n" collect --study "$work/study" --pin "$registration"`. Collection verifies the native configuration, task, both seat results, game receipt, and verifier reward. It counts an unfinished first attempt as missing, not as a failed delivery. No command calls a model.

**Parallel workers:** use `--shard 0/2` and `--shard 1/2` on the same study directory. `--pending` lists tickets no worker claimed. A second `run` for a claimed ticket exits `4` without starting Docker. A worker crash leaves its first attempt visible; do not remove the claim to replace that attempt. Omit `--id` to register the full tape. After complete coverage, `export --study ... --pin ... --tape ... --packet ... --out ...` writes a new portable archive. A selected subset can be collected but cannot be exported as full coverage.

**Qualify a changed game runtime:** `python3.12 -BS -m examples.seatlab.supply_partners.handoff_edges --out "$work/edges"` creates scripted inputs without launching Docker. The default matrix covers both sides of all 270 inventory changes across 18 layout/lane pairs, plus 54 endpoint pairs. Feed its tape and grade to `emit`. The resulting 648 tickets test the simulator boundary; they are not agent performance data.

**Native qualification result:** 648/648 first attempts matched the portable grader. On both sides of each of the 270 stock changes, the vault contained the predicted material and quantity. The 54 opening/closing control pairs also matched. The matrix covers 54 order cases, 18 layout/lane pairs, and 558 distinct physical requests. The 2 Docker workers finished in 3 hours 15 minutes. No trial was retried. These are scripted world checks, not 648 new model evaluations.

To check the [648 native receipts](samples/edge-matrix.native.json) without starting Docker, regenerate the inputs and verify the archive:

```sh
work=$(mktemp -d)
b=examples.seatlab.supply_partners
python3.12 -BS -m "$b.handoff_edges" --out "$work/matrix"
python3.12 -BS -m "$b.handoff_native" verify \
  --tape "$work/matrix/tape.json" --packet "$work/matrix/grade.json" \
  --archive examples/seatlab/supply_partners/samples/edge-matrix.native.json \
  --pin sha256:7ad1ff1542d90c04675ba4fb61a26a2d8667c5d1164006a2b4bca15476e64bd2
```

The reader must report `verified: true`, `full_trials: 648`, and `distinct_physical_requests: 558`. The offline reader took 0.18 seconds on the original Mac. This verifies the saved receipts. It does not replace a new game run when the simulator changes.

## Start here: replay a completed team study

This reads saved vault inventories and recomputes the partner comparison. It needs Python 3.12 or later. It does not need Harbor, Java, Docker, network access after cloning, or a model key.

```sh
git clone --depth 1 --branch seatlab/supply-sender-handoff https://github.com/PeterMakhnatch/harbor-multiagent.git supply-lab
cd supply-lab
samples=examples/seatlab/supply_partners/samples
python3.12 -BS -m examples.seatlab.supply_partners replay \
  --input "$samples/different.outcomes.json" \
  --pin sha256:7c496430f0152d82752959b0ad4302d62fe22bbc9dcfe0a9d3d849a5cb32b931
```

`pairings.home` and `pairings.mixed` give the original and swapped win counts. `contrasts` keeps each role fixed in turn and compares a partner change with unchanged repeats. The sample contains post-trial world IDs, route commands and two inventory snapshots. It contains no chat, private ticket, participant config or model credential. A replay checks the bytes and regrades the saved inventories; it does **not** start new seats or certify who produced a message.

The two [completed packets and their hashes](samples/receipts.sha256) cover 16 native Docker trials on the same revised order. All 16 have a valid native grade and two completed seats. With different encodings, original partners delivered lead 4/4 times. Swapped partners delivered copper or graphite instead, 0/4 wins. With the same encoding, original and swapped partners each won 4/4. These are two repeated scripted controls on **one** map, not independent model observations.

To inspect a single receiver, use `casebook` in place of `replay` in the command above. Select `--receiver 0` or `--receiver 1`. Each row gives the order, chosen lane and material, release tick, inventory at both ticks, and the native reason for the reward. A missing run has `null` measurements. It is not a run in which the receiver chose to do nothing.

## What the task tests

The `orders` participant sees the initial and final requested material. It can send one short message. It cannot see the lane layout or release stock. The `routes` participant sees the initial order, the materials assigned to the three lanes, and any message it has received. It can select one lane and one release tick, or take no action. It never receives a `changed` flag. Each case starts with empty receiving storage. The world samples the real Mindustry inventory at ticks 180 and 360. Only the first sample determines team reward. These ticks measure simulated time, not API latency or how fast a model generates tokens.

There are 54 public cases: 3 initial orders × 3 final orders × 6 lane layouts. The orders cover copper, lead and graphite. A correct guess counts. An accurate report followed by a wrong route loses. The public cases qualify the measurement; they are not a held-out competition set.

**Question, fixed before the control run:** Does this task require information from a partner, and can a partner change the delivery on an otherwise identical map? A task qualifies only if all of these checks pass:

- With no message, the best route policy can win exactly 18/54 on the uniformly weighted catalog. With a truthful final material, it can win 54/54. Check all legal release ticks, not just a sample of scripted decisions.
- The correct early route delivers in all cases. Acting on the initial order wins only the 18 unchanged cases. A wrong route or no release never wins. Release at tick 180 loses, even though the requested stock subsequently reaches storage.
- Two scripted teams use different encodings of the same order. Each original pairing must win on every map. Replacing only the sender or only the receiver must erase every win. Repeat the entire crossed panel in independent worlds. When both teams use the same encoding, all pairings must win in both waves. This last check separates an incompatible convention from a defect caused by swapping labels.

The encodings are author controls, not evidence that models invent or rely on private languages. The two unrestricted participants can use plain language. This world measures a single irreversible handoff. It does not measure construction, long-horizon play, private memory across games or resilience to malicious programs.

## Try the physical controls: no key or Docker

From the fork checkout, use Python 3.12 or later and a JDK 21. Download the stock game once. Do not put the JAR in the task directory. The runtime checks its SHA-256 before starting Java.

```sh
work=$(mktemp -d)
export MINDUSTRY_JAR="$work/server.jar"
curl -fLsS https://github.com/Anuken/Mindustry/releases/download/v160.7/server-release.jar -o "$MINDUSTRY_JAR"
python3.12 -BS -m examples.seatlab.supply_partners qualify --case 0 --case 6
python3.12 -BS -m examples.seatlab.supply_partners qualify
python3.12 -BS -m examples.seatlab.supply_partners audit
```

Set `JAVA_HOME` if `java` on your path is not the JDK. `qualify` starts fresh scripted teams on native maps. `audit` enumerates physical choices, including idle. It groups cases by what the routing participant can distinguish, then selects the best **common** action for each group. It compares that score to the attainable score after a truthful report. It does not call a provider, estimate model performance or claim a message was read.

## Prepare native Harbor participants

Use the fork's normal Python environment for `register`. The two example rosters use stock `oracle` participants, not models. Both solve the task with their original partner. They use different 3-symbol messages. The expected result for each case is 4/4 original-team wins and 0/4 swapped-team wins across 2 waves. With the same roster on both sides, the expected result is 8/8. For a model study, supply two actual rosters and keep the same participant configuration when its partner changes.

```sh
umask 077
samples=examples/seatlab/supply_partners/samples
python -B -m examples.seatlab.supply_partners register \
  --first "$samples/abc.json" --second "$samples/bca.json" \
  --case 6 --out "$work/study" > "$work/issued.json"
pin=$(python -c 'import json,sys; print(json.load(sys.stdin)["registration_sha256"])' < "$work/issued.json")
# Run only these no-model reference teams. Each config is one isolated local trial.
for config in "$work"/study/configs/*.json; do
  harbor trial start -c "$config" || break
done
python -B -m examples.seatlab.supply_partners collect --study "$work/study" --pin "$pin"
```

Each selected case produces 8 configs: 2 sender teams × 2 routing teams × 2 repeats. Registration does not start a model, Docker container or cloud job. Keep the private registration, tickets, configs and native trial directories away from participants. Assign disjoint config files to workers. Use `--root` to collect from separate trusted trial directories. Do not relaunch a missing case under an old ticket and select the best outcome. `collect` prints the report and exits 0 for complete coverage, 1 for unknown results or 2 for invalid evidence. Use the same task files for registration, execution and collection.

The public report compares a partner change to a repeat with the same partner. Missing results remain unknown, not zero. Bounds due to missing data are not confidence intervals. A matching receipt binds the observed task, roster and reward to a registration. It does not authenticate the provider, exclude coordination outside Harbor or prove either participant used the message. Keep hosted harness state separate when testing that claim.

To share outcomes without private trial directories, add `--write-replay "$work/outcomes.json"` to `collect`. Send the new file and its `replay_sha256` separately. `replay --input FILE --pin HASH` preserves the full registered denominator. It cannot recover missing rows or check the original native artifacts on another machine.

## Measured game controls

The [qualification report](samples/qualification.json) covers all 54 cases. The correct policy won 54. The stale policy won all 18 unchanged cases and none of the 36 revised cases. Wrong, idle and late policies each won 0. All 54 late shipments reached the vault **after** the deadline.

In the divergent-encoding panel, unchanged partners won 216/216 and swapped partners won 0/216. With identical encodings, unchanged and swapped partners each won 216/216. There were no repeat disagreements in either panel. These are scripted controls in fresh native worlds, not findings about models.

The [information audit](samples/information.json) measured 3,264 native game actions and scored 29,376 case/action pairs. On every lane, tick 95 was the last release that arrived by tick 180. Releases at ticks 96–180 arrived late. With no message, every routing policy must use the same action for cases with the same view: its best possible score is 18/54 under uniform case weights. A literal final order allows 54/54. Timing or a fixed favorite lane cannot close the gap.

## Sender pilot: does naming the current order first improve delivery?

The baseline sender gets the ordinary order instructions. The other sender gets one extra instruction: **“Name the current order first. If it changed, name what it replaced.”** Both have 160 characters. The receiver, model, action format and world are fixed. The receiver waits for the one message before making its own route decision. This tests handoff content, not whether a polling policy reads a message in time.

Cases `1, 11, 16, 21, 25, 30, 38, 42, 53` cover all 9 order transitions and all 6 layouts. Run both senders twice on each case, against receiver 0 only. This gives **36 first attempts**: 12 revised and 6 unchanged per sender. `sender-worklist` excludes the 36 duplicate receiver configurations from the generic registration. Do not launch all files under `configs/`.

**Decision set before running:** On the 12 revised case/wave pairs, count deliveries gained and lost when the sender changes. Separately, count disagreements across the 12 revised case/sender repeats. Keep the new instruction only if all 36 grades exist, gains minus losses exceed repeat disagreement, and no unchanged-order pair regresses. Two perfect arms are a ceiling, not a prompt improvement. This is a decision on 9 public maps, not a significance test.

Prepare and inspect the study without a model, Docker or a provider key. Use the fork's Python environment.

```sh
umask 077
work=$(mktemp -d)
bench=examples.seatlab.supply_partners
python -B -m "$bench" sender-prepare --out "$work/study" > "$work/issued.json"
pin=$(python -c 'import json,sys; print(json.load(sys.stdin)["registration_sha256"])' < "$work/issued.json")
python -B -m "$bench" sender-worklist --study "$work/study" --pin "$pin" > "$work/worklist.json"
python -B -m "$bench" sender-report --study "$work/study" --pin "$pin"
```

Before the first trial, the last command reports `0/36` observed and exits `1`. It does not fabricate a losing baseline. Keep the study directory, worklist and issued pin private. Keep the checkout, native environment and shared spend ledger fixed for the entire study.

**Paid step, optional.** Assign tickets from the saved worklist in order. Use one new process per ticket. Put at most 2 local Docker trials in progress. The host needs `DEEPSEEK_API_KEY` and `SEATLAB_SPEND_DIR`, the path to the **existing** authorized [SeatLab spend ledger](../visibility/spend.py). Do not create a new ledger to bypass a cap. Do not pass provider keys into the task or rosters. On the operator workstation the launch is:

```sh
# $ticket is one private ticket from worklist.json.
keys run -- /tmp/crucible-docker-slot.sh python -B -m "$bench" sender-run \
  --study "$work/study" --pin "$pin" --ticket "$ticket"
```

On another machine, use the same Python entrypoint with a host secret manager and a local Docker concurrency limit. Use `sender-run`, not `harbor trial start`: it checks the issued config, binds host credentials, and claims the first attempt exclusively. It refuses an unavailable balance before claiming a ticket. After a claim, an error stays an error. Do not reroll it.

Both seats request `deepseek-flash` from DeepSeek direct. They use one JSON turn each, temperature `0.7`, no thinking, and at most 512 output tokens. There are at most 72 calls. At a $0.01 reservation per call, the pilot ceiling is **$0.72**, subject to the shared cap and $1.50 balance floor. The model alias is not a server binary pin. Keep the served identifier with the results.

After any number of trials, run `sender-report` again. Add `--write-replay NEW_FILE` to keep a portable packet. Add `--spend-dir "$SEATLAB_SPEND_DIR"` to reconcile per-seat tokens, estimated USD and unsettled reservations. The report distinguishes a measured loss from a missing or failed turn. File hashes bind local evidence, not provider identity. No live-model result is included in the scripted control packets.

## Provenance

The world and role protocol are new. The dependency is the unmodified [Mindustry v160.7 release](https://github.com/Anuken/Mindustry/releases/tag/v160.7), SHA-256 `f7b899a4038b95b14a824d5f8993984f79d73baa3254c385b6538327f9c0befd`. The repository does not redistribute the JAR. Mindustry has its [own license](https://github.com/Anuken/Mindustry/blob/v160.7/LICENSE). [Olam's Mindustry task](https://github.com/olamlabs/multi-agent-mindustry/tree/1374e46a229c73763a1e46f347f67676ff1b434b) uses the same upstream release. This supply task does not import Olam's scenario, plugin or scores.

The game JAR is pinned; the base image tag and Debian JDK package can change. Record the built image digest and harness version when comparing later studies. This fork distributes the task source, not built images.
