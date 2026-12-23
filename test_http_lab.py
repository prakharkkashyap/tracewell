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
