"""Shared OTLP JSON output for independent SDK examples."""
import base64
import json

from google.protobuf.json_format import MessageToDict
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans


def tracer(name):
    provider = TracerProvider(resource=Resource.create({"service.name": name}))
    provider.add_span_processor(SimpleSpanProcessor(sink))
    return provider.get_tracer(name)


sink = InMemorySpanExporter()


def emit():
    # Child spans finish first. Convert protobuf JSON bytes to OTLP hex IDs.
    for finished in sink.get_finished_spans():
        request = MessageToDict(encode_spans([finished]), use_integers_for_enums=True)
        span = request["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
        for key in ("traceId", "spanId", "parentSpanId"):
            if key in span:
                span[key] = base64.b64decode(span[key]).hex()
        print(json.dumps(request))
