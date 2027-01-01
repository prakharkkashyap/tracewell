"""Independent SDK example. Emit OTLP JSON batches on stdout."""
from pathlib import Path
from tempfile import TemporaryDirectory

from opentelemetry.trace import StatusCode
from sdk_export import emit, tracer

reader = tracer("reader")
archive = tracer("archive")
with TemporaryDirectory() as folder:
    document = Path(folder) / "document"
    for attempt in range(2):
        try:
            with reader.start_as_current_span("preview", attributes={"http.route": "/docs/{id}"}) as root:
                with archive.start_as_current_span("read") as child:
                    document.read_text()
                    child.set_status(StatusCode.OK)
                root.set_status(StatusCode.OK)
        except FileNotFoundError:
            document.write_text("restored")

emit()
