"""Join docker compose exec -T stdio to a private, container-local socket."""

import os
import select
import socket
import sys
import time

from . import SOCKET


def relay() -> None:
    with socket.socket(socket.AF_UNIX) as peer:
        deadline = time.monotonic() + 10
        while True:
            try:
                peer.connect(SOCKET)
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        while True:
            ready, _, _ = select.select([peer.fileno(), 0], [], [])
            if 0 in ready:
                outgoing = os.read(0, 65536)
                if not outgoing:
                    return
                peer.sendall(outgoing)
            if peer.fileno() in ready:
                incoming = peer.recv(65536)
                if not incoming:
                    return
                sys.stdout.buffer.write(incoming)
                sys.stdout.buffer.flush()


if __name__ == "__main__":
    relay()
