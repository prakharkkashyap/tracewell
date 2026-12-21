"""Compare propagation ranking with peak-only attribution under noisy callers."""
import json
import random

from pipeline import GRAPH, connect, distance, ingest, investigate, replay


def trial(fault, seed):
    rng = random.Random(seed)
    data = []
    others = [s for s in GRAPH if distance(s, fault) is None]
    distractor = rng.choice(others) if others and fault in GRAPH and seed % 2 else None
    for raw in replay(fault, seed):
        row = json.loads(raw)
        hops = distance(row["service"], fault)
        # Amplify failures observed by callers, independently of the root.
        if hops and row["minute"] >= 45 + hops:
            row["errors"] = int(row["requests"] * rng.uniform(.12, .35))
        if row["service"] == distractor and 42 <= row["minute"] <= 47:
            row["errors"] = row["requests"] // 10
        if row["minute"] == 41:
            row["errors"] = row["requests"] // 2  # transient burst
        data.append(json.dumps(row))
    rng.shuffle(data)
    db = connect()
    try:
        ingest(db, data)
        return investigate(db)["alerts"]
    finally:
        db.close()


def benchmark(n=20):
    scores = dict(incidents=0, graph_hits=0, peak_hits=0, earliest_hits=0, controls=n, false_alarms=0)
    for seed in range(n):
        for fault in GRAPH:
            alerts = trial(fault, seed)
            scores["incidents"] += 1
            if alerts:
                scores["graph_hits"] += alerts[0]["service"] == fault
                scores["earliest_hits"] += min(alerts,key=lambda a:a["onset"])["service"] == fault
                scores["peak_hits"] += max(alerts,key=lambda a:a["peak"])["service"] == fault
        scores["false_alarms"] += bool(trial("healthy", seed))
    return scores


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))
