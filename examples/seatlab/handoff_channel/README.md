# Does this two-seat benchmark need a message?

Use this check before buying model calls. It answers 3 different questions: Can the receiver win alone? How much can an ideal teammate help? Does the message you propose actually carry the needed fact?

The checker compares legal decisions, not message similarity. It returns 2 worlds where the receiver sees identical information but must take different actions, when such a pair exists. A task author can inspect both worlds. The world label is never a policy input.

For a complete worked example, see [which agent missed the goal?](navigation-case-study.md). It links the original team, the diagnosis, the measured fix, and a model-free control. You can run it without an API key.

From the fork root, with Python 3.12 or later:

```sh
p=examples.seatlab.handoff_channel
python3.12 -BS -m "$p" --require-communication supply --revised-only
python3.12 -BS -m "$p" --require-communication --symbols 1,2,3,4,5,6 dispatch
```

No model, provider key, Java, container, or Harbor installation is required.

## What the check found

**Mindustry Supply.** The sender sees the latest order. The receiver sees the old order and the material on each lane. On the 36 revised orders, a perfect “did it change?” alert still permits only **18/36** deliveries. The same 1-bit budget permits **36/36** if it identifies which of the 2 replacement materials to ship. Both seats know the initial order. On *all* 54 orders, a binary channel permits at most **36/54**; 3 symbols permit **54/54**. These are exact limits on uniform cases, not observed LLM success rates.

**Dispatch Handoff.** Inventory sees which 2 of 4 bays are available. Dispatch sees its private ranking of the 4 bays. The goal is to choose the highest-ranked available bay. The balanced panel uses one stock-world seed per availability pair and ranking: **144 one-shipment worlds**. No seed enters a seat's observation. A single “is bay A available?” bit attains the best possible 1-bit score, **90/144**. More than one relevant piece of information is needed for a perfect score.

| Maximum number of distinct messages | 1 (no information) | 2 | 3 | 4 | 5 | 6 |
|---|---:|---:|---:|---:|---:|---:|
| Optimal Dispatch shipments of 144 | 72 | 90 | 104 | 120 | 128 | 144 |

For Supply, each proposed policy uses the sender's native message action and the receiver's native route action at tick 0. The [measured stock table](../supply_partners/README.md#regression-test-a-receiving-agent-without-rerunning-its-teammate) supplies the inventory; the task scores the delivery. Allowing later releases cannot increase the ceiling: the task only rewards the requested material, and tick 0 delivers every lane on these maps.

For Dispatch, the stock world receives a truthful inventory submission. The adapter gives its receiver the local view with the bulletin removed and only the specified symbol from the sender. The stock world accepts the receiver's chosen bay; the unchanged verifier scores it. This is an offline comparison of communication protocols. It does not change the native wire format, launch Harbor containers, or test live agents. The single-shipment panel does not measure revision tracking across a batch.

## A stock game outside Harbor: Farama’s speaker–listener

A finite list of random resets can make a speaker look unnecessary. In [Farama’s simple speaker–listener game](https://mpe2.farama.org/environments/simple_speaker_listener/), only the speaker sees the goal color. The listener sees the positions of the 3 colored landmarks. On 24 ordinary resets, each layout occurred with only 1 goal. A lookup table keyed by the listener’s position data could therefore choose a best move 24 of 24 times, without a message.

We kept those layouts and tested each with all 3 goals. The listener’s private observation stayed byte-identical when the goal changed. We sent each of the 3 stock symbols and tried all 5 legal moves. The simulator supplied both seats’ rewards. No LLM or fitted navigation policy took part.

| Information available to the listener | Ordinary resets: best moves out of 24 | Same layouts, all goals: best moves out of 72 |
|---|---:|---:|
| No information from the speaker | 24 | 51 |
| Best possible 2-symbol code | 24 | 62 |
| Speaker sends the goal color; listener moves toward that landmark | 24 | 72 |

These are best moves in a **three-cycle decision**, not wins in a full episode or evidence that a trained listener memorized seeds. On cycle 1 the listener stays still and receives the symbol. It tries a move on cycle 2 and coasts on cycle 3. The game integrates velocity before applying acceleration. Scoring one cycle earlier would miss the effect of the move. A move is optimal if its stock shared reward equals the largest reward among all 5 moves. The verifier preserves ties.

Run the following from the fork root to verify all **1,440 native rollouts**, or to export the matched worlds for a separate checker. Neither command installs Farama.

```sh
p=examples.seatlab.handoff_channel
python3.12 -BS -m "$p.mpe_panel" --require-contrast \
  --pin sha256:d192e5ce1998e14bf5fab263b4d2a132150878c2160f7e8806a82cf7157b6178
python3.12 -BS -m "$p.mpe_panel" --export matched --out /tmp/mpe-worlds.json
python3.12 -BS -m "$p" --require-communication --symbols 1,2,3 file /tmp/mpe-worlds.json
```

To regenerate the [public observations and rewards](fixtures/mpe-speaker-listener.json), use a separate environment with `mpe2==1.1.1`, `pettingzoo==1.26.1`, `gymnasium==1.4.0`, and `numpy==2.5.5`. Run `SDL_VIDEODRIVER=dummy python -m examples.seatlab.handoff_channel.mpe_capture --out /tmp/mpe-new.json` at the fork root. The collector checks the source hashes of the upstream reset, physics, and reward loop. It consumes the same goal draw on each matched reset and changes only its value. It checks the ordinary reset against the matching goal, including all scores. No packages are needed to read someone else’s receipt.

## Check whether a harness gives away the private goal

**Keep the reward in the evaluator if the experiment is meant to measure communication.** PettingZoo's `last()` returns the previous reward alongside the observation. In this game the reward is the negative squared distance to the target. A listener that receives both fields can compare that number with the 3 visible landmark distances. It does not need the speaker's message. Reward feedback is legitimate for an RL agent; it changes what this particular evaluation measures.

We ran **32 fresh layouts**, each with all 3 goals, through full **25-cycle** native episodes. The navigation rule stayed the same. We changed the listener’s inputs. For the 2 arms without messages, the stock speaker emitted the same symbol for every goal. No actor received the simulator, seed, scorer, or true goal label.

| Listener input | Episodes | Mean terminal reward (closer to 0 is better) | Mean full-episode return |
|---|---:|---:|---:|
| Speaker’s message; no reward | 96 | −0.00167 | −9.297 |
| Previous reward; no informative message | 96 | −0.00167 | −9.297 |
| Neither input; navigate toward the centroid | 96 | −0.39425 | −15.919 |

The reward-only listener identified the private goal on **2,304/2,304** decisions after feedback. It made the **same 2,400 moves** and received the **same rewards** as the communicating listener. Both beat a bound for *any* blind listener on **32/32 layouts**, not just the centroid controller. A separate run used Farama’s unchanged `parallel_env`, ordinary `reset(seed=...)`, and the naturally sampled goal. It reproduced all **2,400 moves' resulting observations and rewards** across 96 full episodes.

Why the bound works: a listener with neither input sees the same geometry for all 3 goals. Its endpoint cannot depend on the goal. For any endpoint, its mean squared distance to the goals equals the goals’ variance around their centroid plus its squared distance to that centroid. Even a listener that can teleport cannot beat the first term. The checker rounds the bound conservatively for the precision of the observations. This argument excludes rendered frames, training feedback, and other channels not present in the actor interface.

```sh
p=examples.seatlab.handoff_channel
python3.12 -BS -m "$p.mpe_feedback_report" --require-gate \
  --pin sha256:aaa3829032d19b6c314b12a76a4ac4dca304e8ec9d9d444089066d68d3a2c63d
python3.12 -BS -m "$p.mpe_feedback_report" --frame 1000 2 message 1
python3.12 -BS -m "$p.mpe_feedback_report" --frame 1000 2 reward 1
```

`--frame` prints only the fields available to that listener on that turn; it omits the seed and goal. To repeat the independent check with Farama installed, run `python -m examples.seatlab.handoff_channel.mpe_natural`. To collect new native episodes, run `python -m examples.seatlab.handoff_channel.mpe_episodes --out /tmp/new-episodes.json`. The [published episode traces](fixtures/mpe-full-feedback.json) include the separate scoring stream. Do not send that file to the actor.

### Run 2 of your own programs as seats

`aec_bridge` connects the existing SeatLab command-seat protocol to 2 unmodified PettingZoo games. Use `speaker-listener` for a cooperative, simultaneous game. Use `tic-tac-toe` for alternating turns, legal action masks, and separate player rewards. The host needs the Farama packages listed above. The seat programs need only their own runtime. The bridge never installs a package or starts a model.

```sh
p=examples.seatlab.handoff_channel
work=$(mktemp -d)
python -m "$p.aec_bridge" run speaker-listener --seed 1000 --profile message \
  --reference --out "$work/episode.json"
python -m "$p.aec_bridge" replay "$work/episode.json"
python -m "$p.aec_bridge" replay "$work/episode.json" --turn 3
```

Replace `--reference` with `--commands seats.json` to use your own programs. The config maps each native role (`speaker_0`, `listener_0`, or `player_1`, `player_2`) to `{"argv":["/absolute/path/to/program"],"env":[]}`. The programs run once per decision, in separate temporary directories. The outer request is one `seatlab.seat-turn/v1` JSON line. Its `prompt` string contains only `game`, `seat`, `observation`, `legal_actions`, and the actor schema. Hash the UTF-8 bytes of that exact string. Reply with `{"text":"..."}`, where `text` contains `{"action":<integer>,"input_sha256":"sha256:<hex>"}`. The [standalone reference program](aec_reference.py) implements this contract.

`message` exposes the delivered symbol, `reward` exposes only the previous reward, and `neither` exposes neither. All 3 retain local motion and landmark positions. For the board game, the seat gets its own board and the legal moves. It never receives the other role's observation, the episode seed, the scorer's receipt, or a terminal prompt. The host recomputes the receipt by resetting the native game and applying each recorded action. It checks the observation, actor input, reward, and termination at every turn. Replay never launches a seat program.

**Checked across the process boundary:** 2 separately configured programs saved the bytes they received. All **159 decisions** on 4 episodes matched the reconstructed actor input, including a 9-move draw. No program received a call after termination. The [cooperative](fixtures/aec-speaker-listener.json) and [competitive](fixtures/aec-board.json) reference episodes can also be replayed directly. These are interface checks, not model results. The host version is for trusted programs. Its temporary directories are not an OS sandbox.

### Run the same games as native, two-seat Harbor tasks

Choose this version to run independent agents in Docker. The game runs in a third container. Each seat has its own Unix socket and the same two commands: `seat-turn observe` and `seat-turn act N`. The seat image contains neither the scorer nor the reference policy. The verifier resets the stock game and replays all actions before it issues a reward. On a partial game it produces no valid grade.

From the fork checkout, create a standalone task and a normal Harbor job. The default job uses two scripted reference seats and makes no model calls. Replace the job’s `participants` to run your own agents.

```sh
p=examples.seatlab.handoff_channel
work=$(mktemp -d)
python -m "$p.aec_pack" create "$work/world" --game speaker-listener --profile message --seed 1000
python -m "$p.aec_pack" job "$work/world" --jobs "$work/jobs" > "$work/job.json"
harbor run -c "$work/job.json"
python -m "$p.aec_receipt" collect "$work/world" "$work"/jobs/* --out "$work/receipt.json"
```

The collector requires a finished first attempt, both registered seats, the expected task bytes, all requested artifacts, and matching verifier outputs. It prints the receipt pin. To check the receipt elsewhere, install the pinned native game packages. `verify` needs neither Harbor nor the original seat programs. For example, this checks one of the [8 published receipts](fixtures/farama-harbor/pins.json):

```sh
s=examples/seatlab/handoff_channel/fixtures/farama-harbor
python -m "$p.aec_receipt" verify "$s/speaker-listener-message-1000.json" \
  --pin sha256:34cbc21396ba386b060a512c5f75a1bb539e95de087e26ed1beed5b0cfe12a9f
```

**Result:** All 8 native Docker trials finished on their first attempt. An independent Mac process reproduced all **314 actions**, native rewards, and 16 terminal callbacks from the Linux receipts. It did not call either player. In the navigation game, both informed conditions finished within 0.1 world units of the target on both seeds. The blind listener missed on both. Both board trials gave player 1 a win and player 2 a loss. The board reset is deterministic; the 2 seeds are not independent performance samples.

The navigation score is `1 / (1 + final squared distance)`. The board score maps the first player's native return to `[0,1]`; it is not a team reward. Each receipt retains the native returns for both roles. These trials qualify the integration and scoring. They do not measure the skill of a language model.

### Change one move and replay the consequences

Use `branch_game` when a stock episode fails and you want to test a different legal move without paying for the same opening again. Specify the role and the zero-based **global** turn. `plan` reconstructs that turn and prints legal choices and a conservative upper bound on new seat calls. `run` records whether each action came from the original prefix, the intervention, a reused response, or a new seat call.

```sh
p=examples.seatlab.handoff_channel
s=examples/seatlab/handoff_channel/fixtures
base="$s/farama-harbor/tic-tac-toe-board-1000.json"
pin=sha256:24b6998ff9af207063541282a90e2c0b3d9293c815cf16efcb523ed5a0e055af
work=$(mktemp -d)
python -m "$p.branch_game" plan "$base" --base-pin "$pin" --turn 0 --seat player_1 --action 7
python -m "$p.branch_game" run "$base" --base-pin "$pin" --turn 0 --seat player_1 --action 7 \
  --mode same-frame --reference --max-calls 8 --out "$work/branch.json"
```

Player 1 originally chose cell `0` and won in 7 moves. Changing only its first move to `7` made player 2 win in 8. Independently changing it to `3` produced a 9-move draw. Both cases use the same subsequent reference policies. These are effects in the specified game and policies, not general claims about the opening.

The default `fresh-suffix` calls the players for all decisions after the edit. `same-history` can hold a response fixed only if that role's previous inputs, own actions, and current input still match. `same-frame` can also reuse an answer when the current private input matches but the history differs. Use it only for a memoryless program or an explicit fixed-response control. None of these modes restores a model’s hidden state, tool sessions, or randomness. Pass `--commands` instead of `--reference` to use trusted seat programs. `--max-calls` stops before the next invocation; it does not refund calls already made.

**Check the change inside Harbor.** `branch_native job` gives each Docker seat only its own pairs of input hashes and actions. The seat asks the live world for its current private input and must match it before acting. A missed decision, an early termination or an unacknowledged final turn invalidates the run. `branch_native collect` binds both returned seat records and the native grade. `branch_native match` checks an exported pair without Harbor or the seat programs:

```sh
case="$s/branch-native/tic-tac-toe-board-1000-0-7"
python -m "$p.branch_native" match "$case.harbor.json" "$base" "$case.branch.json" \
  --base-pin "$pin" --pin sha256:3accbe8c880b06d7c3a1861ae967d2b653ea5b1d5d0bebb6a0745f705d1b9ec7 \
  --native-pin sha256:703eaa4996d212865512a49b951346c91baaf6ab7ded48ac0ed1d813da13667a
```

All [14 first-attempt Docker runs](fixtures/branch-native/cases.json) reproduced the host branch, including all **534 actions** and **28 terminal callbacks**. The panel covers cooperative messages, a hidden message, a receiver movement change, a board loss and a draw. The cases were selected to exercise different behaviors. They do not measure a language model.

**How many new calls does a branch actually need?** We ran every legal single-move alternative on the 8 native source episodes. For each of the 970 alternatives, 4 executions used separate operating-system processes for every requested seat decision. The comparator restarted the game and called both players throughout, except for the manually forced move. All 3 branch modes matched its complete game transcript and both native returns, including the 696 cases where a return changed.

| Execution of the 970 alternatives | Actual seat-program calls |
|---|---:|
| From game reset | 44,578 |
| Reuse only the prefix | 22,224 |
| Also reuse identical role histories | 12,324 |
| Also reuse identical current inputs | 8,635 |

The memoryless controls needed **80.6% fewer calls** in the last mode than from reset. For all 200 edits to hidden speaker messages, the receiver saw no change and `same-frame` required no new call. An actor that keeps hidden session state does not qualify for this comparison. The two board seeds reset to the same board, not two different opening positions.

The [per-alternative files and pins](fixtures/branch-matrix/pins.json) separate the process experiment from an offline deterministic check. To check all 35 board alternatives:

```sh
python -m "$p.branch_matrix" verify "$base" "$s/branch-matrix/tic-tac-toe-board-1000.json" \
  --base-pin "$pin" --pin sha256:26f482bf28b55b32e18a6c4039b523f2ebcbab4fcde9d74ca4f5bac8f0f30ccc
```

### Run real command seats and account for the result

`live_game` runs both programs against private role interfaces inside a stock Harbor job. The trusted programs run on the host. The containers do not get their API keys. Each role entry in `actors.json` has `{"argv":["/absolute/path/to/your-program"],"env":[]}`. Use the exact role names from the task. The process protocol is the same as `aec_bridge`: read one JSON line, answer with the action and the hash of the input. A missing executable stops the launch before Docker starts.

```sh
python -m "$p.live_game" run "$work/world" "$work/live" --commands actors.json
python -m "$p.live_game" collect "$work/world" "$work"/live/jobs/* --out "$work/live.json"
```

**Real model pilot.** We changed the first move of 3 games played by 2 MiMo-V2.6-Flash seats. We held earlier sampled responses fixed only where the current private input was byte-identical at the same seat turn. This checks the effect of an edit with those responses held fixed; it does not predict a new independent team's choices.

| Game and actor interface | Original model calls | Responses reused | Forced moves | New model calls | Original → branch grade |
|---|---:|---:|---:|---:|---:|
| Navigation, symbol visible | 50 | 48 | 1 | 1 | 0.0773 → 0.0773 |
| Navigation, symbol hidden | 50 | 49 | 1 | 0 | 0.0715 → 0.0715 |
| Tic-tac-toe, board visible | 7 | 0 | 1 | 6 | 1 → 1 |

The listener received a different symbol on its second turn in the visible game. A fresh model request returned the same movement. The hidden listener never saw a change. In tic-tac-toe, every subsequent player saw a different board. **All 3 edited transcripts matched a new two-seat Docker trial.** The [registered panel](fixtures/real-game-branch/study.json) records all 114 actual provider calls and $0.001961704 in token charges. An earlier launch failed before either player reached the provider. It is in the panel and cost $0. This is an integration test on 1 navigation layout and 1 board opening, not a model ranking.

**Use it now, without a model or Docker.** With the pinned native game packages, these commands check the real navigation receipts, export a local OpenTelemetry trace, then show the first input field that changed. The trace has one client span per paid request. It contains no prompts, observations, actions, provider tickets or generated text. It does not invent latency for replayed moves. The ledger hashes private provider receipts; it is not a provider-signed invoice.

```sh
p=examples.seatlab.handoff_channel
d=examples/seatlab/handoff_channel/fixtures/real-game-branch/speaker-listener-message
work=$(mktemp -d)
python -m "$p.model_bill" "$d/ledger.json" "$d/original.json" "$d/branch.json" "$d/confirmed.json" \
  --pin sha256:9cf335b76da39b0d6e82e1a2c93a82807c358782d9644e6a85ad71270f4ec49a --otlp "$work/trace.json"
python -m "$p.turn_diff" "$d/original.json" "$d/branch.json" --seat listener_0 \
  --base-pin sha256:e28a5f6aa4c4164212b203c2f0d8d3da852d365bf4497e99f6677d4105f2f178 \
  --pin sha256:6eed549e0341eff46107da3b2fa46216250dc21fe6992679ff62e048be8720b0
```

The [official OpenTelemetry Collector 0.166.0 accepted all 3 traces](fixtures/real-game-branch/collector.json): 114 paid client spans and 3 parent spans. The parent covers only the measured request window, not the full Harbor job.

### Inspect a team decision without running the team again

Download the [standalone HTML report](fixtures/real-game-branch/trace.html) and open it in a browser. It needs no installation, server, or API key. In the **listener_0** section, the received symbol changes from `2` to `0`. The model still chooses movement `4`. Expand the seat’s 25 turns to see which request incurred a charge. The report uses the actual paid replies, not a model-generated explanation.

To build another report, use the pinned game packages described above:

```sh
p=examples.seatlab.handoff_channel
work=$(mktemp -d)
python -m "$p.game_report" --sample board --out "$work/board.html"
```

Use `--sample visible` or `--sample hidden` for navigation. For your own run, use `--directory` with `ledger.json`, `original.json`, `branch.json` and `confirmed.json`, plus `--pin` with the expected ledger digest. The tool verifies both games, both roles, all charges, and the independent Harbor confirmation before it writes the page. By default it shows only the names of changed observation fields. Add `--include-values` to expose their contents. The public sample opts in; the HTML has no scripts or external assets.

### Which teammate needs a different policy?

`role_swap` replaces one player for the whole game. The other player keeps its recorded responses **only while every private input matches byte for byte at the same seat turn**. The game stops at the first unknown input. It reports the changed field, not an invented action or a score. The replacement can use the built-in reference or your own bounded command. This answers a controlled question about one recorded team, not how an independent team would play.

We tried each replacement on two real MiMo navigation games with the same layout. In both games, the MiMo speaker sent the reference signal on all 25 turns. Replacing the speaker changed neither run. Replacing the listener produced the following results without another model request:

| Listener interface | Original score | With reference listener | Reached target after replacement |
|---|---:|---:|---|
| Visible symbol | 0.0773 | 0.9998 | Yes |
| Hidden symbol | 0.0715 | 0.7517 | No |

The fixed listener used only its own private observation. Both original listeners missed the target. Four independent native Harbor jobs reproduced all 200 moves and 8 terminal callbacks. As a negative control, changing the first board-game player produced an unseen board for its opponent; the tool issued **no score**. [Registration and native results](fixtures/role-swap/results.json).

To apply the same replacement to the visible game and match the published Docker confirmation:

```sh
p=examples.seatlab.handoff_channel
f=examples/seatlab/handoff_channel/fixtures
src="$f/real-game-branch/speaker-listener-message/original.json"
base=sha256:e28a5f6aa4c4164212b203c2f0d8d3da852d365bf4497e99f6677d4105f2f178
work=$(mktemp -d)
python -m "$p.role_swap" run "$src" --source-pin "$base" --role listener_0 --out "$work/swap.json"
python -m "$p.role_swap" match "$src" "$work/swap.json" --source-pin "$base" \
  --pin sha256:ebefeb0c01931a8ab393f286e1c16c8b25b674f3f498757a1ac6fe42e3aa98d5 \
  --native "$f/role-swap/speaker-listener-message-listener_0.native.json" \
  --native-pin sha256:254afd96f389d8b26278225063d0346df1cd7727cf75c02ca0d50a376742bb80
```

For your own agent, add `--commands actors.json --max-calls N` to `run`. Only the replacement command receives inputs. Use `verify --reference` to check a built-in-policy claim independently. For a new completed substitution, `job` and `collect` generate and check a separate Harbor playback.

### Did the diagnosis hold on 8 new layouts?

The speaker sent the correct signal **200 times out of 200**. The original MiMo teams reached **0 of 8** targets. Replacing only the listener reached **8 of 8**, with no new model requests. Replacing only the speaker changed no game. This localizes the failure to the listener policy **on these layouts and this prompt**. It does not establish why the model chose a given move.

We registered the 8 seeds, both interventions, a 0.1-unit goal radius, and a minimum gain of 4 goals before running the teams. Each original used 2 actual MiMo-V2.6-Flash seats. Each substitution preserved every private input and recorded action on the held seat. All 16 substitutions matched separate Harbor Docker trials, including native rewards and termination. The 400 original requests cost **$0.006297016**, calculated from provider token receipts. A local concurrent replay crashed after the fourth live team. Recovery retained all 4 original teams and started the remaining 4 only once. No model request was repeated.

[See all 8 routes](fixtures/role-replication/navigation.svg). The violet disk is the goal. The dashed line shows the model listener; the solid line shows the replacement. The listener never sees the reviewer's goal marker.

To verify the [8 first attempts and 24 native trial receipts](fixtures/role-replication/panel.json), use Python 3.12 with the pinned Farama packages above. No Docker, API key, or hosted service is needed. `--require-gate` fails on missing teams, an unidentified listener, a lost baseline success, or fewer than 4 additional goals.

```sh
p=examples.seatlab.handoff_channel
f=examples/seatlab/handoff_channel/fixtures/role-replication/panel.json
pin=sha256:6a3425c5b30b806db791cb0cbc51dd4509d88fbcc02fd70d3cda31f511beb680
SDL_VIDEODRIVER=dummy python -m "$p.navigation_panel" "$f" --pin "$pin" --require-gate
SDL_VIDEODRIVER=dummy python -m "$p.navigation_map" "$f" --pin "$pin" \
  --world 19424013 --turn 8 --out /tmp/turn-8.svg
```

**Did a real team with a new controller reproduce the replay prediction?** [Deployment result, control arms and runnable command seats](navigation-case-study.md).

## Use it on your task

Build one finite panel from the full observations that the 2 roles legally receive and the outcomes of allowed receiver actions. Use the same action ordering on every world. Use `weight: 1` for a uniform population. A `1` in `wins` denotes an accepted outcome; more than one action may win. A world can also be unwinnable. Keep hidden state, case labels, and reference actions out of both observations. JSON objects have sorted keys; array order remains significant. When raw byte order or whitespace is visible to an agent, represent its observation as a string.

```json
{
  "schema": "seatlab.one-way-channel-panel/v1",
  "actions": ["dock_north", "dock_south"],
  "worlds": [
    {"id":"north-open","sender":{"open":"north"},"receiver":{"load":"ready"},"wins":[1,0],"weight":1,"channels":{"selected_dock":0}},
    {"id":"south-open","sender":{"open":"south"},"receiver":{"load":"ready"},"wins":[0,1],"weight":1,"channels":{"selected_dock":1}}
  ]
}
```

```sh
python3.12 -BS -m examples.seatlab.handoff_channel --symbols 1,2 --require-communication file panel.json
```

A named channel must output the same symbol whenever the sender's observation is identical. The checker rejects a channel that uses an unavailable fact. For an example that passes the gate, the receiver alone scores **1/2** and the named channel scores **2/2** above. If you give the receiver the dock name, the gate fails: the message adds nothing. If neither seat sees the dock name, the gate also fails: the missing fact cannot be communicated. These are different defects; see `receiver_only`, `both_views`, and `world_optimal`.

Exit `0` means a valid report. With `--require-communication`, exit `1` means a receiver can win alone or no team can win every world. Invalid inputs or an exact search over budget exit `2`, not an approximate score. A missing conflict pair alone is not proof of solvability: 3 sets of actions can have pairwise overlap without any action shared by all 3.

## Does a high training score survive a change of worlds?

Run the same check separately on the training and held-out worlds. These 2 commands use the same 144 Dispatch seeds and the same task grader. Only the assignment of worlds changes.

```sh
p=examples.seatlab.handoff_channel
python3.12 -BS -m "$p" --split shortcut --symbols 1,6 --require-communication dispatch  # exit 1
python3.12 -BS -m "$p" --split balanced --symbols 1,6 --require-communication dispatch  # exit 0
```

| Constructed split | Best training score with no message | Held-out score of those same optimal policies | Best held-out score after fitting on the answers |
|---|---:|---:|---:|
| Dispatch: top-ranked bay always available in training | 72/72 | 0/72 | 48/72 |
| Dispatch: ranks balanced across both halves | 36/72 | 12–36/72 | 36/72 |
| Supply: 1 revised order per receiver view in training | 18/18 | 0/18 | 18/18 |
| Supply: both revised orders together, hold out layouts | 9/18 | 0–9/18 | 9/18 |

In both Dispatch splits, **each seat sees exactly the same distribution of private observations in both halves**. No sender/receiver observation pair repeats. Counting duplicated observations cannot distinguish the 2 designs. The first rewards “always choose your favorite bay.” In the balanced split neither half permits a perfect score without a message. A 6-symbol protocol can make all 144 shipments. Perfect training still does not prove that a learned protocol generalizes.

For Supply, use `supply --revised-only` instead of `dispatch`. In the shortcut split, a receiver can memorize all 18 layouts and initial orders without asking what changed. Its answers then fail on all 18 held-out orders. The balanced split keeps both alternatives together and holds out 3 of the 6 layouts. A 1-bit protocol can win on both halves. These splits are deliberately constructed controls, **not** claims that the upstream tasks, or any model, failed.

For your own split, use `--split-file split.json` with `file panel.json`. Give the schema `seatlab.one-way-channel-split/v1` and 2 lists of world IDs: `train` and `holdout`. The lists must be nonempty, disjoint, and cover every world exactly once. Each native report includes the complete split for reuse. With either split option, `--require-communication` exits `1` if **either** half can be solved without communication or cannot be solved with both views.

`by_symbols[k].holdout_at_best_train` is the worst and best held-out score among **all** policies tied for the best training score. These are attainable bounds, not a confidence interval. For each sender code, the checker keeps every receiver action tied for the best training reward. On unseen inputs all actions tie. It constructs the 2 extreme policies, reapplies them, and checks each individual native reward where a task adapter exists. `best_holdout_if_refit` instead grants access to the held-out answers. Do not report it as transfer performance.

### Repair an existing split with the fewest changes

Keep the orders, rewards, and private observations unchanged. Change only which orders belong to training. The following command starts from the deliberately flawed Dispatch split. It refuses to publish a replacement unless the best silent receiver wins at most 48 orders on each half.

```sh
work=$(mktemp -d)
p=examples.seatlab.handoff_channel
python3.12 -BS -m "$p.repair_split" --split shortcut --max-silent 48 \
  --out "$work/split.json" dispatch
python3.12 -BS -m "$p" --symbols 1 --split-file "$work/split.json" \
  --require-communication dispatch
```

| Same 144 stock orders | Best silent receiver, train | Best silent receiver, held out | One team reporting the available bays, both halves |
|---|---:|---:|---:|
| Original assignment | 72/72 | 48/72 | 144/144 |
| Minimum-change repair | 48/72 | 24/72 | 144/144 |

**48 orders changed sides; 96 stayed in place.** The original favorite-bay rule wins every training order. To remove 24 wins, at least 24 original training orders must leave. To keep both halves at 72 orders, 24 replacements must enter. The repair attains that lower bound. The held-out ceilings in this table allow a new silent policy fitted to that half. They are not the transferred score of the original favorite-bay rule.

The full native Harbor run confirmed the repair. Reassign the same 288 recorded trials with the following command. The communicating team won 72/72 on each repaired half. The silent team won 48/72 on training and 24/72 on held-out orders. The run did not train a policy on any held-out outcome.

```sh
python3.12 -BS -m "$p.repair_split" --split shortcut --max-silent 48 \
  --native-receipt examples/seatlab/handoff_channel/fixtures/dispatch-native-balanced.json \
  --receipt-pin sha256:f02eae04ca8f93130e5148bbde19638ba23494af7208604a2142af47039529ee \
  --out "$work/confirmed-split.json" dispatch
```

Use `--split-file old.json --out new.json file panel.json` for your own task. The solver divides the worlds equally. It also divides each sender view, receiver view, and receiver-view/payoff-vector group as evenly as integers permit. A minimum-cost flow selects a split satisfying those conditions with the fewest IDs changing sides. The output separately reports whether this also meets a lower bound for **all** splits of that size, without the balancing constraints.

The command accepts an even number of unit-weight worlds with distinct pairs of private views. It checks the resulting silent scores and verifies that one joint policy can win every world. It never overwrites an existing file. Exit `1` means the nearest balanced proposal fails the score gate; it does not mean every possible design fails. For example, the 36 revised Supply orders yield 1 training order and 1 held-out order per receiver view. A silent lookup can win all 18 on either half. The command refuses that proposal. To test communication there, hold out complete layouts instead.

## Run the same test in Harbor

The exporter turns the balanced Dispatch split into four ordinary Harbor datasets. Each contains 72 separate two-seat tasks. `fresh` delivers the inventory seat's current bulletin. `silent` accepts the same submission but delivers nothing. The dispatch seat receives the same private bay rankings in both tasks. Each trial starts a new world. This tests one handoff, not memory across trials.

```sh
python3.12 -BS -m examples.seatlab.handoff_channel.pack build /tmp/dispatch-pack
python3.12 -BS -m examples.seatlab.handoff_channel.pack check /tmp/dispatch-pack
python3.12 -BS -m examples.seatlab.handoff_channel.pack job /tmp/dispatch-pack \
  --side holdout --delivery fresh --jobs-dir /tmp/dispatch-jobs > /tmp/dispatch-job.json
harbor run -c /tmp/dispatch-job.json
```

Use a new output directory. `build`, `check` and `job` use only Python. They never launch trials. Only `harbor run` needs this fork and Docker. The generated job uses two scripted `oracle` seats, one attempt per task and no retries. Add `--smoke` to `job` to select 2 orders, including a silent success and a silent failure on the balanced split. Use `--pin sha256:...` with `check` or `job` to require the commitment printed by `build`.

The four datasets use the original world server, seat instructions, reference solution and verifier without modification. Only `environment/scenario.json` varies. Each directory uses an opaque ID so its name does not encode a correct bay. The stock world tells the seat the delivery condition. Seeds and answers are public to the benchmark operator; this is not a secret evaluation set. Keep the host dataset outside the seats.

The balanced reference predicts **72/72 with delivery versus 36/72 without delivery on each half**. Build with `--split shortcut` for the deliberately flawed control. The same silent reference then wins 72/72 training orders and 0/72 held-out orders. A different silent policy fitted directly to the held-out answers could win 48/72. That ceiling is not the reference policy's held-out score.

### Score a cohort or inspect the included native run

```sh
python3.12 -BS -m examples.seatlab.handoff_channel.pack_results report \
  examples/seatlab/handoff_channel/fixtures/dispatch-native-balanced.json --require-reference \
  --receipt-pin sha256:f02eae04ca8f93130e5148bbde19638ba23494af7208604a2142af47039529ee
```

The [full receipt](fixtures/dispatch-native-balanced.json) contains **288 first-attempt Docker trials** across all 144 orders and both delivery conditions. The reference team shipped **72/72 with delivery versus 36/72 without delivery on each half**. Delivery helped in 72 paired orders overall and hurt in none. Both seats acknowledged their views in all 288 trials. This qualifies the task and the reference policies, not the ability of a language model. The [8-trial smoke receipt](fixtures/dispatch-native-smoke.json) exercises the same report on fewer orders.

Collect your own finished jobs with the fork's Python environment:

```sh
python -m examples.seatlab.handoff_channel.pack_results collect /tmp/dispatch-pack \
  /tmp/dispatch-jobs/* --pin YOUR_PACK_SHA256 --side holdout --out /tmp/holdout.json
```

Supply both delivery conditions for every order in your selected split. Use `--scope smoke` for the exported smoke jobs. Use the same two participant configurations in all jobs. The collector rejects missing or repeated trials, changed task packages, failed seat returns and mismatched scores. It replays what inventory actually sent, not a presumed truthful report. `--require-reference` additionally requires both stock scripts, their exact decisions and both acknowledgment hashes.

The output counts four paired outcomes: both conditions win, only delivery wins, only silence wins, or neither wins. An acknowledgment confirms which view the seat submitted against; it does not prove that the seat used the message. The public receipt excludes local paths, credentials, prompts and provider request IDs. `report` rebuilds the stock package digest, both views and the original world record from the compact decisions. It cannot authenticate the operator that supplied the original files. Use `--receipt-pin sha256:...` when exchanging a receipt.

## Test a receiver's wiring before paying for a full run

Inventory sends 2 available bay labels. A receiver with a different label map can read the message, acknowledge it and still ship to the wrong bay. Use a short panel to catch this before running model teams.

| What to check | Native training orders needed | What the panel can establish |
|---|---:|---|
| Detect a failure from stock rewards | 2 of 72 | At least one order fails for each of the 23 wrong label maps and for a receiver that ignores the message. The correct receiver ships both. |
| Identify the receiver from its actual chosen bays | 4 of 72 | All 25 behaviors, including the correct receiver, produce different sequences of choices. Three orders cannot distinguish them all. |

```sh
w=examples.seatlab.handoff_channel.wiring
python3.12 -BS -m "$w" plan
python3.12 -BS -m "$w" job /tmp/dispatch-pack --pin YOUR_PACK_SHA256 \
  --mode diagnose --jobs-dir /tmp/wire-jobs > /tmp/wire-job.json
harbor run -c /tmp/wire-job.json
python -m "$w" collect /tmp/dispatch-pack /tmp/wire-jobs/* \
  --pin YOUR_PACK_SHA256 --mode diagnose --out /tmp/wire-result.json
python3.12 -BS -m "$w" report /tmp/wire-result.json
```

The stock inventory script sends the current bulletin. The generated job uses the stock receiver by default. Replace the dispatch participant to check your receiver. Keep the task and verifier unchanged. Both seats must acknowledge the views they used. To demonstrate a known failure, add `--inject BACD` to `job`: the receiver exchanges labels A and B. `collect` identifies compatible channels from the submitted bays, not the participant's configured mapping. Exit `0` means all selected shipments match the reference; `1` means the sender report or the receiver's decisions differ; `2` means evidence is missing or invalid.

The selector uses only the training split. It checks every smaller distinct panel before it certifies a minimum. On the separate 72 held-out orders, every injected fault also causes stock losses. The clean receiver loses none. The model here is a fixed receiver that drops a bulletin or consistently decodes each bay as another bay. Four actions do **not** identify an arbitrary external agent, estimate its success rate, or prove why it behaved that way. A wrong current bulletin blocks attribution to the receiver. An action pattern outside the catalogue stays unclassified.

**Native qualification:** the same 4 orders identified the correct configuration in **25 of 25** separately configured Harbor teams. All **100 first-attempt Docker trials** produced a stock reward and an acknowledgment from each seat. The classifier saw the submitted bays, not the injected label. Of the 300 pairs of configurations, the best 3-order panel separates only 290. All 4 orders are necessary on this training set.

Verify the [recorded decisions](fixtures/dispatch-native-wiring.json) without Docker, Harbor, or an API key:

```sh
python3.12 -BS -m examples.seatlab.handoff_channel.wiring report \
  examples/seatlab/handoff_channel/fixtures/dispatch-native-wiring.json \
  --require-all-controls --receipt-pin sha256:faa577bdc0823dd2ab6af6dec1e4a1145219a9c63965bcfff918953cab3818a2
```

## Why the bounds are exact

A sender policy maps its observation to a symbol. A receiver policy maps its own observation and the symbol to an action. With a fixed sender policy the best receiver independently chooses the action with greatest weighted reward for each input. For a `k`-symbol channel the checker tries every partition of sender views into at most `k` groups. Renaming all symbols cannot affect the score, so it tries each partition only once. Disconnected components share no local observations: they can reuse symbols without coupling any decisions. Independent random choices cannot beat the best deterministic pair in this common-payoff game.

The input is bounded: at most 1,024 worlds, 16 actions and 16 requested symbols. A cap on exact search work applies to each requested alphabet. The check makes **no claim about unlisted worlds, how a team learns a code, or what a language model will do**. Use the [recorded receiver comparison](../supply_partners/README.md) for actual model decisions. See the [two-action simultaneous policy checker](../coupled_retention/README.md) when both private seats must make a terminal choice.
