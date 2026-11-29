from pathlib import Path

from .. import aec_games as games

HERE = Path(__file__).parent
BASE = HERE.parent
PACKAGE = "app/examples/seatlab/handoff_channel/"
SCENE = "environment/app/scenario.json"
EXECUTABLES = {"solution/solve.sh", "tests/test.sh", "environment/seat/seat-turn"}
CORE = ("aec_games", "aec_session", "mpe_panel", "mpe_feedback", "panel", "limits")


def task(game: str) -> str:
    roles = games.ROLES[game]
    return f"""schema_version = "1.4"
artifacts = ["/logs/world/episode.json"]

[task]
name = "seatlab/farama-{game}"
description = "Two independent seats play the stock {games.GAME_NAMES[game]} environment."
keywords = ["multi-agent", "pettingzoo", "role-observations", "replay"]

[metadata]
category = "example"

[verifier]
timeout_sec = 120.0

[agent]
timeout_sec = 1800.0

[environment]
build_timeout_sec = 600.0

[agents.{roles[0]}]
under_test = true

[agents.{roles[1]}]
under_test = true
"""


def compose(roles: tuple[str, str]) -> str:
    a, b = roles
    return f"""x-seat: &seat
  build: ./seat
  user: player
  working_dir: /home/player
  init: true
  command: ["sleep", "infinity"]
  depends_on:
    main:
      condition: service_healthy
services:
  main:
    init: true
    command: ["python", "-m", "examples.seatlab.handoff_channel.farama_runtime.world"]
    volumes: ["role-a:/run/farama/{a}", "role-b:/run/farama/{b}"]
    healthcheck:
      test: ["CMD", "python", "-c", "import pathlib; p = pathlib.Path('/run/farama'); assert all((p/r/'turn.sock').is_socket() for r in ('{a}','{b}'))"]
      interval: 1s
      timeout: 2s
      retries: 40
  {a}:
    <<: *seat
    volumes: ["role-a:/run/seat:ro"]
  {b}:
    <<: *seat
    volumes: ["role-b:/run/seat:ro"]
volumes:
  role-a: {{}}
  role-b: {{}}
"""


def instructions(game: str, role: str) -> str:
    if game == games.BOARD:
        goal = "Play tic-tac-toe. Complete a row, column or diagonal while preventing your opponent from doing so. The board separates your marks and the opponent's marks. Use one of the legal cell indices."
    elif role == games.ROLES[games.MPE][0]:
        goal = "Help the listener reach the landmark shown by the color in your observation. Choose 0, 1, or 2 to send a discrete symbol. Red, green, and blue correspond to landmarks 0, 1, and 2. Your seat cannot move the listener."
    else:
        goal = "Move to the target landmark. The first two numbers are your velocity. The next six are the x and y displacements to the red, green, and blue landmarks respectively. Actions 0–4 mean stay, left, right, down, up. Use only the fields supplied on your turn."
    return f"You control `{role}`. {goal}\n\nRun `seat-turn observe` to receive your private frame. Run `seat-turn act N` to choose a legal integer. Repeat until `observe` returns `closed`. The frame contains your own observation, not the simulator seed or the other seat's private observation. The world rejects stale or illegal actions. Both seats must finish for the verifier to score the game.\n"


def files(game: str, profile: str, seed: int) -> dict[str, bytes]:
    games.configuration(game, profile, seed)
    roles = games.ROLES[game]
    world = f"environment/{PACKAGE}"
    sources = {
        "environment/Dockerfile": HERE / "Dockerfile",
        "environment/requirements.txt": HERE / "requirements.txt",
        "environment/seat/seat-turn": HERE / "seat_turn.py",
        "environment/app/examples/native_evidence.py": BASE.parents[1]
        / "native_evidence.py",
        "solution/aec_reference.py": BASE / "aec_reference.py",
        "solution/play.py": HERE / "player.py",
        **{world + x + ".py": BASE / (x + ".py") for x in CORE},
        **{
            world + "farama_runtime/" + x + ".py": HERE / (x + ".py")
            for x in ("world", "score")
        },
    }
    raw = {key: path.read_bytes() for key, path in sources.items()}
    base = raw["environment/Dockerfile"].splitlines()[0].decode()
    generated = {
        "task.toml": task(game),
        "environment/docker-compose.yaml": compose(roles),
        "environment/seat/Dockerfile": base
        + "\nRUN useradd --create-home --shell /bin/bash player\nCOPY --chmod=0555 seat-turn /usr/local/bin/seat-turn\n",
        "tests/test.sh": "#!/bin/sh\nset -eu\ncd /opt/farama\nexec python -m examples.seatlab.handoff_channel.farama_runtime.score\n",
        "solution/solve.sh": '#!/bin/sh\nset -eu\nexec python3 "$(dirname "$0")/play.py"\n',
        **{f"instructions/{r}.md": instructions(game, r) for r in roles},
    }
    raw.update({k: v.encode("utf8") for k, v in generated.items()})
    raw[SCENE] = games.wire({"game": game, "profile": profile, "seed": seed}) + b"\n"
    return raw
