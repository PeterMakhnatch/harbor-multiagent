"""CLI command for trajectory web viewer."""

import os
import re
import socket
import subprocess
from contextlib import suppress
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from rich.console import Console
from rich.markup import escape
from typer import Argument, Option

console = Console(stderr=True)

# Path to static viewer files (built in CI)
STATIC_DIR = Path(__file__).parent.parent / "viewer" / "static"

# Path to viewer source (for dev mode)
VIEWER_DIR = Path(__file__).parent.parent.parent.parent / "apps" / "viewer"

_BUN_TIMEOUT_SECONDS = 300


def _contains_whitespace_or_control(value: str) -> bool:
    return not value.isprintable() or " " in value


def _validate_host(host: str) -> None:
    if not isinstance(host, str) or not host or _contains_whitespace_or_control(host):
        raise ValueError("Host must be non-empty and contain no whitespace or controls")
    try:
        host.encode("idna")
    except UnicodeError as exc:
        raise ValueError("Host must contain a valid IDNA hostname") from exc


def _validate_port_range(start: int, end: int) -> None:
    if any(
        isinstance(port, bool) or not isinstance(port, int) for port in (start, end)
    ):
        raise ValueError("Ports must be integers")
    if not 1 <= start <= end <= 65535:
        raise ValueError("Ports must satisfy 1 <= start <= end <= 65535")
    if end - start > 1024:
        raise ValueError("Port range width cannot exceed 1024")


def _validate_server_url(server_url: str) -> None:
    if (
        not isinstance(server_url, str)
        or not server_url
        or _contains_whitespace_or_control(server_url)
        or "\\" in server_url
    ):
        raise ValueError(
            "Server URL must be non-empty and contain no whitespace, controls or backslashes"
        )
    try:
        parsed = urlsplit(server_url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        raise ValueError("Server URL has an invalid authority") from None
    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.netloc.endswith(":")
    ):
        raise ValueError(
            "Server URL must be an HTTP/HTTPS URL with a host and no userinfo"
        )
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Server URL port must be between 1 and 65535")
    try:
        hostname.encode("idna")
    except UnicodeError as exc:
        raise ValueError("Server URL host must be a valid IDNA hostname") from exc


def _validate_folder(folder: Path) -> None:
    if folder.is_dir():
        return
    console.print(f"[red]Error:[/red] Not a directory: {escape(str(folder))}")
    raise SystemExit(1)


def _validate_launch_inputs(
    folder: Path,
    host: str,
    start_port: int,
    end_port: int,
    server_url: str | None,
) -> None:
    _validate_host(host)
    _validate_port_range(start_port, end_port)
    if server_url is not None:
        _validate_server_url(server_url)
        try:
            loopback = ip_address(host).is_loopback
        except ValueError:
            loopback = host == "localhost"
        if not loopback:
            raise ValueError(
                "--server viewer must bind to a loopback host; it uses your server "
                "credentials and exposes job configurations."
            )
    _validate_folder(folder)


def _parse_port_range(port_str: str) -> tuple[int, int]:
    """Parse a port or port range string into (start, end) tuple."""
    # Ignore leading zeros, but never pass more than five digits to int().
    pattern = r"0*([0-9]{1,5})(?:-0*([0-9]{1,5}))?"
    match = re.fullmatch(pattern, port_str) if isinstance(port_str, str) else None
    if match is None:
        raise ValueError(
            "Use PORT or START-END with ASCII decimal ports from 1 to 65535"
        )
    start = int(match[1])
    end = start if match[2] is None else int(match[2])
    _validate_port_range(start, end)
    return start, end


def _ensure_viewer_dev_origins(*origins: str) -> None:
    """Ensure each origin is listed in HARBOR_VIEWER_DEV_ORIGINS.

    Appends rather than replacing so an explicit setting is preserved while the
    auto-started --dev frontend still gets admitted (localhost and 127.0.0.1
    are distinct origins to the browser).
    """
    existing = [
        origin.strip()
        for origin in os.environ.get("HARBOR_VIEWER_DEV_ORIGINS", "").split(",")
        if origin.strip()
    ]
    for origin in origins:
        if origin not in existing:
            existing.append(origin)
    os.environ["HARBOR_VIEWER_DEV_ORIGINS"] = ",".join(existing)


def _has_bun() -> bool:
    """Check if bun is available."""
    import shutil

    return shutil.which("bun") is not None


def _run_bun(*args: str) -> bool:
    command = ["bun", *args]
    label = escape(" ".join(command))
    try:
        result = subprocess.run(
            command,
            cwd=VIEWER_DIR,
            capture_output=True,
            text=True,
            timeout=_BUN_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        console.print(
            f"[red]Error:[/red] {label} timed out after {_BUN_TIMEOUT_SECONDS}s"
        )
        return False
    if result.returncode:
        console.print(f"[red]Error:[/red] {label} failed")
        console.print(escape(result.stderr))
        return False
    return True


def _build_viewer() -> bool:
    """Build the viewer frontend and copy to static directory.

    Returns True on success, False on failure.
    """
    if not VIEWER_DIR.exists():
        console.print(
            f"[red]Error:[/red] Viewer source not found at {escape(str(VIEWER_DIR))}"
        )
        return False

    if not _has_bun():
        console.print(
            "[red]Error:[/red] bun is required to build the viewer. "
            "Install it from https://bun.com"
        )
        return False

    console.print("[blue]Building viewer...[/blue]")

    # Install dependencies
    console.print("  Installing dependencies...")
    if not _run_bun("install"):
        return False

    # Build
    console.print("  Building frontend...")
    if not _run_bun("run", "build"):
        return False

    # Copy build output to static directory
    build_client_dir = VIEWER_DIR / "build" / "client"
    if not build_client_dir.exists():
        console.print(
            f"[red]Error:[/red] Build output not found at "
            f"{escape(str(build_client_dir))}"
        )
        return False

    import shutil

    # Remove existing static dir if present
    if STATIC_DIR.exists():
        shutil.rmtree(STATIC_DIR)

    # Copy build output
    shutil.copytree(build_client_dir, STATIC_DIR)
    console.print("[green]Build complete![/green]")
    return True


def _find_available_port(
    host: str, start: int, end: int, exclude: int | None = None
) -> int | None:
    """Find an available port in the given range."""
    _validate_host(host)
    _validate_port_range(start, end)
    if exclude is not None:
        _validate_port_range(exclude, exclude)
    for port in range(start, end + 1):
        if port == exclude:
            continue
        sockets: list[socket.socket] = []
        try:
            addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            if not addresses:
                return None
            for family, socktype, proto, _, address in addresses:
                candidate = socket.socket(family, socktype, proto)
                sockets.append(candidate)
                candidate.bind(address)
            return port
        except (socket.gaierror, UnicodeError):
            return None
        except OSError:
            continue
        finally:
            for candidate in sockets:
                candidate.close()
    return None


def _detect_folder_type(folder: Path) -> str:
    """Detect whether folder contains jobs or tasks.

    Returns 'jobs' or 'tasks'.
    """
    subdirs = sorted(
        (d for d in folder.iterdir() if d.is_dir() and not d.name.startswith(".")),
        key=lambda d: d.name,
    )
    if not subdirs:
        console.print(
            "[red]Error:[/red] Folder has no subdirectories. "
            "Use --tasks or --jobs to specify the folder type."
        )
        raise SystemExit(1)

    for subdir in subdirs:
        if (subdir / "config.json").exists():
            return "jobs"
        if (subdir / "task.toml").exists():
            return "tasks"

    console.print(
        "[red]Error:[/red] Could not auto-detect folder type. "
        "Use --tasks or --jobs to specify."
    )
    raise SystemExit(1)


def view_command(
    folder: Annotated[
        Path | None,
        Argument(
            help="Folder containing job directories or task definitions",
        ),
    ] = None,
    port: Annotated[
        str,
        Option(
            "--port",
            "-p",
            help="Port or inclusive port range (e.g., 8080-8090; at most 1025 ports)",
        ),
    ] = "8080-8089",
    host: Annotated[
        str,
        Option(
            "--host",
            help="Host to bind the server to",
        ),
    ] = "127.0.0.1",
    dev: Annotated[
        bool,
        Option(
            "--dev",
            help="Run frontend in development mode with hot reloading",
        ),
    ] = False,
    no_build: Annotated[
        bool,
        Option(
            "--no-build",
            help="Skip auto-building viewer if static files are missing",
        ),
    ] = False,
    build: Annotated[
        bool,
        Option(
            "--build",
            help="Force rebuild of the viewer even if static files exist",
        ),
    ] = False,
    tasks: Annotated[
        bool,
        Option(
            "--tasks",
            help="Force task definitions mode",
        ),
    ] = False,
    server: Annotated[
        str | None,
        Option(
            "--server",
            help="Harbor rollout API URL (uses HARBOR_API_KEY; trusted local access only)",
        ),
    ] = None,
    jobs: Annotated[
        bool,
        Option(
            "--jobs",
            help="Force jobs mode",
        ),
    ] = False,
) -> None:
    """Start a web server to browse jobs or task definitions.

    Auto-detects whether the folder contains jobs or task definitions.
    Use --tasks or --jobs to override detection.

    Example usage:
        harbor view                     # browse jobs in ./jobs
        harbor view ./my-tasks          # auto-detects tasks
        harbor view ./my-jobs            # auto-detects jobs
        harbor view ./tasks --tasks      # force tasks mode
        harbor view ./jobs --port 9000
        harbor view ./jobs --dev
    """
    if tasks and jobs:
        console.print("[red]Error:[/red] Cannot specify both --tasks and --jobs")
        raise SystemExit(1)

    if server is not None and tasks:
        raise ValueError("--server cannot be used with --tasks")

    if folder is None:
        folder = Path.cwd() if server is not None else Path("jobs")
    folder = folder.expanduser().resolve()
    start_port, end_port = _parse_port_range(port)
    _validate_launch_inputs(folder, host, start_port, end_port, server)

    # Determine mode
    if server is not None:
        mode = "jobs"
    elif tasks:
        mode = "tasks"
    elif jobs:
        mode = "jobs"
    else:
        mode = _detect_folder_type(folder)

    backend_port = _find_available_port(host, start_port, end_port)

    if backend_port is None:
        console.print(
            f"[red]Error:[/red] No available port found in range {start_port}-{end_port}"
        )
        raise SystemExit(1)

    if dev:
        if build:
            console.print(
                "[yellow]Warning:[/yellow] --build is ignored in dev mode "
                "(dev mode uses hot reloading instead of static files)"
            )
            console.print()
        _run_dev_mode(
            folder,
            host,
            backend_port,
            mode=mode,
            **({"server_url": server} if server is not None else {}),
        )
    else:
        _run_production_mode(
            folder,
            host,
            backend_port,
            mode=mode,
            no_build=no_build,
            build=build,
            **({"server_url": server} if server is not None else {}),
        )


def _http_origin(host: str, port: int) -> str:
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def _run_production_mode(
    folder: Path,
    host: str,
    port: int,
    *,
    mode: str = "jobs",
    server_url: str | None = None,
    no_build: bool = False,
    build: bool = False,
) -> None:
    """Run in production mode with static files served from the package."""
    _validate_launch_inputs(folder, host, port, port, server_url)

    import uvicorn

    from harbor.viewer import create_app

    static_dir = STATIC_DIR if STATIC_DIR.exists() else None

    # Force build if requested
    if build:
        if not VIEWER_DIR.exists():
            console.print(
                f"[red]Error:[/red] Cannot build: viewer source not found at "
                f"{escape(str(VIEWER_DIR))}"
            )
            raise SystemExit(1)
        console.print("[blue]Force rebuilding viewer...[/blue]")
        console.print()
        if _build_viewer():
            static_dir = STATIC_DIR
        else:
            console.print()
            console.print("[red]Build failed.[/red]")
            raise SystemExit(1)
    # Auto-build if static files are missing and we have the source
    elif static_dir is None and not no_build and VIEWER_DIR.exists():
        console.print(
            "[yellow]Viewer not built.[/yellow] Building now (this only happens once)..."
        )
        console.print()
        if _build_viewer():
            static_dir = STATIC_DIR
        else:
            console.print()
            console.print("[yellow]Build failed.[/yellow] Starting in API-only mode.")
            console.print("  You can also try --dev flag for development mode.")
            console.print()

    if static_dir is None:
        console.print(
            "[yellow]Warning:[/yellow] Viewer static files not found. "
            "Only API will be available."
        )
        console.print("  Use --dev flag for development mode with hot reloading.")
        console.print()

    from harbor.viewer import source_from_url

    app = create_app(
        folder,
        mode=mode,
        static_dir=static_dir,
        **({"source": source_from_url(server_url)} if server_url is not None else {}),
    )

    folder_label = "Tasks folder" if mode == "tasks" else "Jobs folder"
    console.print("[green]Starting Harbor Viewer[/green]")
    console.print(f"  {folder_label}: {escape(str(folder))}")
    console.print(f"  Mode: {escape(mode)}")
    origin = escape(_http_origin(host, port))
    console.print(f"  Server: {origin}")
    if static_dir is None:
        console.print(f"  API docs: {origin}/docs")
    console.print()

    config = uvicorn.Config(app, host=host, port=port, log_level="info")
    server = uvicorn.Server(config)
    server.run()


def _run_dev_mode(
    folder: Path,
    host: str,
    backend_port: int,
    *,
    mode: str = "jobs",
    server_url: str | None = None,
) -> None:
    """Run in development mode with separate backend and frontend dev server."""
    _validate_launch_inputs(folder, host, backend_port, backend_port, server_url)

    import uvicorn

    if not VIEWER_DIR.exists():
        console.print(
            f"[red]Error:[/red] Viewer directory not found at {escape(str(VIEWER_DIR))}"
        )
        console.print("  Dev mode requires the viewer source code.")
        raise SystemExit(1)

    if not _has_bun():
        console.print(
            "[red]Error:[/red] bun is required for dev mode. "
            "Install it from https://bun.com"
        )
        raise SystemExit(1)

    # Bind Vite to the same address used for availability checks. Without an
    # explicit host, Vite may choose IPv6 localhost while this check used IPv4,
    # then silently move to another port that the backend has not authorized.
    frontend_host = "127.0.0.1"
    _validate_host(frontend_host)
    frontend_port = _find_available_port("localhost", 5173, 5183, exclude=backend_port)
    if frontend_port is None:
        console.print(
            "[red]Error:[/red] No available frontend port found in range 5173-5183"
        )
        raise SystemExit(1)

    backend_origin = _http_origin(host, backend_port)
    folder_label = "Tasks folder" if mode == "tasks" else "Jobs folder"
    console.print("[green]Starting Harbor Viewer (dev mode)[/green]")
    console.print(f"  {folder_label}: {escape(str(folder))}")
    console.print(f"  Mode: {escape(mode)}")
    console.print(f"  Backend API: {escape(backend_origin)}")
    console.print(f"  Frontend: http://{escape(frontend_host)}:{frontend_port}")
    console.print()

    # Install frontend dependencies
    console.print("  Installing frontend dependencies...")
    if not _run_bun("install"):
        raise SystemExit(1)

    # Start frontend dev server in subprocess
    frontend_env = os.environ.copy()
    frontend_env["VITE_API_URL"] = backend_origin

    frontend_proc = subprocess.Popen(
        [
            "bun",
            "run",
            "dev",
            "--",
            "--host",
            frontend_host,
            "--port",
            str(frontend_port),
            "--strictPort",
        ],
        cwd=VIEWER_DIR,
        env=frontend_env,
    )

    def cleanup_frontend() -> None:
        with suppress(OSError):
            frontend_proc.terminate()
            try:
                frontend_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                frontend_proc.kill()
                try:
                    frontend_proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    console.print(
                        "[yellow]Warning:[/yellow] Frontend did not exit after kill"
                    )

    # Set environment variables for the factory function to use
    os.environ["HARBOR_VIEWER_FOLDER"] = str(folder)
    os.environ["HARBOR_VIEWER_MODE"] = mode
    if server_url is not None:
        os.environ["HARBOR_VIEWER_SERVER"] = server_url
    else:
        os.environ.pop("HARBOR_VIEWER_SERVER", None)
    # The frontend dev server is served from its own origin, so the backend has to
    # accept it. Append so an explicit setting is preserved, and admit both
    # localhost and 127.0.0.1 — browsers treat them as distinct origins.
    _ensure_viewer_dev_origins(
        f"http://localhost:{frontend_port}",
        f"http://127.0.0.1:{frontend_port}",
    )

    # Run backend - uvicorn handles SIGINT/SIGTERM and shuts down gracefully
    try:
        uvicorn.run(
            "harbor.viewer:create_app_from_env",
            host=host,
            port=backend_port,
            log_level="info",
            reload=True,
            reload_dirs=[str(Path(__file__).parent.parent / "viewer")],
        )
    finally:
        # Always clean up frontend after uvicorn exits
        cleanup_frontend()
