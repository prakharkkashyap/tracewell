import argparse
import json
import sys
from threading import Lock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from analyst import explain, explain_lab
from pipeline import GRAPH, connect, correlate_lab, ingest, latest_report, reconcile_lab, replay


def run(scenario, question, path=None, lab=None, traces=None):
    if scenario == "warehouse" and path:
        db = connect(path)
    elif scenario == "local" and lab:
        db = connect()
        ingest(db, lab)
    elif scenario in GRAPH or scenario == "healthy":
        db = connect()
        ingest(db, replay(scenario))
    else:
        raise ValueError
    try:
        report = latest_report(db)
        if scenario == "local" and traces:
            correlate_lab(report, traces)
        source = {"warehouse": "warehouse", "local": "http"}.get(scenario, "simulation")
        return dict(**report, source=source,
                    traces=(traces or []) if scenario == "local" else [],
                    brief=(explain_lab(report, traces, question) if scenario == "local"
                           else explain(report, question)))
    finally:
        db.close()


class Lab:
    """One complete snapshot at a time, shared by local dashboard tabs."""

    def __init__(self, fault):
        self.lock = Lock()
        self.refresh(fault, 5)

    def refresh(self, fault, duration):
        from http_lab import capture
        if not self.lock.acquire(blocking=False):
            raise BlockingIOError("experiment in progress")
        try:
            traces = []
            rows = capture(fault, duration=duration, traces=traces)
            # Validate in isolation before changing what other tabs can read.
            db = connect()
            try:
                stats = ingest(db, rows)
                if stats["rejected"] or stats["inserted"] != 60 * len(GRAPH):
                    raise RuntimeError("invalid lab metrics")
                if reconcile_lab(latest_report(db), traces) is None:
                    raise RuntimeError("inconsistent lab capture")
            except (ValueError, TypeError, KeyError) as exc:
                raise RuntimeError("invalid lab capture") from exc
            finally:
                db.close()
            info = dict(fault=fault, duration=duration, id=traces[0]["id"])
            self.snapshot = (rows, traces, info)
            return self.snapshot
        finally:
            self.lock.release()


class Handler(BaseHTTPRequestHandler):
    def send(self, data, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime+"; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path != "/":
            return self.send_error(404)
        html = Path(__file__).with_name("index.html").read_text()
        if self.server.lab:
            html = html.replace("<!--lab-->", '<option value="local">Local HTTP</option>')
        self.send(html.replace("<!--warehouse-->", "<option>warehouse</option>" if self.server.path else "").encode(), "text/html")

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if (self.path not in ("/api/investigate", "/api/experiment") or not 0<size<=4096 or
                    self.headers.get("Content-Type") != "application/json" or
                    self.headers.get("Host") not in ("localhost:8765","127.0.0.1:8765")):
                raise ValueError
            body = json.loads(self.rfile.read(size))
            q = body["question"]
            if not isinstance(q,str) or not 0<len(q)<=500:
                raise ValueError
            lab = self.server.lab
            scenario = body["scenario"]
            if self.path == "/api/experiment":
                if not lab or scenario != "local":
                    raise ValueError
                snapshot = lab.refresh(body["fault"], body["duration"])
            elif scenario == "local" and lab:
                snapshot = lab.snapshot
            else:
                snapshot = (None, None, None)
            rows, traces, info = snapshot
            data = run(scenario, q, self.server.path, rows, traces)
            data["experiment"] = info
        except BlockingIOError:
            return self.send_error(409)
        except (OSError, RuntimeError):
            return self.send_error(503)
        except (ValueError, TypeError, KeyError):
            return self.send_error(400)
        self.send(json.dumps(data).encode(), "application/json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db")
    parser.add_argument("--load", action="store_true")
    parser.add_argument("--generate", choices=[*GRAPH, "healthy"])
    parser.add_argument("--http-lab", choices=["payments", "inventory", "healthy"])
    args = parser.parse_args()
    if args.generate:
        print(*replay(args.generate), sep="\n")
    elif args.load:
        if not args.db:
            parser.error("--load requires --db")
        print(ingest(connect(args.db), sys.stdin))
    else:
        server = ThreadingHTTPServer(("127.0.0.1",8765), Handler)
        server.path = args.db
        server.lab = Lab(args.http_lab) if args.http_lab else None
        print("http://127.0.0.1:8765", flush=True)
        server.serve_forever()
