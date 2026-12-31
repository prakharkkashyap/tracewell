"""Minute buckets, idempotent ingestion and causal candidate ranking."""
from collections import Counter
import json
import math
import random
import re
import sqlite3
from statistics import median

# A caller inherits failures from these downstream services.
GRAPH = {"gateway": ["checkout", "search"], "checkout": ["payments", "inventory"],
         "search": ["inventory"], "inventory": [], "payments": []}
BOOKS = {
    "payments": ("issuer timeout", "Compare issuer latency by route before retrying any charge."),
    "inventory": ("pool exhausted", "Check pool wait time and active connections by database shard."),
    "search": ("index stale", "Compare index checkpoints against the ingestion watermark."),
    "checkout": ("cart conflict", "Inspect cart revision conflicts by application version."),
    "gateway": ("route rejected", "Compare rejected routes against the last configuration diff."),
}


def connect(path=":memory:"):
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS metrics(
        service TEXT, minute INTEGER, requests INTEGER, errors INTEGER, signal TEXT,
        PRIMARY KEY(service,minute));
    CREATE TABLE IF NOT EXISTS rejects(raw TEXT, reason TEXT, UNIQUE(raw,reason));
    CREATE VIRTUAL TABLE IF NOT EXISTS books USING fts5(service, signal, instruction);
    """)
    with db:
        if not db.execute("SELECT count(*) FROM books").fetchone()[0]:
            db.executemany("INSERT INTO books VALUES(?,?,?)",
                           [(s, *book) for s, book in BOOKS.items()])
    return db


def distance(start, target):
    queue = [(start, 0)]
    seen = set()
    for node, depth in queue:
        if node == target:
            return depth
        if node not in seen:
            seen.add(node)
            queue.extend((child, depth + 1) for child in GRAPH[node])
    return None


def replay(fault="payments", seed=7):
    rng = random.Random(seed)
    for t in range(60):
        for service in GRAPH:
            hops = distance(service, fault)
            active = hops is not None and t >= 45 + hops
            n = rng.randint(800, 1300)
            rate = rng.uniform(.003, .011) + (.18 * .65 ** hops if active else 0)
            signal = (BOOKS[service][0] if hops == 0 else "dependency failure") if active else ""
            yield json.dumps(dict(service=service, minute=t, requests=n,
                                  errors=round(rate*n), signal=signal))


def ingest(db, lines):
    counts = dict(inserted=0, duplicates=0, rejected=0)
    with db:
        for raw in lines:
            try:
                row = json.loads(raw)
                if not isinstance(row, dict) or set(row) != set("service minute requests errors signal".split()):
                    raise ValueError("schema")
                s, t, n, e, msg = (row[k] for k in "service minute requests errors signal".split())
                if not isinstance(s, str) or s not in GRAPH or not isinstance(msg, str) or len(msg)>120:
                    raise ValueError("service or signal")
                if not all(type(x) is int for x in (t,n,e)) or not (0<=t<10**9 and 0<=e<=n<=10**9 and n):
                    raise ValueError("invalid counters")
                prior = db.execute("SELECT requests,errors,signal FROM metrics WHERE service=? AND minute=?",
                                   (s,t)).fetchone()
                if prior and prior != (n,e,msg):
                    raise ValueError("conflicting replay")
                if not prior:
                    db.execute("INSERT INTO metrics VALUES(?,?,?,?,?)", (s,t,n,e,msg))
                counts["duplicates" if prior else "inserted"] += 1
            except ValueError as exc:
                db.execute("INSERT OR IGNORE INTO rejects VALUES(?,?)", (raw,str(exc)))
                counts["rejected"] += 1
    return counts


def latest_report(db):
    """Read one consistent snapshot, falling back only if every window has gaps."""
    with db:
        db.execute("BEGIN")
        latest = db.execute("SELECT max(minute) FROM metrics").fetchone()[0]
        report = investigate(db, latest if latest is not None else 59)
        if latest is not None and not report["series"]:
            # The primary key guarantees distinct minutes per service. Sixty
            # readings spanning exactly 59 minutes therefore have no gaps.
            end = db.execute("""
                SELECT max(minute) FROM (
                    SELECT minute, lag(minute, 59) OVER
                        (PARTITION BY service ORDER BY minute) AS oldest
                    FROM metrics
                ) WHERE minute - oldest = 59
            """).fetchone()[0]
            if end is not None:
                report = investigate(db, end)
        report["latest"] = latest
        return report


def detect_spike(history, rates):
    """Find the first sustained rise or a still-open rise at the right edge."""
    prior = history + rates
    for onset in range(max(0, 10 - len(history)), len(rates)):
        pos = len(history) + onset
        reference = prior[max(0, pos - 40):pos]
        base = median(reference)
        mad = median(abs(x - base) for x in reference)
        threshold = base + max(2, 6 * 1.4826 * mad)
        if min(rates[onset:onset + 3]) > threshold:
            return onset, base
    return None


def investigate(db, end=59):
    alerts, series, missing, pending = [], {}, [], []
    windows = {}
    for service in GRAPH:
        rows = db.execute("""SELECT minute,100.0*errors/requests,signal,requests,errors FROM metrics
            WHERE service=? AND minute BETWEEN ? AND ? ORDER BY minute""",
                          (service,end-59,end)).fetchall()
        if len(rows) != 60:
            missing.append(service)
            continue
        windows[service] = rows
        rates = series[service] = [round(row[1], 2) for row in rows]
        # Use only contiguous evidence preceding each candidate, including
        # history just outside the chart. Freeze its threshold for confirmation.
        history = []
        for minute, rate in db.execute(
                "SELECT minute,100.0*errors/requests FROM metrics WHERE service=? "
                "AND minute BETWEEN ? AND ? ORDER BY minute DESC", (service,end-99,end-60)):
            if minute != end-60-len(history):
                break
            history.append(round(rate, 2))
        change = detect_spike(history[::-1], rates)
        if change is None:
            continue
        onset, base = change
        if len(rates) - onset < 3:
            pending.append(dict(service=service, onset=rows[onset][0], readings=len(rates) - onset))
            continue
        terms = re.findall(r"[a-z]+", rows[onset][2].lower())[:8]
        query = " OR ".join(f'"{word}"' for word in [service, *terms])
        book = db.execute("""SELECT instruction FROM books WHERE books MATCH ?
                            ORDER BY bm25(books,4,2,1) LIMIT 1""", (query,)).fetchone()
        alerts.append(dict(service=service, onset=rows[onset][0], baseline=round(base,2),
                           peak=max(rates[onset:]), signal=rows[onset][2], check=book[0]))
    for a in alerts:
        a["explains"] = [b["service"] for b in alerts if b["onset"] > a["onset"]
                         and distance(b["service"], a["service"]) == b["onset"] - a["onset"]]
    alerts.sort(key=lambda a: (-len(a["explains"]), a["onset"], -a["peak"]))
    # Use the same rows as the chart, even if more data arrives during analysis.
    sample = None
    if windows:
        focus = (alerts or pending or [None])[0]
        service = focus["service"] if focus else next(iter(windows))
        minute = focus["onset"] if focus else end
        index = minute - (end - 59)
        _, _, _, requests, errors = windows[service][index]
        sample = dict(service=service, minute=minute, requests=requests,
                      errors=errors, rate=series[service][index])
    counts = {name: [dict(requests=r[3], errors=r[4]) for r in rows]
              for name, rows in windows.items()}
    return dict(alerts=alerts, pending=pending, series=series, missing=missing, end=end,
                sample=sample, counts=counts)

def reconcile_lab(report, traces):
    """Return failing leaf counts (empty for healthy), or None for invalid evidence."""
    expected = {(name, report["end"] - 59 + i): (row["requests"], row["errors"])
                for name, rows in report["counts"].items() for i, row in enumerate(rows)}
    calls, errors, leaves = Counter(), Counter(), Counter()
    ids = set()
    routes = {"/pay": ["gateway", "checkout", "payments"],
              "/cart": ["gateway", "checkout", "inventory"],
              "/search": ["gateway", "search", "inventory"]}
    seen = set()
    try:
        for trace in traces:
            spans = trace["spans"]
            if (type(trace["step"]) is not int or not 0 <= trace["step"] < 60 or
                    not re.fullmatch(r"[0-9a-f]{32}", trace["id"])):
                return
            slot = (trace["step"], trace["route"])
            if slot in seen or routes[trace["route"]] != [s["service"] for s in spans]:
                return
            seen.add(slot)
            if trace["id"] in ids or not spans or spans[0]["service"] != "gateway":
                return
            ids.add(trace["id"])
            parent = previous = None
            for span in spans:
                name = span["service"]
                elapsed = span["duration_ms"]
                if (type(elapsed) not in (float, int) or not math.isfinite(elapsed)
                        or elapsed < 0 or type(span["status"]) is not int
                        or not re.fullmatch(r"[0-9a-f]{16}", span["id"])):
                    return
                if (span["parent"] != parent or span["id"] in ids or
                        (previous and name not in GRAPH[previous])):
                    return
                parent, previous = span["id"], name
                ids.add(parent)
                key = (name, trace["step"])
                calls[key] += 1
                errors[key] += span["status"] >= 500
            if GRAPH[previous]:
                return
            if spans[0]["status"] < 500 and any(s["status"] != 200 for s in spans):
                return
            if spans[0]["status"] >= 500:
                # The lab translates a downstream 503 into a 502 at each caller.
                if spans[-1]["status"] != 503 or any(s["status"] != 502 for s in spans[:-1]):
                    return
                leaves[previous] += 1
    except (KeyError, TypeError, IndexError):
        return
    if len(seen) == 60 * len(routes) and expected == {k: (n, errors[k]) for k, n in calls.items()}:
        return leaves


def correlate_lab(report, traces):
    """Promote a unanimous failing leaf only after reconciling the whole capture."""
    leaves = reconcile_lab(report, traces)
    if not leaves or len(leaves) != 1:
        return
    service, support = next(iter(leaves.items()))
    alerts = report["alerts"]
    lead = next((a for a in alerts if a["service"] == service), None)
    if lead is None:
        return
    lead["failed_paths"] = support
    alerts.remove(lead)
    alerts.insert(0, lead)
    index = lead["onset"] - report["end"] + 59
    report["sample"] = dict(service=service, minute=lead["onset"],
                            rate=report["series"][service][index],
                            **report["counts"][service][index])
