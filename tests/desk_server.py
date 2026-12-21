"""Serve the built web client against test-only stdio peers for browser verification."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from pydantic import SecretStr

from acp_flume.acp import ACPAgent
from server.config import Options
from server.desk.app import build_app
from server.desk.codex import Codex
from server.desk.models import DEFAULT_PORT
from tests.test_acp import agent


def level_peer(name: str, *, trace: Path | None = None, limited: Path | None = None) -> ACPAgent:
    spec = agent(timeout=25, mode="read-only" if name == "codex" else None, effort_id="custom")
    env = {**spec.env, "TEST_HARNESS": SecretStr(name)}
    if trace:
        env["TEST_CONFIG_LOG"] = SecretStr(str(trace))
    if limited:
        env["TEST_LIMITED"] = SecretStr(str(limited))
    return spec.model_copy(update={"env": env})


def peers() -> Options:
    return Options(acp_agents={name: level_peer(name) for name in ("claude", "agy", "codex")})


def local_codex(directory: Path, *, port: int = DEFAULT_PORT) -> Codex:
    (directory / "test-workspace").touch()
    return Codex(str(Path(__file__).with_name("codex_peer.py").absolute()), port=port)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="flume-browser-") as temp:
        os.environ["CODEX_HOME"] = temp
        root = Path(temp)
        (root / "native-project").symlink_to(Path(__file__).resolve().parent)
        api = build_app(peers(), {}, root / "test.sqlite3", local_codex(root, port=21728), listen=True)
        uvicorn.run(api, host="127.0.0.1", port=21728, access_log=False, proxy_headers=False)
