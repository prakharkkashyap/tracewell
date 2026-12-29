"""Collect response codes from five temporary loopback HTTP services."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from time import perf_counter_ns
from uuid import uuid4

from pipeline import GRAPH


def capture(fault, *, traces=None, duration=5):
    if type(duration) is not int or duration not in (3, 5, 10):
        raise ValueError("invalid duration")
    if fault not in ("payments", "inventory", "healthy"):
        raise ValueError("unknown experiment")
    ports = {}
    rows = []

    def request(service, route, trace_id, parent=None):
        span_id = uuid4().hex[:16]
        span = dict(id=span_id, parent=parent, service=service)
        active[trace_id]["spans"].append(span)
        started = perf_counter_ns()
        conn = HTTPConnection("127.0.0.1", ports[service], timeout=3)
        try:
            conn.request("GET", route, headers={"X-Trace-Id": trace_id, "X-Span-Id": span_id})
            response = conn.getresponse()
            response.read()
            if response.status not in (200, 502, 503):
                raise RuntimeError("unexpected HTTP response")
            span.update(status=response.status,
                        duration_ms=round((perf_counter_ns() - started) / 1e6, 3))
            return response.status
        finally:
            conn.close()

    class Service(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            name = self.server.service
            route = self.path
            incoming = self.headers.get("X-Trace-Id")
            current = self.headers.get("X-Span-Id")
            trace = active.get(incoming)
            if not trace or trace["route"] != route or not trace["spans"]:
                return self.send_error(400)
            call = trace["spans"][-1]
            if current != call["id"] or name != call["service"]:
                return self.send_error(400)

            def downstream(target):
                return request(target, route, incoming, current)

            status = 200
            if name == "gateway":
                target = "search" if route == "/search" else "checkout"
                if downstream(target) >= 500:
                    status = 502
            elif name == "checkout" and route == "/pay":
                if downstream("payments") >= 500:
                    status = 502
            elif name in ("checkout", "search"):
                if downstream("inventory") >= 500:
                    status = 502
            elif name == fault and 45 <= trace["step"] < 45 + duration and (
                    name == "payments" or route == "/search"):
                status = 503
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

    active = {}
    completed = []
    with ExitStack() as stack:
        for name in GRAPH:
            server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Service))
            server.service = name
            ports[name] = server.server_port
            thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.shutdown)

        routes = ("/search", "/cart", "/pay")
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=len(routes)))
        for step in range(60):
            # Publish a fixed registry before dispatch. Each chain owns its spans.
            batch = [dict(id=uuid4().hex, step=step, route=route, spans=[])
                     for route in routes]
            active = {t["id"]: t for t in batch}
            pending = [pool.submit(request, "gateway", t["route"], t["id"])
                       for t in batch]
            for future in pending:
                future.result()

            # Reduce only complete chains, in route order regardless of arrival.
            observed = {name: [] for name in ports}
            for trace in batch:
                for span in trace["spans"]:
                    observed[span["service"]].append(span["status"])
            completed.extend(batch)
            for service, codes in observed.items():
                failures = [code for code in codes if code >= 500]
                rows.append(json.dumps(dict(service=service, minute=step, requests=len(codes),
                                            errors=len(failures),
                                            signal=f"HTTP {failures[0]}" if failures else "")))
    if traces is not None:
        traces.extend(completed)
    return tuple(rows)
