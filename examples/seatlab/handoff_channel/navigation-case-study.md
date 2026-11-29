# Which agent missed the goal?

A failed team score did not say which agent needed work. We used recorded **private agent inputs** to change one role at a time. The speaker was already right. Changing the listener's action interface fixed the live team without changing the model.

![Eight native routes: original listeners miss; replacement listeners finish inside the target radius](fixtures/role-replication/navigation.svg)

## What happened in real Harbor trials

We used Farama's stock `simple_speaker_listener_v4`. Only the speaker sees the target color. Only the listener controls movement. The listener sees its velocity, landmark offsets and its teammate's message, **not** the target color, reward or seed. A target counts when the final distance is at most 0.1 world units. Both arms used MiMo-V2.6-Flash on the same provider endpoint.

| Native two-agent workflow | Targets reached | Actual model requests | Billed USD |
|---|---:|---:|---:|
| Both agents ask the model for each action | 0/8 | 400 | 0.006297016 |
| Each agent asks for a waypoint when its private goal or message changes; code handles movement | 8/8 | 16 | 0.000202312 |

1. **Find the failure.** The original speaker sent the correct landmark on all 200 turns. Replacing only the speaker did not change a single game. Replacing only the listener reached all 8 goals. The tool reused the held teammate only if its entire private input matched. Sixteen separate Harbor jobs confirmed the substitutions.
2. **Change the interface.** A new team asks the model which landmark to send or pursue. A controller uses current velocity and offsets to choose each movement. Each role has its own persistent cache. A changed goal or symbol requires a new model answer. The controller does not reuse physical moves.
3. **Test in fresh containers.** We froze a minimum gain of 4 goals, no lost successes, and at most 16 requests. Eight fresh teams played the same 8 layouts. Each of their complete trajectories matched the one-role replay prediction. The live teams made 16 new decisions; 376 turns reused a destination, and 8 first turns had no message. This is a test of the joint workflow on previously diagnosed layouts, not a new layout split or a model leaderboard.
4. **Ask if the model is necessary.** On the same games, we rotated the listener's decoded destination to the next landmark: 0/8 arrived. Ignoring the message and always selecting the best single landmark in hindsight reached 4/8. A model-free rule using the correct message reproduced all 8 live trajectories exactly. All 48 controls ran in the stock simulator, without a new model call. This benchmark needs the right information and a working controller. It does not need an LLM to interpret this 3-symbol protocol.

## Reproduce it without a provider

From the fork root, run the [one-command demo](reproduce_navigation.py) in a Python environment managed by `uv`:

```sh
uv --no-config run examples/seatlab/handoff_channel/reproduce_navigation.py
```

The command verifies both [original teams](fixtures/role-replication/panel.json) and [fresh waypoint teams](fixtures/role-replication/waypoints.json) against the registered hashes. It reconstructs native actions, observations, rewards, task identities and per-call costs. It runs the controls and exits nonzero if the published result does not reproduce. No Docker, model key or private log is required. The first run may fetch the Python packages.

For the individual reports, use Python 3.12 and the [pinned simulator packages](farama_runtime/requirements.txt):

```sh
p=examples.seatlab.handoff_channel
f=examples/seatlab/handoff_channel/fixtures/role-replication/waypoints.json
pin=sha256:473b2b6813affcb57ade717a153e7ac283afa9fb570102c45e6c3c712902d31a
python -m "$p.waypoint_panel" "$f" --pin "$pin" --require-gate
python -m "$p.waypoint_controls" "$f" --pin "$pin" --by-world
```

To play a new local reference game, without a model, run:

```sh
work=$(mktemp -d)
SDL_VIDEODRIVER=dummy python -m "$p.waypoint_team" local "$work/reference" --seed 104723 --reference
```

To use your own model, pass `--backends` instead of `--reference`. Supply one [trusted command](../visibility/seat_command.py) for each role, `speaker_0` and `listener_0`. Each entry has an `argv` with an absolute executable and an `env` list of allowed variable names. The command receives a single JSON line containing `schema: "seatlab.seat-turn/v1"` and `prompt`. It returns a JSON line such as `{"text":"{\"action\":2}"}`. Only its own goal color or delivered signal enters its model prompt. Make a fresh directory for each trial. An unresolved backend request stops the seat instead of buying that prompt twice.

For native Harbor, use `python -m "$p.waypoint_team" prepare "$work/team" --backends backends.json`. Pass the printed command file to [`live_game run … --commands`](README.md#run-real-command-seats-and-account-for-the-result). `prepare` does not run either command. Your own backend is responsible for selecting a provider and enforcing its budget.

## Registered controller stress test

Can archived answers support the released controller on unseen geometry? We fixed [256 seed indices, the hash-to-seed algorithm and the test](waypoint_transfer.py) before running the sweep. Pass if all model prompts have a unique observed answer and the controller reaches at least 90% of targets. If a role has never seen the exact prompt, or paid responses disagree, issue **no grade** for that layout. Count every enrolled layout. This is a regression test for a frozen controller, not a success rate for 256 new model teams.

**Result: 256/256 previously unseen layouts reached the target.** The 16 original waypoint replies covered 6 distinct private model prompts, with no conflicting replies. The farthest finish was 0.06812 world units from the target center, inside the 0.1 radius. [Every seed, final distance and trajectory hash is public](fixtures/role-replication/transfer.json). The [protocol was published before the run](https://github.com/PeterMakhnatch/harbor-multiagent/blob/c724cf2e1e94bec7af577b45c9686862ebb6a64a/examples/seatlab/handoff_channel/waypoint_transfer.py).

A [second check](waypoint_crosscheck.py) used the same simulator's parallel API and a model-free reference policy. Both native APIs agreed on all 12,800 individual moves, 6,400 joint reward vectors, raw observations and final distances. This checks that the replay and the controller agree. It does not test how often a fresh model would give the same answer.

```sh
uv --no-config run examples/seatlab/handoff_channel/reproduce_navigation.py --stress
```

## How far does this go?

The tool can distinguish a failed message from a failed action policy **when it can hold a teammate's private input fixed**. On a board game, changing the opening move changed the opponent's board. [The tool refused to invent the opponent's response or issue a score](README.md#which-teammate-needs-a-different-policy). The public ledgers include token counts, timestamps, per-token prices and hashes, not API keys or private provider account records. The buyer checked the public ledger against the provider responses; the demo independently checks the arithmetic and native outcomes. No result here establishes a production savings rate or a new navigation algorithm.
