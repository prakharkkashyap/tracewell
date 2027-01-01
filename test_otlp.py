import unittest

from otlp import investigate_exports


def batch(service, trace, span, parent="", code=2):
    item = dict(traceId=trace*32, spanId=span*16, parentSpanId=parent*16,
                startTimeUnixNano="1", endTimeUnixNano="10", status=dict(code=code),
                attributes=[dict(key="http.route", value=dict(stringValue="/v2/{key}")),
                            dict(key="url.full", value=dict(stringValue="sensitive"))])
    resource = dict(attributes=[dict(key="service.name", value=dict(stringValue=service))])
    return dict(resourceSpans=[dict(resource=resource, scopeSpans=[dict(spans=[item])])])


class Imports(unittest.TestCase):
    def test_interleaved_traces_retries_and_replay(self):
        child = batch("shard", "a", "2", "1")
        retry = batch("shard", "a", "3", "1", 1)
        other = batch("unrelated", "b", "1", code=0)
        root = batch("query", "a", "1", code=1)
        data = [child, other, retry, child, root]
        result = investigate_exports(data)
        self.assertEqual(result, investigate_exports(reversed(data)))
        self.assertEqual(result["duplicates"], 1)
        self.assertEqual(result["dependencies"], [["query", "shard", 2]])
        self.assertEqual(len(result["spans"]), 4)
        self.assertEqual(result["spans"][0]["route"], "/v2/{key}")
        self.assertEqual(result["spans"][-1]["status"], "UNSET")
        self.assertNotIn("sensitive", str(result))

    def test_orphan_never_joins_another_trace(self):
        result = investigate_exports([batch("a", "a", "1"), batch("b", "b", "2", "1")])
        self.assertEqual(result["missingParents"], 1)
        self.assertFalse(result["dependencies"])

    def test_reject_invalid_graphs_and_conflicting_replays(self):
        first = batch("a", "a", "1", "2")
        for second in (batch("b", "a", "2", "1"), batch("a", "a", "1"),
                       batch("a", "0", "1"), batch("a", "a", "0"), {}):
            with self.assertRaises(ValueError):
                investigate_exports([first, second])
