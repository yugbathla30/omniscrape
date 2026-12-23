"""Run the demo site from tests or from the command line."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import uvicorn

from testsite.app import app, stats


@contextmanager
def running_site(host: str = "127.0.0.1", port: int = 0) -> Iterator[str]:
    """Serve the site in a background thread and yield its base URL. Port 0 picks a free port."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((host, port))
    server = uvicorn.Server(
        uvicorn.Config(
            app, log_level="warning", access_log=False, lifespan="off", timeout_graceful_shutdown=2
        )
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, name="testsite", daemon=True)
    stats.reset()
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("The test site did not start")
        time.sleep(0.01)
    try:
        yield f"http://{host}:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()


def serve(host: str = "127.0.0.1", port: int = 9000) -> None:
    """Serve the site until interrupted."""
    uvicorn.run(
        app, host=host, port=port, log_level="info", access_log=False, lifespan="off", server_header=False
    )
