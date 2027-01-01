"""Inspect newline-delimited OTLP JSON trace exports locally."""
from collections import Counter, defaultdict
import json
import re
import sys


def identifier(value, size):
    if not re.fullmatch(r"[0-9a-fA-F]{%d}" % size, value) or not int(value, 16):
        raise ValueError("invalid trace or span ID")
    return value.lower()


def attribute(obj, key):
    for item in obj.get("attributes", []):
        if item["key"] == key:
            value = item["value"]["stringValue"]
            if not isinstance(value, str) or not value.strip():
                raise ValueError("invalid attribute")
            return value


def timestamp(value):
    if not re.fullmatch("[0-9]{1,20}", str(value)) or not 0 < int(value) < 2**64:
        raise ValueError("invalid timestamp")
    return int(value)


def project(service, span):
    start = timestamp(span["startTimeUnixNano"])
    end = timestamp(span["endTimeUnixNano"])
    code = span.get("status", {}).get("code", 0)
    if end < start or type(code) is not int or code not in (0, 1, 2):
        raise ValueError("invalid span")
    parent = span.get("parentSpanId", "")
    return dict(traceId=identifier(span["traceId"], 32), spanId=identifier(span["spanId"], 16),
                parentSpanId=identifier(parent, 16) if parent != "" else None,
                service=service, route=attribute(span, "http.route"),
                startNs=str(start), durationNs=str(end-start),
                status=("UNSET", "OK", "ERROR")[code])


def summarize(trace_id, nodes):
    """Keep root outcome independent from errors observed lower in the tree."""
    roots = [s for s in nodes.values() if not s["parentSpanId"]]
    errors = [s for s in nodes.values() if s["status"] == "ERROR"]
    summary = dict(traceId=trace_id, rootStatus=None, errorCount=len(errors),
                   deepestErrors=None)
    if any(s["parentSpanId"] and s["parentSpanId"] not in nodes for s in nodes.values()):
        return dict(summary, issue="missing parent")
    if len(roots) != 1:
        return dict(summary, issue="ambiguous root")

    # Cycles were rejected during resolution. Mark each ancestor at most once,
    # including intermediate spans with no explicit status.
    ancestors = set()
    for error in errors:
        parent = error["parentSpanId"]
        while parent and parent not in ancestors:
            ancestors.add(parent)
            parent = nodes[parent]["parentSpanId"]
    summary["deepestErrors"] = [
        dict(service=s["service"], spanId=s["spanId"])
        for s in errors if s["spanId"] not in ancestors]
    root = roots[0]
    return dict(summary, rootStatus=root["status"], rootService=root["service"],
                rootSpanId=root["spanId"], route=root["route"])


def investigate_exports(batches):
    spans = {}
    duplicates = 0
    for batch in batches:
        if not isinstance(batch.get("resourceSpans"), list):
            raise ValueError("expected resourceSpans")
        for group in batch["resourceSpans"]:
            service = attribute(group["resource"], "service.name")
            if not service:
                raise ValueError("missing service.name")
            for scope in group["scopeSpans"]:
                for raw in scope["spans"]:
                    row = project(service, raw)
                    key = row["traceId"], row["spanId"]
                    if key in spans:
                        if spans[key] != row:
                            raise ValueError("conflicting spans")
                        duplicates += 1
                    spans[key] = row
    if not spans:
        raise ValueError("no spans")

    # Resolve after all batches arrive. Never match by span ID alone.
    edges = Counter()
    missing = 0
    visited = set()
    for key in spans:
        path = set()
        while key in spans and key not in visited:
            if key in path:
                raise ValueError("parent cycle")
            path.add(key)
            child = spans[key]
            if not child["parentSpanId"]:
                break
            key = child["traceId"], child["parentSpanId"]
            parent = spans.get(key)
            if not parent:
                missing += 1
            elif parent["service"] != child["service"]:
                edges[parent["service"], child["service"]] += 1
        visited.update(path)
    ordered = sorted(spans.values(), key=lambda s: (int(s["startNs"]), s["traceId"], s["spanId"]))
    grouped = defaultdict(dict)
    for span in ordered:
        grouped[span["traceId"]][span["spanId"]] = span
    return dict(duplicates=duplicates, missingParents=missing,
                traces=[summarize(key, nodes) for key, nodes in grouped.items()],
                dependencies=[[a, b, count] for (a, b), count in sorted(edges.items())],
                spans=ordered)


if __name__ == "__main__":
    try:
        report = investigate_exports(json.loads(line) for line in sys.stdin if line.strip())
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        sys.exit("Invalid, empty or conflicting OTLP JSON export. Check IDs, parents and timestamps.")
    print(json.dumps(report, indent=2))
