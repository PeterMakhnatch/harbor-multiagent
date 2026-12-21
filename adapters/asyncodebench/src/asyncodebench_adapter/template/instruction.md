# AsynCodeBench {task_id}: `{protocol}`{seat_title}

{brief}

## Task

{record[problem_statement]}

## Team

{team}

- Integration: {integration_policy}
- Messages: {message_delivery_policy}
- Dependencies, producer -> consumer:
{dependencies}

## Verification and Git hygiene

The verifier 3-way merges each seat's writable paths from `/workspace/repo` into a pristine checkout, in team order, then runs `{evaluator}`. Edits outside your writable paths, tests included, are discarded. Run every Git command as `git -c core.hooksPath=/dev/null <command>`; never install or run repository hooks.
