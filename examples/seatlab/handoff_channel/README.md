# Does this two-seat benchmark need a message?

Use this check before buying model calls. It answers 3 different questions: Can the receiver win alone? How much can an ideal teammate help? Does the message you propose actually carry the needed fact?

The checker compares legal decisions, not message similarity. It returns 2 worlds where the receiver sees identical information but must take different actions, when such a pair exists. A task author can inspect both worlds. The world label is never a policy input.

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

## Why the bounds are exact

A sender policy maps its observation to a symbol. A receiver policy maps its own observation and the symbol to an action. With a fixed sender policy the best receiver independently chooses the action with greatest weighted reward for each input. For a `k`-symbol channel the checker tries every partition of sender views into at most `k` groups. Renaming all symbols cannot affect the score, so it tries each partition only once. Disconnected components share no local observations: they can reuse symbols without coupling any decisions. Independent random choices cannot beat the best deterministic pair in this common-payoff game.

The input is bounded: at most 1,024 worlds, 16 actions and 16 requested symbols. A cap on exact search work applies to each requested alphabet. The check makes **no claim about unlisted worlds, how a team learns a code, or what a language model will do**. Use the [recorded receiver comparison](../supply_partners/README.md) for actual model decisions. See the [two-action simultaneous policy checker](../coupled_retention/README.md) when both private seats must make a terminal choice.
