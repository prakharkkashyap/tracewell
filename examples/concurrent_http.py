"""Two overlapping requests, one controlled 503, one optional retry."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from multiprocessing import Pipe, Process
import sys
from threading import Barrier, Thread

from opentelemetry.propagate import extract, inject
from opentelemetry.trace import StatusCode
from sdk_export import emit, tracer


def serve(pipe):
    worker = tracer("renderer")
    overlap = Barrier(2, timeout=5)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            with worker.start_as_current_span("render", context=extract(self.headers)) as span:
                if self.path != "/retry":
                    overlap.wait()
                failed = self.path == "/unavailable"
                span.set_status(StatusCode.ERROR if failed else StatusCode.OK)
                self.send_response(503 if failed else 200)
                self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.daemon_threads = False
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        pipe.send(server.server_port)
        pipe.recv()
        server.shutdown()
        thread.join()
    emit()


def run():
    local, remote = Pipe()
    process = Process(target=serve, args=(remote,))
    process.start()
    remote.close()
    try:
        port = local.recv()
        frontend = tracer("catalog")

        def fetch(path):
            with frontend.start_as_current_span("view", attributes={"http.route": "/view"}) as root:
                headers = {}
                inject(headers)
                for attempt in range(2):
                    conn = HTTPConnection("127.0.0.1", port, timeout=8)
                    try:
                        conn.request("GET", path if not attempt else "/retry", headers=headers)
                        response = conn.getresponse()
                        response.read()
                    finally:
                        conn.close()
                    if response.status == 200 or "--retry" not in sys.argv:
                        break
                root.set_status(StatusCode.OK if response.status == 200 else StatusCode.ERROR)

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(fetch, ["/unavailable", "/ready"]))
    finally:
        local.send("stop")
        process.join()
    if process.exitcode:
        raise RuntimeError("renderer failed")
    emit()


if __name__ == "__main__":
    run()
