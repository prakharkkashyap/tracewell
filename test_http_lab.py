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

    def test_partial_inventory_outage(self):
        traces = []
        rows = capture("inventory", traces=traces)
        baseline = run("local", "Check", lab=rows)
        self.assertEqual(baseline["alerts"][0]["service"], "search")
        report = run("local", "Check", lab=rows, traces=traces)
        lead = report["alerts"][0]
        self.assertEqual((lead["service"], lead["peak"]), ("inventory", 50))
        self.assertEqual(lead["failed_paths"], 5)
        self.assertEqual(report["sample"]["service"], "inventory")
        self.assertEqual(report["sample"]["requests"], 2)
        for subset in (traces[:-1], traces[:-1] + traces[:1]):
            fallback = run("local", "Check", lab=rows, traces=subset)
            self.assertEqual(fallback["alerts"], baseline["alerts"])
        traces[135]["spans"][2]["parent"] = "broken"
        self.assertEqual(run("local", "?", lab=rows, traces=traces)["alerts"],
                         baseline["alerts"])

    def test_reject_damaged_snapshot_before_publication(self):
        from app import Lab
        from copy import deepcopy
        lab = Lab("healthy")
        original = lab.snapshot
        valid = []
        rows = capture("payments", traces=valid)
        for damage in ("missing", "duplicate", "timing", "counts", "parent", "conflict"):
            def damaged(*args, traces, **kwargs):
                traces.extend(deepcopy(valid))
                if damage == "missing":
                    traces.pop()
                elif damage == "duplicate":
                    traces[-1]["id"] = traces[0]["id"]
                elif damage == "timing":
                    traces[-1]["spans"][0]["duration_ms"] = float("nan")
                elif damage == "parent":
                    traces[-1]["spans"][1]["parent"] = None
                elif damage == "conflict":
                    return rows + (json.dumps(dict(json.loads(rows[0]), requests=100)),)
                elif damage == "counts":
                    return original[0]
                return rows

            with self.subTest(damage=damage), patch("http_lab.capture", damaged):
                with self.assertRaises(RuntimeError):
                    lab.refresh("payments", 5)
                self.assertIs(lab.snapshot, original)
        self.assertEqual(len(lab.refresh("payments", 5)[1]), 180)

    def test_experiment_snapshot_is_atomic(self):
        from app import Lab
        lab = Lab("healthy")
        original = lab.snapshot
        for fault, duration in [("unknown", 5), ("payments", True), ("payments", 100)]:
            with self.assertRaises(ValueError):
                lab.refresh(fault, duration)
            self.assertIs(lab.snapshot, original)
        with lab.lock, self.assertRaises(BlockingIOError):
            lab.refresh("inventory", 3)
        with patch("http_lab.capture", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                lab.refresh("payments", 3)
        self.assertIs(lab.snapshot, original)
        rows, traces, info = lab.refresh("inventory", 10)
        self.assertNotEqual(info["id"], original[2]["id"])
        report = run("local", "?", lab=rows, traces=traces)
        self.assertEqual(report["alerts"][0]["failed_paths"], 10)
        self.assertEqual(report["series"]["inventory"][54:56], [50, 0])
