"""Serve the built web client against test-only stdio peers for browser verification."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

from server.config import Options
from server.desk.app import build_app
from server.desk.codex import Codex
from tests.test_acp import agent


def peers() -> Options:
    return Options(acp_agents={"claude": agent(timeout=25), "agy": agent(timeout=25), "codex": agent(mode="read-only")})


def local_codex(directory: Path) -> Codex:
    (directory / "test-workspace").touch()
    return Codex(str(Path(__file__).with_name("codex_peer.py").absolute()))


if __name__ == "__main__":
    with TemporaryDirectory(prefix="flume-browser-") as temp:
        os.environ["CODEX_HOME"] = temp
        root = Path(temp)
        api = build_app(peers(), {}, root / "test.sqlite3", local_codex(root))
        uvicorn.run(api, host="127.0.0.1", port=21728, access_log=False, proxy_headers=False)
