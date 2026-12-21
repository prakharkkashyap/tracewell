import io
import json
import os
import unittest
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

    def test_noise(self):
        scores = benchmark(3)
        self.assertGreater(scores["graph_hits"],scores["earliest_hits"])
        self.assertEqual(scores["false_alarms"],0)
        self.assertGreater(scores["graph_hits"],scores["peak_hits"])
