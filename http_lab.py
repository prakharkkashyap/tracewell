"""Collect response codes from five temporary loopback HTTP services."""
from contextlib import ExitStack
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from threading import Thread
from time import perf_counter_ns
from uuid import uuid4

from pipeline import GRAPH


def capture(fault, *, traces=None):
    if fault not in ("payments", "healthy"):
        raise ValueError("unknown experiment")
    ports = {}
    rows = []

    def request(service, route, trace_id, parent=None):
        span_id = uuid4().hex[:16]
        span = dict(id=span_id, parent=parent, service=service)
        spans.append(span)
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
            observed[service].append(response.status)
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
            if incoming != active_id or not current or current != spans[-1]["id"]:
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
            elif name == "payments" and fault == "payments" and 45 <= step < 50:
                status = 503
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

    active_id = uuid4().hex
    spans = []
    with ExitStack() as stack:
        for name in GRAPH:
            server = stack.enter_context(HTTPServer(("127.0.0.1", 0), Service))
            server.service = name
            ports[name] = server.server_port
            thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.shutdown)

        # Each request chain finishes before advancing the logical clock.
        for step in range(60):
            observed = {name: [] for name in ports}
            for route in ("/search", "/cart", "/pay"):
                active_id = uuid4().hex
                spans = []
                request("gateway", route, active_id)
                if traces is not None:
                    traces.append(dict(id=active_id, step=step, route=route, spans=spans))
            for service, codes in observed.items():
                failures = [code for code in codes if code >= 500]
                rows.append(json.dumps(dict(service=service, minute=step, requests=len(codes),
                                            errors=len(failures),
                                            signal=f"HTTP {failures[0]}" if failures else "")))
    return tuple(rows)
