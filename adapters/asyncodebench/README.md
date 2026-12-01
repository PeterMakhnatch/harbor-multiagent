# AsynCodeBench → Harbor multi-seat adapter

Converts [AsynCodeBench](https://github.com/KaituoZhang/AsynCodeBench) `v0.4.2` (Apache-2.0; 19 tasks × 5 protocols = 95 scenarios) into native Harbor multi-agent tasks (`schema_version = "1.4"`, one `[agents.<seat>]` table per seat). Standard library only: it reads a local checkout, never the network. `--fixture-sample` uses bundled `cachetools` records, trimmed to the fields the adapter reads. Specialists become `agent1..agentN` in the harness's dependency order; every seat is under test and works in its own `<seat>-repo` volume at `/workspace/repo`.

```bash
uv run asyncodebench inspect --source /path/to/AsynCodeBench --json
uv run asyncodebench generate --source /path/to/AsynCodeBench --out datasets/asyncodebench
uv run asyncodebench generate --fixture-sample --protocol async_private --task-id cachetools --out /tmp/acb
```

| Protocol | Seats | Mapping |
| --- | --- | --- |
| `single` | `agent1` | One agent owns every writable path. |
| `serial_specialists` | `agent1..N` | A seat waits for `/shared/<upstream>.done` and reads upstream worktrees at `/seats/<seat>`. |
| `async_private` | `agent1..N` | Private worktrees: no shared volume, no peer mounts. |
| `caid_manager` | `agent1..N`, `manager` | `/shared` message volume; the manager has read-only mounts and no worktree. |
| `async_manager` | `agent1..N`, `manager` | As `caid_manager`, and the manager owns a worktree that is merged last. |

The verifier, in `main`, 3-way merges only each seat's manifest `writable_paths` into a pristine checkout, runs the manifest `evaluator_command`, and writes integers to `/logs/verifier/reward.json` (`reward` is Final Success: evaluator exit 0 and no merge conflict) and text to `details.json`.

## Limits

- No container was built or run for this change. Images are the digest-pinned official ones (`linux/amd64`); setup follows the AsynCodeBench harness, and the four TVM tasks compile TVM per seat.
- AsynCodeBench ships no reference solutions: `solve.sh` applies an operator-provided `solution/<seat>.patch` and fails without one, so there is no oracle or parity result yet.
- Not ported: dependency probes (ADPR, DRS), Test Pass Rate (`junit.xml` is kept), the 100-response budget, manager command allowlists, and PR-hard network denial (seats need `public`).
- Protocol rules are instructions plus volume mounts; Harbor starts all seats together.
