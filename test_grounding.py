"""Real loopback traffic with scripted model responses."""
import json
import unittest
from unittest.mock import patch

from app import run
from http_lab import capture


class Grounding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.traces = []
        cls.rows = capture("inventory", traces=cls.traces)

    def ask(self, reply, traces=None):
        with patch.dict("os.environ", TRACE_URL="http://localhost/mock"), \
                patch("analyst.complete", return_value=reply) as model:
            report = run("local", "Did cart fail?", lab=self.rows,
                         traces=self.traces if traces is None else traces)
            return report["brief"], model

    def test_fabrication_with_real_citation(self):
        brief, _ = self.ask(dict(answer="Cart failed 60 times.", sources=["inventory"]))
        self.assertNotIn("Cart failed", brief["answer"])

    def test_route_counts_and_privacy(self):
        brief, model = self.ask(dict(facts=["/cart", "/search", "path"]))
        self.assertIn("0 of 60", brief["answer"])
        self.assertIn("5 of 60", brief["answer"])
        self.assertIn("inventory 503", brief["answer"])
        self.assertIn("inventory", brief["sources"])
        payload = json.dumps(model.call_args.args)
        self.assertNotIn(self.traces[0]["id"], payload)
        self.assertNotIn("duration_ms", payload)

    def test_abstain(self):
        for reply in [dict(facts=[]), dict(facts=["/unknown"]),
                      dict(facts=["/cart"], answer="invented"), dict(facts=[{}])]:
            brief, _ = self.ask(reply)
            self.assertIn("cannot verify", brief["answer"])

    def test_incomplete_capture(self):
        brief, model = self.ask(dict(facts=["/cart"]), self.traces[:-1])
        model.assert_not_called()
        self.assertIn("cannot verify", brief["answer"])

    def test_mislabeled_route(self):
        traces = list(self.traces)
        traces[135] = dict(traces[135], route="/cart")
        brief, model = self.ask(dict(facts=["/cart"]), traces)
        model.assert_not_called()
        self.assertIn("cannot verify", brief["answer"])

    @patch.dict("os.environ", TRACE_URL="http://localhost/mock", TRACE_MODEL="test")
    @patch("urllib.request.urlopen")
    def test_adapter_sends_only_derived_facts(self, send):
        import io
        content = json.dumps({"facts": ["/cart"]})
        send.return_value = io.BytesIO(json.dumps({
            "choices": [{"message": {"content": content}}]}).encode())
        result = run("local", "Did cart fail?", lab=self.rows, traces=self.traces)
        self.assertIn("0 of 60", result["brief"]["answer"])
        messages = json.loads(send.call_args.args[0].data)["messages"]
        self.assertIn("facts", messages[0]["content"])
        self.assertIn("/search", messages[1]["content"])
        self.assertNotIn("spans", messages[1]["content"])
