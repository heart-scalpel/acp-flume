"""One local worker, two outbound Compose exec streams. No listening host port or shared Docker socket."""

import asyncio
import fcntl
import logging
import os
import signal
from contextlib import suppress
from pathlib import Path

from server.config import Options
from server.desk.codex import Codex

from .config import PublicConfig, local_config
from .protocol import LIMIT, Service
from .worker import Worker

logger = logging.getLogger(__name__)
COMPOSE = ("docker", "compose", "-f", "compose.stack.yaml")
STATE = Path(os.environ.get("FLUME_STACK_DIR", ".local/stack"))


async def _link(service: Service, worker: Worker) -> None:
    process = await asyncio.create_subprocess_exec(
        *COMPOSE,
        "exec",
        "-T",
        service,
        "python",
        "-m",
        "server.stack.relay",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        limit=LIMIT,
    )
    assert process.stdin and process.stdout
    try:
        await worker.serve(process.stdout, process.stdin)
    finally:
        process.stdin.close()
        try:
            async with asyncio.timeout(3):
                await process.wait()
        except TimeoutError:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()


async def connect(service: Service, opts: Options, spec: PublicConfig, codex: Codex, bindings: Path) -> None:
    delay = 1
    while True:
        started = asyncio.get_running_loop().time()
        try:
            await _link(service, Worker(opts, spec, codex, bindings, service))
        except Exception as exc:
            logger.warning("%s link disconnected: %s", service, type(exc).__name__)
        if asyncio.get_running_loop().time() - started > 30:
            delay = 1
        await asyncio.sleep(delay)
        delay = min(delay * 2, 10)


async def run(opts: Options, spec: PublicConfig, codex: Codex, state: Path) -> None:
    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, shutdown.set)
    async with codex.projects.listen(), asyncio.TaskGroup() as tasks:
        desk = tasks.create_task(connect("desk", opts, spec, codex, state / "bindings"))
        gateway = tasks.create_task(connect("gateway", opts, spec, codex, state / "bindings"))
        while not shutdown.is_set() and await asyncio.to_thread((state / "run").is_file):
            with suppress(TimeoutError):
                await asyncio.wait_for(shutdown.wait(), timeout=1)
        desk.cancel()
        gateway.cancel()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    with (STATE / "worker.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        options, public = local_config(int(os.environ["DESK_PORT"]))
        asyncio.run(run(options, public, Codex(port=public.port), STATE))
