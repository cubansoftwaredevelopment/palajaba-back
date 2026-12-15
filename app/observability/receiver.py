"""Receptor OTLP local, sin Docker.

gRPC en 127.0.0.1:4317. La vista para el navegador está en http://127.0.0.1:4318.
"""

from __future__ import annotations

import sys
import threading
from collections import deque
from concurrent import futures
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html import escape

import grpc
from opentelemetry.proto.collector.logs.v1 import logs_service_pb2, logs_service_pb2_grpc
from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2, metrics_service_pb2_grpc
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2, trace_service_pb2_grpc

ADDRESS = "127.0.0.1:4317"
VIEW_ADDRESS = ("127.0.0.1", 4318)
_events: deque[str] = deque(maxlen=200)
_events_lock = threading.Lock()


def _text(attributes, key: str) -> str:
    for item in attributes:
        if item.key != key:
            continue
        value = item.value
        if value.HasField("string_value"):
            return value.string_value
    return ""


def _service_name(resource) -> str:
    return _text(resource.attributes, "service.name") or "unknown"


def _remember(line: str) -> None:
    stamped = f"{datetime.now(UTC).strftime('%H:%M:%S')} {line}"
    with _events_lock:
        _events.appendleft(stamped)
    print(stamped, flush=True)


class _Traces(trace_service_pb2_grpc.TraceServiceServicer):
    def Export(self, request, context):
        for resource_spans in request.resource_spans:
            service = _service_name(resource_spans.resource)
            for scope_spans in resource_spans.scope_spans:
                for span in scope_spans.spans:
                    duration_ms = max(span.end_time_unix_nano - span.start_time_unix_nano, 0) / 1_000_000
                    account = _text(span.attributes, "account.type")
                    account_label = f" account={account}" if account else ""
                    _remember(
                        f"trace {service} {span.trace_id.hex()} {span.name} {duration_ms:.1f}ms{account_label}"
                    )
        return trace_service_pb2.ExportTraceServiceResponse()


class _Metrics(metrics_service_pb2_grpc.MetricsServiceServicer):
    def Export(self, request, context):
        for resource_metrics in request.resource_metrics:
            service = _service_name(resource_metrics.resource)
            names: list[str] = []
            for scope_metrics in resource_metrics.scope_metrics:
                names.extend(metric.name for metric in scope_metrics.metrics)
            if names:
                _remember(f"metrics {service} {', '.join(names[:8])}")
        return metrics_service_pb2.ExportMetricsServiceResponse()


class _Logs(logs_service_pb2_grpc.LogsServiceServicer):
    def Export(self, request, context):
        for resource_logs in request.resource_logs:
            service = _service_name(resource_logs.resource)
            for scope_logs in resource_logs.scope_logs:
                for record in scope_logs.log_records:
                    body = record.body.string_value if record.body.HasField("string_value") else ""
                    account = _text(record.attributes, "account.type")
                    account_label = f" account={account}" if account else ""
                    _remember(f"log {service}{account_label} {body}")
        return logs_service_pb2.ExportLogsServiceResponse()


class _View(BaseHTTPRequestHandler):
    def do_GET(self):
        with _events_lock:
            lines = list(_events)
        body = "\n".join(escape(line) for line in lines) or "Todavía no llegó telemetría."
        page = f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8"><title>Pa' La Jaba OTLP</title>
<meta http-equiv="refresh" content="2">
<style>body{{font:14px/1.45 ui-monospace,monospace;margin:24px;background:#111;color:#eee}}
h1{{font:16px sans-serif}} a{{color:#9cf}}</style></head>
<body><h1>OTLP en {ADDRESS}</h1><pre>{body}</pre></body></html>"""
        payload = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        return


def _start_view() -> None:
    httpd = ThreadingHTTPServer(VIEW_ADDRESS, _View)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()


def serve() -> None:
    _start_view()
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    trace_service_pb2_grpc.add_TraceServiceServicer_to_server(_Traces(), server)
    metrics_service_pb2_grpc.add_MetricsServiceServicer_to_server(_Metrics(), server)
    logs_service_pb2_grpc.add_LogsServiceServicer_to_server(_Logs(), server)
    bound = server.add_insecure_port(ADDRESS)
    if bound == 0:
        print(f"No se pudo escuchar en {ADDRESS}", file=sys.stderr, flush=True)
        sys.exit(1)
    server.start()
    print(f"OTLP escuchando en {ADDRESS}", flush=True)
    print(f"Vista en http://{VIEW_ADDRESS[0]}:{VIEW_ADDRESS[1]}", flush=True)
    server.wait_for_termination()


if __name__ == "__main__":
    serve()
