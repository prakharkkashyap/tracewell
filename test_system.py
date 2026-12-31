import io
import json
import os
import tempfile
import unittest

from app import run
from unittest.mock import patch

from analyst import explain
from benchmark import benchmark
from pipeline import BOOKS, GRAPH, connect, ingest, investigate, replay


class System(unittest.TestCase):
    def setUp(self):
        self.db = connect()
        self.addCleanup(self.db.close)
        self.rows = list(replay())
        ingest(self.db, self.rows)
        self.result = investigate(self.db)

    def test_replay(self):
        self.assertEqual(ingest(self.db, reversed(self.rows))["duplicates"], 300)

    def test_reject_conflict(self):
        conflict = dict(json.loads(self.rows[0]), errors=0)
        bad = ["{", "null", json.dumps(conflict), json.dumps(dict(conflict, requests=True))]
        self.assertEqual(ingest(self.db,bad)["rejected"],4)
        self.assertEqual(investigate(self.db),self.result)

    def test_atomicity(self):
        def broken():
            yield "bad"
            raise RuntimeError
        with self.assertRaises(RuntimeError):
            ingest(self.db,broken())
        self.assertEqual(self.db.execute("SELECT count(*) FROM rejects").fetchone()[0],0)

    def test_gap(self):
        self.db.execute("DELETE FROM metrics WHERE service='gateway' AND minute=4")
        self.assertEqual(investigate(self.db)["missing"],["gateway"])

    def test_timeline(self):
        self.assertEqual([(a["service"],a["onset"]) for a in self.result["alerts"]],
                         [("payments",45),("checkout",46),("gateway",47)])
        self.assertEqual(self.result["alerts"][0]["check"],BOOKS["payments"][1])

    def test_unknown_citations(self):
        for invalid in [None, [], ["search"], "payments", [{}]]:
            reply = explain(self.result,"?",lambda *_:dict(answer="bad", sources=invalid))
            self.assertTrue(reply["mode"].startswith("rules"))

    def test_timeout(self):
        def fail(*args):
            raise TimeoutError
        self.assertIn("unavailable",explain(self.result,"?",fail)["mode"])

    @patch.dict(os.environ, TRACE_URL="http://localhost/mock",TRACE_MODEL="test")
    @patch("urllib.request.urlopen")
    def test_chat_contract(self, send):
        response = json.dumps(dict(answer="Check issuer",sources=["payments"]))
        send.return_value = io.BytesIO(json.dumps(dict(choices=[dict(message=dict(content=response))])).encode())
        self.assertEqual(explain(self.result,"why")["mode"],"model")
        request = json.loads(send.call_args.args[0].data)
        self.assertEqual(request["model"],"test")
        self.assertIn("issuer timeout", request["messages"][1]["content"])

    def test_sample_matches_alert_and_chart(self):
        report = run("payments", "?")
        self.assertEqual(report["source"], "simulation")
        sample = report["sample"]
        self.assertEqual(sample["minute"], report["alerts"][0]["onset"])
        self.assertEqual(sample["service"], "payments")
        self.assertEqual(sample["rate"], report["series"]["payments"][45])
        self.assertAlmostEqual(sample["rate"], 100 * sample["errors"] / sample["requests"], places=2)

    def test_imported_sample_requires_complete_window(self):
        with tempfile.TemporaryDirectory() as folder:
            path = folder + "/example.db"
            db = connect(path)
            self.addCleanup(db.close)
            def reading(t):
                return json.dumps(dict(service="search", minute=t, requests=80,
                                       errors=2, signal=""))
            ingest(db, map(reading, range(100, 159)))
            self.assertIsNone(run("warehouse", "?", path)["sample"])
            ingest(db, [reading(159)])
            report = run("warehouse", "?", path)
            self.assertEqual(report["source"], "warehouse")
            self.assertEqual(report["sample"], dict(service="search", minute=159,
                                                    requests=80, errors=2, rate=2.5))

    def test_noise(self):
        scores = benchmark(3)
        self.assertGreater(scores["graph_hits"],scores["earliest_hits"])
        self.assertEqual(scores["false_alarms"],0)
        self.assertGreater(scores["graph_hits"],scores["peak_hits"])

    @patch.dict(os.environ, TRACE_URL="")
    def test_isolated_late_bucket_and_backfill(self):
        with tempfile.TemporaryDirectory() as folder:
            path = folder + "/late.db"
            db = connect(path)
            try:
                ingest(db, reversed(self.rows))
                def reading(t):
                    return json.dumps(dict(service="search", minute=t, requests=100,
                                           errors=0, signal=""))
                ingest(db, [reading(200)])
                report = run("warehouse", "?", path)
                self.assertEqual(report["end"], 59)
                self.assertEqual(report["latest"], 200)
                self.assertEqual(report["alerts"][0]["service"], "payments")
                self.assertEqual(report["series"], self.result["series"])
                # A gap must not be filled from a different service or time range.
                ingest(db, map(reading, range(142, 200)))
                self.assertEqual(run("warehouse", "?", path)["end"], 59)
                ingest(db, [reading(141)])
                report = run("warehouse", "?", path)
                self.assertEqual(report["end"], 200)
                self.assertEqual(list(report["series"]), ["search"])
                self.assertFalse(report["alerts"])
            finally:
                db.close()


class DetectionWindow(unittest.TestCase):
    def report(self, start, end=59, stop=None):
        db = connect()
        try:
            ingest(db, (json.dumps(dict(service="payments", minute=t, requests=100,
                                        errors=33 if start <= t and (stop is None or t < stop) else 1,
                                        signal="")) for t in range(end+1)))
            return investigate(db, end)
        finally:
            db.close()

    def test_start_sweep(self):
        for start in range(10, 58):
            with self.subTest(start=start):
                lead = self.report(start)["alerts"][0]
                self.assertEqual((lead["onset"], lead["baseline"]), (start, 1))

    def test_pending_then_confirmed_or_recovered(self):
        for start in (58, 59):
            report = self.report(start)
            self.assertFalse(report["alerts"])
            self.assertEqual(report["pending"][0]["onset"], start)
            self.assertEqual(self.report(start, start+2)["alerts"][0]["onset"], start)
        for start in (10, 41, 57):
            report = self.report(start, stop=start+2)
            self.assertFalse(report["alerts"] or report["pending"])

    def test_history_before_visible_window(self):
        self.assertEqual(self.report(60,119)["alerts"][0]["onset"], 60)
