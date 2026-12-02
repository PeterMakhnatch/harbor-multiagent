"""
FastAPI server that runs inside a Singularity container to execute commands.

This server provides an HTTP interface for command execution, allowing
the client to interact with Singularity containers similar to
how it interacts with Docker containers.

Usage (inside container):
    python server.py --port 8000 --workdir /app
"""

import argparse
import asyncio
import inspect
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unicodedata
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional

import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, StrictInt, StrictStr


# Use typing.Optional/Dict for Python 3.7 compatibility (containers may use 3.7)
class CommandRequest(BaseModel):
    command: StrictStr
    cwd: Optional[StrictStr] = None
    env: Optional[Dict[StrictStr, StrictStr]] = None
    timeout_sec: Optional[StrictInt] = None


class CommandResult(BaseModel):
    stdout: Optional[str] = None
    stderr: Optional[str] = None
    return_code: int


logger = logging.getLogger("singularity_server")


def _has_controls(value: str, allowed: str = "") -> bool:
    return any(
        char not in allowed and unicodedata.category(char) in ("Cc", "Cs")
        for char in value
    )


def _validate_path(path: str) -> None:
    if not path or _has_controls(path):
        raise ValueError("Working directory must be nonempty and free of controls")


def _validate_request(req: CommandRequest, cwd: str) -> None:
    if not req.command.strip() or _has_controls(req.command, "\n\t"):
        raise ValueError("Command must be nonempty and free of unsupported controls")
    _validate_path(cwd)
    if req.timeout_sec is not None and not 1 <= req.timeout_sec <= 2147483:
        raise ValueError("Timeout must be between 1 and 2147483 seconds")
    for key, value in (req.env or {}).items():
        if not key or "=" in key or _has_controls(key):
            raise ValueError("Invalid environment variable name")
        if _has_controls(value, "\n\r\t"):
            raise ValueError("Invalid environment variable value")


def _signal_group(process: "subprocess.Popen[str]", sig: int) -> None:
    # Reap an exited leader: macOS can report EPERM for a zombie-only group.
    process.poll()
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        pass


def _stop_timed_out_process(process: "subprocess.Popen[str]") -> Optional[str]:
    _signal_group(process, signal.SIGTERM)
    try:
        return process.communicate(timeout=1)[0]
    except subprocess.TimeoutExpired:
        pass
    finally:
        _signal_group(process, signal.SIGKILL)
    try:
        return process.communicate(timeout=1)[0]
    except subprocess.TimeoutExpired as exc:
        if process.stdout is not None:
            process.stdout.close()
        process.wait()
        output = exc.output
        if isinstance(output, bytes):
            return output.decode("utf-8", "replace")
        return output if isinstance(output, str) else None


def setup_logging() -> None:
    """Configure logging to stdout (captured by singularity.py into trial.log).

    Also configures uvicorn's logger to use our handler so errors are captured.
    """
    logger.setLevel(logging.INFO)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_formatter = logging.Formatter(
        "[%(asctime)s] %(levelname)s: %(message)s", datefmt="%H:%M:%S"
    )
    console_handler.setFormatter(console_formatter)
    logger.addHandler(console_handler)

    for uvicorn_logger_name in ["uvicorn", "uvicorn.error", "uvicorn.access"]:
        uv_logger = logging.getLogger(uvicorn_logger_name)
        uv_logger.handlers = []
        uv_logger.addHandler(console_handler)


def _warm_tmux_server():
    """Pre-start tmux server to reduce load during agent setup.

    Never crashes - just logs and continues.
    """
    tmux_path = shutil.which("tmux") or "/usr/bin/tmux"
    try:
        result = subprocess.run(
            [tmux_path, "start-server"],
            capture_output=True,
            text=True,
            timeout=5,
            env={
                **os.environ,
                "PATH": "/usr/bin:/usr/local/bin:" + os.environ.get("PATH", "/bin"),
            },
        )
        if result.returncode == 0:
            logger.debug("Pre-started tmux server")
        else:
            logger.warning(
                f"tmux start-server returned {result.returncode}: {result.stderr}"
            )
    except Exception as e:
        logger.warning(f"Could not pre-start tmux server: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Handle startup and shutdown events."""
    logger.debug("Singularity FastAPI server starting up...")
    _warm_tmux_server()
    try:
        yield
    finally:
        _stop_tmux_server()


def _stop_tmux_server():
    logger.debug("Singularity FastAPI server shutting down...")
    try:
        _tmux = shutil.which("tmux") or "/usr/bin/tmux"
        subprocess.run([_tmux, "kill-server"], capture_output=True, timeout=5)
        logger.debug("Stopped tmux server")
    except Exception as e:
        logger.warning(f"Could not stop tmux server: {e}")


# =============================================================================
# FastAPI App & Routes
# =============================================================================

app = FastAPI(lifespan=lifespan)


@app.post("/exec", response_model=CommandResult)
def exec_command(req: CommandRequest):
    """Execute a command in the container with process-group timeout handling."""
    env = os.environ.copy()
    env["PATH"] = "/usr/bin:/usr/local/bin:" + env.get("PATH", "/bin")
    if req.env:
        env.update(req.env)

    cwd = req.cwd
    if cwd is None:
        cwd = os.environ.get("SINGULARITY_WORKDIR", "/app")
    try:
        _validate_request(req, cwd)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not os.path.isdir(cwd):
        raise HTTPException(status_code=422, detail="Working directory does not exist")

    logger.debug("Executing command")
    process = subprocess.Popen(
        ["/bin/bash", "-c", req.command],
        start_new_session=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=cwd,
        env=env,
    )
    with process:
        try:
            stdout, _ = process.communicate(timeout=req.timeout_sec)
            return_code = process.returncode
        except subprocess.TimeoutExpired:
            stdout = _stop_timed_out_process(process)
            return_code = 124
            logger.warning(f"Command timed out after {req.timeout_sec} seconds")
        finally:
            if process.returncode is None:
                _signal_group(process, signal.SIGKILL)

    return CommandResult(
        stdout=stdout.strip() if stdout else None,
        stderr=None,
        return_code=return_code if return_code is not None else 1,
    )


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {"status": "ok"}


@app.post("/shutdown")
async def shutdown():
    """Trigger server shutdown."""
    logger.debug("Shutdown requested via API")

    asyncio.get_running_loop().call_later(0.1, os.kill, os.getpid(), signal.SIGTERM)
    return {"message": "Shutdown initiated"}


# =============================================================================
# Singularity Environment Setup
# =============================================================================


def setup_workdir(workdir: str) -> None:
    """Create and verify workdir is writable.

    Singularity's --writable-tmpfs creates an overlay, but we need to
    explicitly create directories to make them writable.
    """
    logger.debug(f"Setting up workdir: {workdir}")

    try:
        os.makedirs(workdir, exist_ok=True)
    except Exception as e:
        logger.warning(f"Could not create workdir: {e}")
        return

    if os.path.isdir(workdir):
        try:
            with tempfile.NamedTemporaryFile(dir=workdir, prefix=".write_test") as f:
                f.write(b"test")
            logger.debug(f"Workdir is writable: {workdir}")
        except Exception as e:
            logger.warning(f"Workdir not writable: {workdir} - {e}")
    else:
        logger.warning(f"Workdir does not exist: {workdir}")


def setup_dpkg_for_overlay() -> None:
    """Recreate /etc/dpkg in overlay to fix cross-device rename errors.

    dpkg uses rename() which fails across filesystem boundaries (base image ->
    overlay). We recreate the directory fresh in the overlay to avoid this.
    """
    dpkg_dir = "/etc/dpkg"
    dpkg_cfg_dir = f"{dpkg_dir}/dpkg.cfg.d"

    try:
        saved_contents = {}
        if os.path.isdir(dpkg_dir):
            for root, _, files in os.walk(dpkg_dir):
                for filename in files:
                    src = os.path.join(root, filename)
                    rel_path = os.path.relpath(src, dpkg_dir)
                    try:
                        with open(src, "rb") as f:
                            saved_contents[rel_path] = f.read()
                    except Exception:
                        pass

            shutil.rmtree(dpkg_dir, ignore_errors=True)

        os.makedirs(dpkg_cfg_dir, exist_ok=True)

        for rel_path, content in saved_contents.items():
            dest = os.path.join(dpkg_dir, rel_path)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            try:
                with open(dest, "wb") as f:
                    f.write(content)
            except Exception:
                pass

        force_options = ["force-overwrite", "force-overwrite-dir", "force-unsafe-io"]
        with open(f"{dpkg_cfg_dir}/singularity-compat", "w") as f:
            f.write("\n".join(force_options) + "\n")

        logger.debug("Configured dpkg for overlay filesystem")
    except Exception as e:
        logger.warning(f"Could not configure dpkg: {e}")


def setup_common_directories() -> None:
    """Create common directories that tasks might need.

    These may exist in base image but need overlay promotion.
    """
    directories = [
        "/etc/apt",
        "/etc/apt/apt.conf.d",
        "/etc/apt/preferences.d",
        "/etc/apt/sources.list.d",
        "/etc/apt/trusted.gpg.d",
        "/var/lib/apt/lists/partial",
        "/var/cache/apt/archives/partial",
        "/var/log/apt",
        "/tmp",
        "/var/tmp",
        "/root",
        "/root/.cache",
        "/root/.local/bin",
        "/home",
        "/usr/local/bin",
    ]

    for directory in directories:
        try:
            os.makedirs(directory, exist_ok=True)
        except FileExistsError:
            logger.debug("Skip creating %s (exists and is not a directory)", directory)

    logger.debug("Created common directories")


def setup_fake_sudo() -> None:
    """Create a fake sudo that just runs the command.

    Singularity fakeroot already runs as "root", so sudo is unnecessary
    but some scripts expect it to exist.
    """
    sudo_path = "/usr/local/bin/sudo"
    os.makedirs(os.path.dirname(sudo_path), exist_ok=True)

    with open(sudo_path, "w") as f:
        f.write("#!/bin/bash\n")
        f.write('exec "$@"\n')
    os.chmod(sudo_path, 0o755)

    logger.debug("Created fake sudo")


def setup_apt_sources() -> None:
    """Configure apt sources.list with deb-src lines.

    Some packages need source repos for build-dep.
    Skips if sources.list is a directory (some images use sources.list.d only).
    """
    sources_file = "/etc/apt/sources.list"
    if not os.path.isfile(sources_file):
        logger.debug(
            "/etc/apt/sources.list is not a regular file, skipping apt sources setup"
        )
        return

    content = ""
    try:
        with open(sources_file, "r") as f:
            content = f.read()
    except OSError as e:
        logger.warning(f"Could not read {sources_file}: {e}")
        return

    if "deb-src" in content:
        return

    deb_lines = [
        line for line in content.split("\n") if line.strip().startswith("deb ")
    ]
    for deb_line in deb_lines:
        src_line = deb_line.replace("deb ", "deb-src ", 1)
        if src_line not in content:
            content += f"\n{src_line}"

    if "deb-src" not in content:
        distro, codename = "debian", "stable"
        if os.path.exists("/etc/os-release"):
            with open("/etc/os-release", "r") as f:
                for line in f:
                    if line.startswith("ID="):
                        distro = line.split("=")[1].strip().strip('"')
                    elif line.startswith("VERSION_CODENAME="):
                        codename = line.split("=")[1].strip().strip('"')

        if distro == "debian":
            content += f"\ndeb-src http://deb.debian.org/debian {codename} main"
            content += f"\ndeb-src http://deb.debian.org/debian {codename}-updates main"
        elif distro == "ubuntu":
            content += (
                f"\ndeb-src http://archive.ubuntu.com/ubuntu {codename} main universe"
            )
            content += f"\ndeb-src http://archive.ubuntu.com/ubuntu {codename}-updates main universe"

        logger.debug(f"Added deb-src lines for {distro}/{codename}")
    try:
        with open(sources_file, "w") as f:
            f.write(content)
    except OSError as e:
        logger.warning(f"Could not write {sources_file}: {e}")


def setup_singularity_environment(workdir: str) -> None:
    """Run all Singularity environment setup."""
    setup_workdir(workdir)
    setup_dpkg_for_overlay()
    setup_common_directories()
    setup_fake_sudo()

    try:
        setup_apt_sources()
    except Exception as e:
        logger.warning(f"Could not setup apt sources: {e}")

    os.environ["SINGULARITY_WORKDIR"] = workdir
    logger.debug("Singularity environment setup complete")


# =============================================================================
# Main Entry Point
# =============================================================================


def main():
    parser = argparse.ArgumentParser(
        description="FastAPI server for Singularity container"
    )
    parser.add_argument("--port", required=True, help="Port to listen on")
    parser.add_argument("--workdir", type=str, default="/app", help="Working directory")
    args = parser.parse_args()
    if (
        len(args.port) > 5
        or not args.port.isascii()
        or not args.port.isdecimal()
        or not 1 <= int(args.port) <= 65535
    ):
        parser.error("--port must be between 1 and 65535")
    args.port = int(args.port)
    try:
        _validate_path(args.workdir)
    except ValueError as exc:
        parser.error(str(exc))

    setup_logging()

    logger.debug(f"Starting server on port {args.port}, workdir={args.workdir}")

    setup_singularity_environment(args.workdir)

    options: Dict[str, Any] = {}
    try:
        params = inspect.signature(uvicorn.run).parameters
        if "timeout_graceful_shutdown" in params:
            options["timeout_graceful_shutdown"] = 5
        if "timeout_keep_alive" in params:
            options["timeout_keep_alive"] = 120
    except (ValueError, TypeError):
        pass
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=args.port,
        access_log=False,
        server_header=False,
        **options,
    )


if __name__ == "__main__":
    main()
