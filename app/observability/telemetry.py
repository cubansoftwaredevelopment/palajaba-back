import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from fastapi import Request, Response
from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter as OTLPHttpLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter as OTLPHttpMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter as OTLPHttpSpanExporter
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.logging import LoggingInstrumentor
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.instrumentation.pymongo import PymongoInstrumentor
from opentelemetry.instrumentation.system_metrics import SystemMetricsInstrumentor
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from app.observability.utils import (
    CompactJsonFormatter,
    account_type_from_header,
    account_type_var,
    body_from_stream,
    bounded,
    collapse_pairs,
    exclude_health_request,
    incoming_parameters,
    otel_resource,
    otlp_protocol_is_http,
    reachable_export_endpoint,
    redact,
    rss_bytes,
)

_PROCESS_METRICS: dict[str, list[str] | None] = {
    "process.cpu.time": ["user", "system"],
    "process.cpu.utilization": ["user", "system"],
    "process.memory.usage": None,
    "process.memory.virtual": None,
    "process.runtime.memory": ["rss", "vms"],
    "process.runtime.cpu.time": ["user", "system"],
    "process.runtime.cpu.utilization": None,
}
_request_logger = logging.getLogger("app.observability")


@dataclass
class TelemetryState:
    tracer_provider: TracerProvider
    meter_provider: MeterProvider
    logger_provider: LoggerProvider | None = None
    closed: bool = False


telemetry_state: TelemetryState | None = None
_configured = False


def _http_signal_endpoint(base: str, signal: str) -> str:
    trimmed = base.rstrip("/")
    suffix = f"/v1/{signal}"
    if trimmed.endswith(suffix):
        return trimmed
    return f"{trimmed}{suffix}"


def setup_telemetry(
    endpoint: str,
    headers: dict[str, str] | None = None,
    *,
    service_name: str = "",
    resource_attributes: str = "",
    protocol: str = "",
) -> TelemetryState:
    global telemetry_state, _configured
    if _configured and telemetry_state is not None:
        return telemetry_state

    resource = Resource.create(otel_resource(service_name, resource_attributes))
    configured_endpoint = endpoint.strip()
    otlp_endpoint = reachable_export_endpoint(endpoint)
    use_http = otlp_protocol_is_http(protocol)
    tracer_provider = TracerProvider(resource=resource)
    metric_readers = []
    logger_provider = None
    export_headers = headers or None
    if otlp_endpoint is not None:
        if use_http:
            span_exporter = OTLPHttpSpanExporter(
                endpoint=_http_signal_endpoint(otlp_endpoint, "traces"),
                headers=export_headers,
            )
            metric_exporter = OTLPHttpMetricExporter(
                endpoint=_http_signal_endpoint(otlp_endpoint, "metrics"),
                headers=export_headers,
            )
            log_exporter = OTLPHttpLogExporter(
                endpoint=_http_signal_endpoint(otlp_endpoint, "logs"),
                headers=export_headers,
            )
        else:
            span_exporter = OTLPSpanExporter(endpoint=otlp_endpoint, headers=export_headers)
            metric_exporter = OTLPMetricExporter(endpoint=otlp_endpoint, headers=export_headers)
            log_exporter = OTLPLogExporter(endpoint=otlp_endpoint, headers=export_headers)
        tracer_provider.add_span_processor(BatchSpanProcessor(span_exporter))
        metric_readers.append(PeriodicExportingMetricReader(metric_exporter))
        logger_provider = LoggerProvider(resource=resource)
        logger_provider.add_log_record_processor(BatchLogRecordProcessor(log_exporter))

    meter_provider = MeterProvider(resource=resource, metric_readers=metric_readers)
    trace.set_tracer_provider(tracer_provider)
    metrics.set_meter_provider(meter_provider)

    _configure_json_logging(logger_provider)
    if otlp_endpoint is not None:
        transport = "HTTP" if use_http else "gRPC"
        if export_headers and "authorization" in export_headers:
            _request_logger.info(
                "OpenTelemetry exporta a %s por %s con autenticación de Grafana Cloud",
                otlp_endpoint,
                transport,
            )
        elif use_http:
            _request_logger.info("OpenTelemetry exporta a %s por HTTP", otlp_endpoint)
        else:
            _request_logger.info(
                "OpenTelemetry exporta a %s. Panel en http://127.0.0.1:18888",
                otlp_endpoint,
            )
    elif configured_endpoint:
        _request_logger.warning(
            "OpenTelemetry no exporta a %s porque no hay un collector escuchando",
            configured_endpoint,
        )
    LoggingInstrumentor().instrument(
        tracer_provider=tracer_provider,
        set_logging_format=False,
        inject_trace_context=True,
        enable_log_auto_instrumentation=False,
    )
    HTTPXClientInstrumentor().instrument(
        tracer_provider=tracer_provider,
        request_hook=_record_outbound_request,
        async_request_hook=_record_outbound_request_async,
    )
    PymongoInstrumentor().instrument(
        tracer_provider=tracer_provider,
        capture_statement=False,
    )
    SystemMetricsInstrumentor(config=_PROCESS_METRICS).instrument(
        meter_provider=meter_provider
    )

    telemetry_state = TelemetryState(
        tracer_provider=tracer_provider,
        meter_provider=meter_provider,
        logger_provider=logger_provider,
    )
    _configured = True
    return telemetry_state


def shutdown_telemetry() -> None:
    state = telemetry_state
    if state is None or state.closed:
        return
    state.closed = True
    if state.logger_provider is not None:
        state.logger_provider.force_flush()
        state.logger_provider.shutdown()
    state.meter_provider.force_flush()
    state.meter_provider.shutdown()
    state.tracer_provider.force_flush()
    state.tracer_provider.shutdown()


async def request_telemetry_middleware(request: Request, call_next):
    if exclude_health_request(request.scope):
        return await call_next(request)

    account_type = account_type_from_header(request.headers.get("authorization"))
    token = account_type_var.set(account_type)
    started = time.perf_counter()
    cpu_started = time.process_time()
    incoming: dict[str, Any] = {"query": None, "body": None}
    status_code = 500
    try:
        try:
            incoming = await incoming_parameters(request)
        except Exception:
            _request_logger.exception("No se pudieron leer los parámetros de la solicitud")
        response = await call_next(request)
        status_code = response.status_code
        _stamp_response(response)
        return response
    finally:
        try:
            duration_ms = (time.perf_counter() - started) * 1000
            cpu_ms = (time.process_time() - cpu_started) * 1000
            memory_bytes = rss_bytes()
            path_params = redact(dict(request.path_params))
            _record_server_span(
                account_type=account_type,
                query=incoming["query"],
                path_params=path_params,
                body=incoming["body"],
                duration_ms=duration_ms,
                cpu_ms=cpu_ms,
                rss_bytes=memory_bytes,
            )
            _log_request(
                request,
                status_code=status_code,
                account_type=account_type,
                query=incoming["query"],
                path_params=path_params,
                body=incoming["body"],
                duration_ms=duration_ms,
                cpu_ms=cpu_ms,
                rss_bytes=memory_bytes,
            )
        except Exception:
            _request_logger.exception("No se pudo cerrar la telemetría de la solicitud")
        finally:
            account_type_var.reset(token)


def _configure_json_logging(logger_provider: LoggerProvider | None) -> None:
    app_logger = logging.getLogger("app")
    app_logger.setLevel(logging.INFO)
    app_logger.propagate = False
    if not any(isinstance(handler, _JsonStreamHandler) for handler in app_logger.handlers):
        handler = _JsonStreamHandler()
        handler.setFormatter(CompactJsonFormatter())
        app_logger.addHandler(handler)
    if logger_provider is None:
        return
    if any(isinstance(handler, LoggingHandler) for handler in app_logger.handlers):
        return
    app_logger.addHandler(LoggingHandler(level=logging.INFO, logger_provider=logger_provider))


class _JsonStreamHandler(logging.StreamHandler):
    pass


def _record_server_span(
    *,
    account_type: str,
    query: Any,
    path_params: Any,
    body: Any,
    duration_ms: float,
    cpu_ms: float,
    rss_bytes: int | None,
) -> None:
    span = trace.get_current_span()
    if not span.is_recording():
        return
    span.set_attribute("account.type", account_type)
    span.set_attribute("request.duration_ms", round(duration_ms, 3))
    span.set_attribute("request.cpu_ms", round(cpu_ms, 3))
    if rss_bytes is not None:
        span.set_attribute("process.memory.rss_bytes", rss_bytes)
    _set_json_attribute(span, "http.request.query", query)
    _set_json_attribute(span, "http.request.path_params", path_params)
    _set_json_attribute(span, "http.request.body", body)


def _set_json_attribute(span: trace.Span, key: str, value: Any) -> None:
    limited = bounded(value)
    if limited is None:
        return
    span.set_attribute(key, json.dumps(limited, ensure_ascii=False, default=str))


def _stamp_response(response: Response) -> None:
    context = trace.get_current_span().get_span_context()
    if context.is_valid:
        response.headers["X-Trace-Id"] = format(context.trace_id, "032x")


def _log_request(
    request: Request,
    *,
    status_code: int,
    account_type: str,
    query: Any,
    path_params: Any,
    body: Any,
    duration_ms: float,
    cpu_ms: float,
    rss_bytes: int | None,
) -> None:
    route = request.scope.get("route")
    route_path = getattr(route, "path", None) or request.url.path
    _request_logger.info(
        "HTTP %s %s responded %s in %.1f ms",
        request.method,
        request.url.path,
        status_code,
        duration_ms,
        extra={
            "account_type": account_type,
            "http_method": request.method,
            "http_route": route_path,
            "http_status_code": status_code,
            "duration_ms": round(duration_ms, 3),
            "cpu_ms": round(cpu_ms, 3),
            "rss_bytes": rss_bytes,
            "request_query": query,
            "request_path_params": path_params or None,
            "request_body": body,
        },
    )


def _record_outbound_request(span: trace.Span, request: Any) -> None:
    if not span.is_recording():
        return
    url = getattr(request, "url", None)
    query = None
    params = getattr(url, "params", None)
    if params is not None:
        query = bounded(redact(collapse_pairs(list(params.multi_items()))))
    _set_json_attribute(span, "http.request.query", query)
    headers = getattr(request, "headers", None)
    content_type = ""
    if headers is not None:
        content_type = headers.get("content-type", "")
    body = body_from_stream(getattr(request, "stream", None), content_type)
    _set_json_attribute(span, "http.request.body", body)


async def _record_outbound_request_async(span: trace.Span, request: Any) -> None:
    _record_outbound_request(span, request)
