"""Ephemeral real sockets for the API tests and browser fixtures."""

from contextlib import contextmanager
import socket
import threading

import uvicorn


class LiveServer:
    def __init__(self, app, host="127.0.0.1", port=0, **options):
        self.socket = socket.socket()
        self.socket.bind((host, port))
        self.server_address = self.socket.getsockname()
        self.server_port = self.server_address[1]
        self.url = f"http://127.0.0.1:{self.server_port}"
        ready = threading.Event()

        class Server(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets)
                ready.set()

        settings = dict(ws="none", access_log=False, log_level="warning", log_config=None, proxy_headers=False)
        self.server = Server(uvicorn.Config(app, **(settings | options)))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.socket]}, daemon=True)
        self.thread.start()
        if not ready.wait(5):
            self.close()
            raise TimeoutError("The test API did not start")

    def close(self):
        self.server.should_exit = True
        self.thread.join(5)
        self.socket.close()
        assert not self.thread.is_alive()


@contextmanager
def live_api(app):
    server = LiveServer(app)
    try:
        yield server.url
    finally:
        server.close()
