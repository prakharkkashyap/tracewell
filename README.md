# Tracewell

**When three services fail in three minutes, which one should you investigate first?**

Tracewell replays an outage across five services, ranks possible origins using timing and dependency paths, and retrieves a check for each suspect. A chat model can turn the evidence into an incident brief with links back to the measurements.

## Inspect an independent OpenTelemetry export

Run `python3 otlp.py < traces.jsonl` with one OTLP JSON trace request per line (a single compact request also works). This offline command uses only Python’s standard library. Each request needs `resourceSpans`, resource `service.name`, `scopeSpans[].spans`, nonzero hex trace and span IDs, positive nanosecond start/end timestamps and numeric status codes when present. Omit the parent ID for a root. The importer reads the optional `http.route` template. It has no fixed service graph, route list or timing window.

Try a separate Python program that uses the OpenTelemetry SDK and never imports Tracewell. From the repo root:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install opentelemetry-sdk==1.41.1 opentelemetry-exporter-otlp-proto-common==1.41.1
.venv/bin/python examples/document_reader.py > documents.jsonl
python3 otlp.py < documents.jsonl
cat documents.jsonl documents.jsonl | python3 otlp.py
```

The example deliberately reads a missing file, restores it and tries again. Two instrumented components run in one process. The SDK exports children first. Look for `["reader", "archive", 2]` in dependencies. The first trace has two ERROR spans, the next two OK spans. Replaying the file reports four duplicates and the same two calls. Status comes from instrumentation. UNSET is inconclusive. The archive span shows where an error was observed. The export alone cannot establish the file was missing or prove sustained recovery.

Each edge counts direct cross-service parent links. Missing parents are counted and left unlinked. Repeated IDs within a trace must agree on the displayed fields. Conflicts and cycles fail the import. Only use trusted batches that fit in memory. The report contains service names, route templates, IDs, timing and status. Keep raw exports private because they may also contain exception messages or other sensitive data. This path has no live receiver, protobuf input, dashboard integration, persistence or model calls.

### Did an internal error reach the caller?

With the example dependencies above, compare two overlapping requests across separate catalog and renderer processes. The renderer deliberately returns one HTTP 503. The second run retries that call. Both use loopback HTTP and propagate trace context.

```sh
.venv/bin/python examples/concurrent_http.py | python3 otlp.py
.venv/bin/python examples/concurrent_http.py --retry | python3 otlp.py
```

Find the entry in `traces` with a positive `errorCount` (number of ERROR spans, including the root). The first run shows rootStatus ERROR and two error spans. With retry the root reports OK despite one renderer error. The other request stays OK throughout. The importer does not infer retries from timing.

`deepestErrors` lists each ERROR span with no observed ERROR descendant, including parallel branches. Inspect its span ID in `spans` for timing and parent links. Missing parents or multiple roots produce an issue and null outcome and locations. Missing children can go undetected. The root reflects instrumentation, and the deepest reported error cannot establish causation. These examples export files or stdout directly without a collector.

## Run the lab

Use Python 3.9+ with SQLite FTS5. No packages or keys are required for the offline demo.

```sh
git clone https://github.com/prakharkkashyap/tracewell.git
cd tracewell
python3 app.py
```

Open [localhost:8765](http://localhost:8765). Start with **payments**. Watch the error rate rise at minute 45, then checkout at 46 and gateway at 47. Click a service citation to inspect its signal and recommended check. Switch to **inventory** for a branching failure, then **healthy** for a control.

```mermaid
flowchart LR
  A[JSONL or replay] --> B[Transactional ingestion]
  B --> C[(SQLite metrics)]
  B --> D[(Rejected rows)]
  C --> E[Median and MAD detector]
  E --> F[Graph ranking]
  F --> G[FTS5 runbook search]
  G --> H[Chat model or rules]
  H --> I[Citation validation and dashboard]
```

## Trigger a local HTTP incident

Stop the dashboard with Ctrl+C if it is running. From the repository directory run

```sh
python3 app.py --http-lab payments
```

Open [the dashboard](http://127.0.0.1:8765/) and select **Local HTTP**. At startup [http_lab.py](http_lab.py) starts five temporary loopback servers in one Python process. Each of 60 steps sends a search, cart lookup and payment through the gateway. Downstream calls bring the total to 540 HTTP responses. Tracewell counts the actual response codes and passes 300 aggregates through its existing SQLite pipeline. The servers close after capture. Refreshing the page reuses that snapshot.

During steps 45–49 the payments handler deliberately returns 503. Expand **Evidence** and compare the observed failures per step.

| Service | Failed / total | Response on failure |
|---|---:|---|
| Payments | 1 / 1 | 503 |
| Checkout | 1 / 2 | 502 |
| Gateway | 1 / 3 | 502 |
| Search and inventory | 0 / 3 combined | None |

The default five-step outage ends at step 50. Run without flags for the original offline simulator.

### Run a controlled experiment from the dashboard

With **Local HTTP** selected, use **Fault lab** to change the fault without restarting the server. Select **Run experiment** after each change.

| Experiment | Duration | Failed gateway requests | First successful step after failure |
|---|---|---|---|
| Healthy control | Disabled | 0 of 180 | No outage |
| Inventory | 10 steps | 10 of 180 | 55 |
| Inventory | 3 steps | 3 of 180 | 48 |
| Payments | 5 steps | 5 of 180 | 50 |

Each run starts a fresh set of loopback services. Faults start at step 45. The duration counts request rounds, not seconds. Each new run compares gateway failures with the last capture viewed in this tab. Try Inventory for 5 steps, then Payments for 5. Both runs have 5 failures in 180 requests, but the comparison shows `/search 5 → 0` and `/pay 0 → 5`. Only changed routes appear. Counts do not compare latency or individual request IDs. Reloading clears the comparison. Regular investigation requests reuse the latest snapshot. All tabs share the server snapshot, which is replaced only once a capture completes. Before replacing the snapshot, the lab checks all 180 route and step combinations, IDs, parent links, HTTP status chains and finite nonnegative timings against the lab format. It reconciles request and error totals with SQLite. If these checks fail, the experiment returns HTTP 503 and refreshing the page restores the last good capture. This checks internal consistency, not whether the injected fault occurred as intended. Run `python3 -m unittest test_http_lab.LocalTraffic.test_reject_damaged_snapshot_before_publication` to exercise six deliberately damaged captures. Previous successful runs are not archived.

The lab is opt-in via `--http-lab`. A JSON POST to `/api/experiment` accepts `{"scenario":"local","fault":"inventory","duration":10,"question":"What failed?"}`. Faults are restricted to payments, inventory or healthy, and durations to 3, 5 or 10. A concurrent capture returns HTTP 409. Only internal loopback targets are used for fault injection. Configured model requests follow the analyst settings below.

The HTTP traffic is real and the workload is scripted. Steps run back to back, so the API's `minute` field denotes a step for this source. All three alerts begin together. The aggregate ranker uses peak rate to break this tie. Local HTTP captures can also use linked response codes. It cannot establish causation from timing alone. The runbook checks are suggestions, not measurements of an external payment provider.

The service map shows the dependencies and highlights flagged services. Compare their error charts vertically at the same step. In this experiment the three affected services spike together, so use the request details below to see which call returned 503.

Run `python3 -m unittest test_http_lab.LocalTraffic.test_three_gateway_handlers_overlap_without_crossing_traces` to require all three gateway handlers to overlap at every step and check all 300 aggregates against the individual calls.

### When the highest error rate points to the wrong service

Select **Inventory** and **5 steps** in the fault lab and run the experiment. At step 45 compare **/search** and **/cart**. Inventory returns 503 only for search traffic during steps 45–49. Search fails on every call, while inventory fails on one of two. Peak rate alone ranks search first. The five failed chains all show gateway 502 → search 502 → inventory 503, so the trace-aware ranking promotes inventory. Step 50 shows the next successful search.

This rule applies only to the local lab. It checks unique IDs, parent links, dependency edges and per-service counts against the recorded window. All failed gateway paths must agree on one alerted leaf returning 503 behind 502 callers. Missing calls, broken links or disagreement leave the aggregate ranking unchanged. The leading alert's `failed_paths` records the supporting count. This is evidence within the scripted lab, not proof of a production root cause. Run `python3 -m unittest test_http_lab.LocalTraffic.test_partial_inventory_outage` to compare both rankings.

### Compare routes at the same step

To open a request by ID, copy the comparison ID from **Trace details** in the payments lab. Paste just the ID into **Find trace** and press Enter. The dashboard searches the current capture locally, clears filters on a match and aligns the chart to the recovered request at step 50. An unknown ID leaves your selection intact. IDs change on each new run.

In **Request traces**, each route shows failed gateway requests over the entire capture, even when a step filter is active. In the inventory experiment, **/search** has 5 failures in 60 requests and **/cart** has none. Select **/cart** at step 45 to inspect the successful inventory call, then **/search** to see its 503 at that same step. Selecting a route replaces the current filter and lists its 60 requests. Select it again to restore all requests. If the route lacks the selected step, the first failure or first available request is shown. These counts describe the scripted workload only.

### Follow one request through the system

In **Error rates**, select step 45 and use **View 3 requests at step 45**. The list narrows from 180 calls to the three gateway requests at that step, with the failed payment selected. Switch to the cart request to check whether checkout still served other traffic. The comparison still searches the full capture for a later success. While the step filter is active, moving the chart slider updates the list. Choose **All requests** or **Failures only** to release the filter. This shortcut requires a local HTTP capture.

Selecting a request also aligns the error chart to its step. For a failed payment, use the **Step 45** and **Step 50** column links to inspect the failure and subsequent success across all services. Each link focuses the chart slider. Opening a later comparison from a single-step list switches to **Failures only** so the original failed request stays selected. Moving the slider independently outside the step filter leaves the trace selection intact.

In **Local HTTP**, scroll to **Request traces**. The view starts with **Failures only** when errors exist. Each failure shows the first later successful request on the same route with the same ordered services. The two columns compare HTTP status and elapsed time for each service at the selected step and the next successful step. Expand **Trace details** for both IDs. The local rule-based brief summarizes affected routes. Healthy captures omit the empty brief and evidence sections. A single success does not establish sustained recovery. Switch to **All requests** to inspect other routes or the full successful trace. With no failures, all requests appear automatically. Compare these three requests using the dropdown.

| Step | Route | Calls in order |
|---|---|---|
| 45 | /pay | Gateway 502 → checkout 502 → payments 503 |
| 45 | /cart | Gateway 200 → checkout 200 → inventory 200 |
| 50 | /pay | Gateway 200 → checkout 200 → payments 200 |

The cart comparison shows that checkout could still reach inventory during the payment failure. Step 50 shows the same payment path recovering. In the healthy experiment the selector starts on the first successful request.

Each gateway request gets a unique trace ID. The lab passes it and a call ID in HTTP headers. Each downstream call records its parent ID, response code and elapsed client time in milliseconds. Parent times include child calls. The local investigation API returns 180 entries in `traces` with three linked `spans` each. Other sources return an empty list. IDs last for one in-memory capture. Search, cart and payment requests now run concurrently within each step. Each trace owns its call list. The collector waits for all three requests before counting responses and advancing the step. Results stay in route order even if payments finish first. Each route still follows a single chain in one local process. For Local HTTP the model receives only the question and derived facts. Trace IDs, individual timings and raw spans stay local.

## Where do the numbers come from?

Under **Error rates**, click any chart or move the slider with the arrow keys to compare the same interval across all services. The right column shows the selected error rate and failed requests divided by total requests. The cursor starts at the leading alert’s onset or the final interval when healthy. Telemetry means measurements of running software. Tracewell simulates those measurements in Python for the built-in scenarios. In the payments example, 157 of 845 requests fail at minute 45, giving an error rate of 18.58%. The peak in the headline can occur later.

The API returns a `source` of `simulation`, `http` or `warehouse`. Imported records can themselves be synthetic. The `sample` shows the leading suspect at alert onset, or the latest minute of the first complete service when no alert fires. It is null when every service has missing data.

## Verified answers for Local HTTP

With a model configured, ask “Did cart fail?” during the inventory experiment. The recorded answer is 0 failures in 60 cart requests, despite 5 failures in 60 search requests. Tracewell reconciles the capture and constructs a small set of facts covering route counts, failure steps, an example path and the leading suspect. The model selects fact keys. Tracewell renders the selected observations itself. Unknown keys, extra prose, empty selections or incomplete trace evidence produce an explicit abstention. A connection error falls back to the rule-based summary.

The model can still select an irrelevant fact. This constraint only covers the local HTTP lab. Simulated and warehouse questions retain the free-text adapter. Run `python3 -m unittest test_grounding` for real loopback traffic and scripted model responses, including a fabricated cart outage with a valid service citation.

## Enable model questions

Point the server at a trusted chat-completions endpoint with JSON response support. For example, with a compatible local server and model already running:

```sh
TRACE_URL=http://127.0.0.1:11434/v1/chat/completions TRACE_MODEL=qwen2.5:7b python3 app.py
```

For authenticated endpoints, supply TRACE_KEY through the environment. The server sends the question, alert summaries, signal text and retrieved checks on each investigation with alerts. Redact sensitive signals before loading data. The model cannot run SQL or take remediation actions.

Try asking “Which observations would contradict the payments hypothesis?” The UI labels the response mode. Missing configuration, timeouts, malformed JSON or unknown service references fall back to a fixed summary. Citation validation checks membership only. Review generated claims against the measurements.

## Bring your own minute buckets

```sh
python3 app.py --generate inventory > incident.jsonl
python3 app.py --db lab.db --load < incident.jsonl
python3 app.py --db lab.db --load < incident.jsonl
python3 app.py --db lab.db
```

Choose **warehouse**. The second load reports 300 duplicates. Each line is one aggregate:

```json
{"service":"payments","minute":45,"requests":1000,"errors":180,"signal":"issuer timeout"}
```

Use consecutive integer minutes, positive request counts and errors between zero and requests. The first valid row per service and minute wins. Conflicts and malformed rows go to the rejects table. Use separate databases for different incidents. Tracewell analyzes the newest 60-minute window with consecutive readings for at least one service. All charts share that window. Services with gaps are excluded and listed. If no service covers the newest minute and its 59 predecessors, a banner identifies the historical window and the newest recorded minute. This fallback can be arbitrarily old. It says nothing about current health. If no complete window exists, the dashboard shows limited data.

To reproduce, load the payments replay into a fresh database and append one search record at minute 200. The dashboard keeps the incident at minutes 0–59 visible. After importing search minutes 141–199, select the warehouse again to see the newer window, with only search eligible. Run `python3 -m unittest test_system.System.test_isolated_late_bucket_and_backfill` for this sequence. The API exposes `latest` (newest recorded minute or null) and `end` (displayed endpoint). The fallback uses SQLite window functions and scans historical readings only when all latest windows are incomplete.

```sh
curl http://127.0.0.1:8765/api/investigate -H 'Content-Type: application/json' -d '{"scenario":"inventory","question":"What should I check first?"}'
```

## How the ranking works

For each possible onset, Tracewell uses the preceding 10–40 consecutive readings, including available history before the 60-reading chart. It holds the threshold fixed while checking three readings. Each must exceed the reference median by more than six scaled median absolute deviations or two percentage points, whichever is larger. The first crossing marks onset. One or two elevated readings at the end appear as **Elevated errors** in the dashboard and in the API’s `pending` list. Reinvestigate after importing fresh readings to confirm or clear the warning.

Run `python3 -m unittest test_system.DetectionWindow` to check onsets from minute 10 through 57, late warnings at 58 and 59, recovery, and prior history. These are controlled rate changes. A complete 60-reading chart is still required per service. Without 10 preceding readings the detector cannot reliably identify an onset, and a long-running outage can become part of the baseline. Only the first sustained spike per service is ranked.

For each suspect, breadth-first search counts affected callers whose onset delay equals their shortest dependency distance in minutes. More matches win, followed by earlier onset and higher post-onset peak. FTS5 ranks runbooks by service and signal terms using weighted BM25.

## Reproduce the evaluation

```sh
python3 -m unittest discover -v
python3 benchmark.py
```

Twenty seeds × five injected faults, plus 20 controls. The harness shuffles input, adds isolated spikes, amplifies caller errors and sometimes injects an unrelated earlier alert.

| Ranking method | Correct first suspect / 100 |
|---|---:|
| Highest post-onset peak | 10 |
| Earliest onset | 50 |
| Dependency distance and timing | 90 |

No sustained alerts fired on the 20 controls. These are synthetic ranking results. The generator shares the ranker's one-minute-per-hop assumption. A leaf with no affected callers can lose to an earlier unrelated alert. Variable delays, missing edges and real telemetry need separate evaluation. The tests mock the model endpoint and do not measure language quality.

## Code guide

- [pipeline.py](pipeline.py) contains the topology, simulator, storage, detector and retrieval.
- [analyst.py](analyst.py) handles prompts, structured responses and fallback.
- [app.py](app.py) serves the local API and provides the ingestion CLI.
- [index.html](index.html) renders synchronized SVG traces and expandable evidence.
- [benchmark.py](benchmark.py) and [test_system.py](test_system.py) exercise the ranking and data contracts.

Designed for a single local operator. Keep the development server on loopback. The service graph and five seed runbooks are intentionally small and fixed.

### Browser regression check

Run `node test_experiments.cjs` to exercise all three experiments on a disposable payments lab. This replaces the snapshot and ends on a five-step payments run. With Chrome and Playwright available, start the payments HTTP lab on port 8765. Run `node test_traces.cjs` in a second terminal to verify keyboard filtering, comparison and scenario switching at desktop and phone widths.
