import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from analyst import explain, explain_lab
from pipeline import GRAPH, connect, correlate_lab, ingest, latest_report, replay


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
            if (self.path != "/api/investigate" or not 0<size<=4096 or
                    self.headers.get("Content-Type") != "application/json" or
                    self.headers.get("Host") not in ("localhost:8765","127.0.0.1:8765")):
                raise ValueError
            body = json.loads(self.rfile.read(size))
            q = body["question"]
            if not isinstance(q,str) or not 0<len(q)<=500:
                raise ValueError
            data = run(body["scenario"], q, self.server.path, self.server.lab, self.server.traces)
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
        server.lab = None
        server.traces = []
        if args.http_lab:
            from http_lab import capture
            server.lab = capture(args.http_lab, traces=server.traces)
        print("http://127.0.0.1:8765", flush=True)
        server.serve_forever()
