"""Serve Flume's local workspace, including the compiled React client."""

import argparse
from pathlib import Path

import httpx
import uvicorn

from .app import ROOT, create_app
from .client import local_client, ready
from .models import DEFAULT_PORT


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--database", type=Path, default=ROOT / ".local/desk/sessions.sqlite3")
    parser.add_argument("--reuse", action="store_true", help="Keep a running workspace on the same port")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Invalid loopback port")
    if args.reuse:
        with local_client(args.port) as client:
            try:
                if ready(client):
                    print(f"工作台已在运行 · http://127.0.0.1:{args.port}/")
                    return
            except (httpx.HTTPError, ValueError, RuntimeError):
                parser.error("无法确认端口上的服务，请检查端口占用。")
    uvicorn.run(
        create_app(args.database, args.port),
        host="127.0.0.1",
        port=args.port,
        access_log=False,
        proxy_headers=False,
        timeout_graceful_shutdown=5,
    )


if __name__ == "__main__":
    main()
