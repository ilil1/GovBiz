"""Isolated Core sidecar. Only forward the fixed probe, never user traffic."""
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from urllib.request import urlopen

case = os.environ["CASE"]
lock = Lock()
counts = dict(samples=0, errors=0, slow=0)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/metrics":
            with lock:
                data = "".join(f'core_probe_{key}{{scenario="{case}"}} {value}\n'
                               for key, value in counts.items())
            self.send_response(200)
        elif self.path == "/api/v1/health":
            started = time.monotonic()
            try:
                with urlopen("http://127.0.0.1:8080/api/v1/health", timeout=4) as response:
                    data = response.read().decode()
                valid = json.loads(data) == {"status": "up", "service": "govbiz-core-service"}
            except (OSError, ValueError):
                valid = False
            if case == "slow":
                time.sleep(2.1)
            error = not valid or case == "error"
            with lock:
                counts["samples"] += 1
                counts["errors"] += int(error)
                counts["slow"] += int(time.monotonic() - started > 2)
            self.send_response(503 if error else 200)
            if error:
                data = "probe failed"
        else:
            return self.send_error(404)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()
        self.wfile.write(data.encode())

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer.request_queue_size = 64
    ThreadingHTTPServer(("", 9091), Handler).serve_forever()
