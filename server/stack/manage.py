"""Build, start and stop the Compose stack together with its desktop worker."""

import argparse
import errno
import fcntl
import hashlib
import json
import os
import socket
import subprocess
import sys
import tarfile
import time
from io import BytesIO
from pathlib import Path

import httpx
from acp.transports import default_environment
from pydantic import TypeAdapter

from acp_flume.acp import project_environment
from server.config import Options
from server.desk.codex import Codex
from server.desk.models import DEFAULT_PORT, READY

from .config import Port, PublicConfig, local_config
from .host import COMPOSE, STATE


def build() -> str:
    # A fresh, allowlisted context also avoids stale file metadata on virtualized filesystems.
    rules = Path(".dockerignore").read_text().splitlines()
    includes = ["Dockerfile", ".dockerignore", *(s[1:] for s in rules if s.startswith("!"))]
    context = BytesIO()
    with tarfile.open(fileobj=context, mode="w") as archive:
        for pattern in includes:
            for src in sorted(Path.cwd().glob(pattern)):
                relative = src.relative_to(Path.cwd())
                if relative.as_posix() in rules:
                    continue
                if src.resolve() != src or not src.is_file():
                    raise ValueError(f"拒绝打包链接或非常规文件 {relative}")
                data = src.read_bytes()
                item = tarfile.TarInfo(relative.as_posix())
                item.size = len(data)
                archive.addfile(item, BytesIO(data))
    image = os.environ.get("FLUME_STACK_IMAGE", "acp-flume-stack:local")
    payload = context.getvalue()
    digest = hashlib.sha256(payload).hexdigest()
    label = "io.acp-flume.build"
    cached = subprocess.run(
        ["docker", "image", "inspect", "--format", f'{{{{index .Config.Labels "{label}"}}}}', image],
        capture_output=True,
        text=True,
        check=False,
    )
    if cached.returncode != 0 or cached.stdout.strip() != digest:
        subprocess.run(
            ["docker", "build", "--label", f"{label}={digest}", "--tag", image, "-"], input=payload, check=True
        )
    return digest


def _worker_version(build_digest: str, options: Options, public: PublicConfig) -> str:
    # The public handshake intentionally excludes host settings. Hash the
    # resolved values locally, including ACP env values masked by SecretStr.
    inputs = {
        "build": build_digest,
        "routes": public.hello("desk").config,
        "options": options.model_dump(mode="json"),
        "acp_environment": default_environment(),
        "project_environment": project_environment(),
        "overrides": {
            name: {key: value.get_secret_value() for key, value in agent.env.items()}
            for name, agent in options.acp_agents.items()
        },
        "codex": Codex().executable,
        "codex_environment": Codex.environment(),
        "compose": {
            k: os.getenv(k) for k in ("COMPOSE_PROJECT_NAME", "DOCKER_CONTEXT", "DOCKER_HOST", "DOCKER_CONFIG")
        },
    }
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def _running() -> bool:
    with (STATE / "worker.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def _stop() -> None:
    (STATE / "run").unlink(missing_ok=True)
    deadline = time.monotonic() + 15
    while _running():
        if time.monotonic() > deadline:
            raise RuntimeError("本机连接程序仍在退出，请稍后重试。")
        time.sleep(0.2)


def _launch(version: str) -> subprocess.Popen[bytes]:
    (STATE / "bindings").mkdir(mode=0o700, exist_ok=True)
    (STATE / "run").write_text(version)
    with (STATE / "worker.log").open("ab") as log:
        return subprocess.Popen(
            [sys.executable, "-m", "server.stack.host"],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            env={k: v for k, v in os.environ.items() if k not in {"CODEX_THREAD_ID", "CODEX_SESSION_ID"}},
        )


def _available(port: int, service: str, internal: int) -> bool:
    with socket.socket() as sock:
        # Match the published listener's restart behavior while a previous
        # connection is closing. Never enable sharing with another listener.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            sock.listen()
            return True
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            current = subprocess.run(
                [*COMPOSE, "port", service, str(internal)], capture_output=True, text=True, check=False
            )
            return current.returncode == 0 and current.stdout.strip() == f"127.0.0.1:{port}"


def _port(value: str) -> int:
    if not value.isascii() or not value.isdigit():
        raise ValueError("请指定 1024 至 65535 的端口。")
    return TypeAdapter(Port).validate_python(int(value))


def _wait(port: int, api: int, process: subprocess.Popen[bytes] | None) -> None:
    deadline = time.monotonic() + 90
    reason = ""
    with httpx.Client(trust_env=False, timeout=2) as client:
        while time.monotonic() < deadline:
            if process and process.poll() is not None:
                raise RuntimeError(f"本机连接程序已退出，请查看 {STATE}/worker.log。")
            try:
                desk = client.get(f"http://127.0.0.1:{port}/api/ready")
                gateway = client.get(f"http://127.0.0.1:{api}/ready")
                if (
                    desk.status_code == gateway.status_code == 200
                    and desk.json() == READY
                    and gateway.json() == {"status": "ready"}
                ):
                    return
                reason = f"desk={desk.status_code} gateway={gateway.status_code}"
            except httpx.TransportError as exc:
                reason = type(exc).__name__
            time.sleep(0.5)
    raise RuntimeError(f"等待容器或本机连接超时（{reason}）。请查看 make docker-ps 和 {STATE}/worker.log。")


def up() -> None:
    selection = STATE / "desk.port"
    preferred = os.environ.get("DESK_PORT") or (selection.read_text().strip() if selection.exists() else "")
    port = _port(preferred) if preferred else DEFAULT_PORT
    api = _port(os.environ["UVICORN_PORT"])
    if not preferred and not _available(port, "desk", DEFAULT_PORT):
        port = 21228
    if port == api or not _available(port, "desk", DEFAULT_PORT) or not _available(api, "gateway", 2027):
        raise ValueError("端口已占用或相同，请指定 DESK_PORT 和 UVICORN_PORT 后重试。")
    os.environ["DESK_PORT"] = str(port)
    options, public = local_config(port)
    (STATE / "public.env").write_text(f"FLUME_STACK_SPEC={public.model_dump_json()}\n")
    subprocess.run([*COMPOSE, "config", "--quiet"], check=True)
    version = _worker_version(build(), options, public)
    marker = STATE / "run"
    if _running() and (not marker.exists() or marker.read_text() != version):
        _stop()
    subprocess.run([*COMPOSE, "up", "-d", "--no-build"], check=True)
    process = None if _running() else _launch(version)
    _wait(port, api, process)
    pending = selection.with_suffix(".tmp")
    pending.write_text(str(port))
    pending.replace(selection)
    print(f"实时讨论 · http://127.0.0.1:{port}/#topic/new")
    print(f"Sluice · http://127.0.0.1:{api}/ready · 已连接本机 CLI")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["up", "down", "ps"])
    action = parser.parse_args().action
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "manage.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == "up":
            up()
        elif action == "down":
            _stop()
            subprocess.run([*COMPOSE, "down"], check=True)
            (STATE / "desk.port").unlink(missing_ok=True)
        else:
            subprocess.run([*COMPOSE, "ps"], check=True)
            print("本机连接程序 · " + ("运行中" if _running() else "已停止"))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Compose · {exc}")
