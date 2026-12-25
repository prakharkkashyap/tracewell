import json
import unittest
from unittest.mock import patch

from app import run
from http_lab import capture


@patch.dict("os.environ", {"TRACE_URL": ""})
class LocalTraffic(unittest.TestCase):
    def test_failure_and_recovery(self):
        rows = capture("payments")
        self.assertEqual(len(rows), 300)
        self.assertEqual(sum(json.loads(r)["requests"] for r in rows), 540)
        report = run("local", "What failed?", lab=rows)
        self.assertEqual(report["source"], "http")
        self.assertFalse(report["missing"])
        self.assertEqual(report["alerts"][0]["service"], "payments")
        for service, peak in [("payments", 100), ("checkout", 50), ("gateway", 33.33),
                              ("inventory", 0), ("search", 0)]:
            self.assertEqual(report["series"][service], [0]*45 + [peak]*5 + [0]*10)
        self.assertEqual({a["signal"] for a in report["alerts"]}, {"HTTP 503", "HTTP 502"})

    def test_no_fault(self):
        report = run("local", "Check", lab=capture("healthy"))
        self.assertEqual(report["alerts"], [])
        self.assertEqual(report["sample"]["errors"], 0)

    def test_requires_explicit_capture(self):
        with self.assertRaises(ValueError):
            run("local", "Check")

    def test_trace_correlation_and_recovery(self):
        traces = []
        rows = capture("payments", traces=traces)
        report = run("local", "Check", lab=rows, traces=traces)
        self.assertEqual(len({t["id"] for t in report["traces"]}), 180)
        failed = []
        for trace in report["traces"]:
            spans = trace["spans"]
            self.assertEqual(len(spans), 3)
            self.assertEqual([s["parent"] for s in spans],
                             [None, spans[0]["id"], spans[1]["id"]])
            self.assertTrue(all(s["duration_ms"] >= 0 for s in spans))
            codes = [s["status"] for s in spans]
            if codes[0] >= 500:
                failed.append((trace["step"], trace["route"]))
                self.assertEqual(codes, [502, 502, 503])
                self.assertEqual([s["service"] for s in spans],
                                 ["gateway", "checkout", "payments"])
            else:
                self.assertEqual(codes, [200, 200, 200])
        self.assertEqual(failed, [(i, "/pay") for i in range(45, 50)])
        self.assertEqual(run("payments", "Check", traces=traces)["traces"], [])

    def test_three_gateway_handlers_overlap_without_crossing_traces(self):
        from http.server import ThreadingHTTPServer
        from threading import Barrier

        rounds = []
        barrier = Barrier(3, action=lambda: rounds.append(True), timeout=2)
        original = ThreadingHTTPServer.process_request_thread

        def overlap(server, sock, address):
            if server.service == "gateway":
                barrier.wait()
            original(server, sock, address)

        traces = []
        with patch.object(ThreadingHTTPServer, "process_request_thread", overlap):
            rows = capture("payments", traces=traces)
        self.assertEqual(len(rounds), 60)
        paths = {"/search": ["gateway", "search", "inventory"],
                 "/cart": ["gateway", "checkout", "inventory"],
                 "/pay": ["gateway", "checkout", "payments"]}
        self.assertEqual([(t["step"], t["route"]) for t in traces],
                         [(i, route) for i in range(60) for route in paths])
        self.assertEqual(len({s["id"] for t in traces for s in t["spans"]}), 540)
        for trace in traces:
            self.assertEqual([s["service"] for s in trace["spans"]], paths[trace["route"]])
        for raw in rows:
            row = json.loads(raw)
            codes = [s["status"] for t in traces if t["step"] == row["minute"]
                     for s in t["spans"] if s["service"] == row["service"]]
            self.assertEqual((row["requests"], row["errors"]),
                             (len(codes), sum(c >= 500 for c in codes)))
