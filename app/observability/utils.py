import json
import logging
import re
import socket
from collections.abc import Mapping
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

import jwt
import psutil
from fastapi import Request
from jwt.exceptions import InvalidTokenError as JWTError
from opentelemetry import trace

from app.config import settings

SERVICE_NAME = "palajaba-api"
active_service_name = SERVICE_NAME
_MAX_CAPTURE_BYTES = 8 * 1024
_SENSITIVE_PARTS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "authorization",
        "otp",
        "apikey",
        "bearer",
        "cookie",
        "cvv",
        "pin",
        "credential",
    }
)
_ROLE_TAGS = {
    "customer": "cliente",
    "seller": "tienda",
    "mensajero": "mensajero",
    "mensajero_setup": "mensajero",
    "gestor": "gestor",
    "gestor_setup": "gestor",
    "admin": "admin",
}
account_type_var: ContextVar[str | None] = ContextVar("account_type", default=None)
_process = psutil.Process()


def exclude_health_request(scope: Mapping[str, Any]) -> bool:
    path = scope.get("path") or ""
    return isinstance(path, str) and path.startswith("/api/health")


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            if _is_sensitive(str(key)):
                redacted[str(key)] = "[redacted]"
            else:
                redacted[str(key)] = redact(item)
        return redacted
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def absolute_endpoint(value: str) -> str | None:
    candidate = value.strip()
    if not candidate:
        return None
    parsed = urlsplit(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return candidate


def reachable_export_endpoint(value: str) -> str | None:
    """Return an OTLP URL only when something accepts the connection.

    gRPC resolves ``localhost`` to IPv6 first on Windows. A collector bound to
    127.0.0.1 then looks down and the exporter retries forever.
    """
    endpoint = absolute_endpoint(value)
    if endpoint is None:
        return None
    parsed = urlsplit(endpoint)
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if parsed.scheme == "https" else 4317)
    connect_host = "127.0.0.1" if host in {"localhost", "::1"} else host
    timeout = 0.4 if host in {"localhost", "127.0.0.1", "::1"} else 3.0
    try:
        with socket.create_connection((connect_host, port), timeout=timeout):
            pass
    except OSError:
        return None
    if connect_host == host and parsed.port:
        return endpoint
    return urlunsplit((parsed.scheme, f"{connect_host}:{port}", parsed.path, "", ""))


def otlp_auth_headers(raw_headers: str) -> dict[str, str]:
    """Cabeceras OTLP. Grafana Cloud manda Authorization=Basic%20… en OTEL_EXPORTER_OTLP_HEADERS."""
    headers: dict[str, str] = {}
    for part in raw_headers.split(","):
        piece = part.strip()
        if not piece or "=" not in piece:
            continue
        key, value = piece.split("=", 1)
        headers[key.strip().lower()] = unquote(value.strip())
    return headers


def otlp_protocol_is_http(protocol: str) -> bool:
    return protocol.strip().lower() in {"http/protobuf", "http/json", "http"}


def otel_resource(service_name: str, raw_attributes: str) -> dict[str, str]:
    """Recurso OTEL. OTEL_SERVICE_NAME pisa service.name de los atributos."""
    global active_service_name
    attributes: dict[str, str] = {}
    for part in raw_attributes.split(","):
        piece = part.strip()
        if "=" not in piece:
            continue
        key, value = piece.split("=", 1)
        key = unquote(key.strip())
        if key:
            attributes[key] = unquote(value.strip())
    name = service_name.strip() or attributes.get("service.name") or SERVICE_NAME
    attributes["service.name"] = name
    active_service_name = name
    return attributes


def account_type_from_header(authorization: str | None) -> str:
    if not authorization:
        return "invitado"
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return "invitado"
    try:
        payload = jwt.decode(token.strip(), settings.secret_key, algorithms=["HS256"])
    except JWTError:
        return "invitado"
    role = payload.get("role")
    if not isinstance(role, str):
        return "invitado"
    return _ROLE_TAGS.get(role, "invitado")


def collapse_pairs(pairs: list[tuple[str, str]]) -> dict[str, Any]:
    collapsed: dict[str, Any] = {}
    for key, value in pairs:
        current = collapsed.get(key)
        if current is None:
            collapsed[key] = value
        elif isinstance(current, list):
            current.append(value)
        else:
            collapsed[key] = [current, value]
    return collapsed


def bounded(value: Any) -> Any | None:
    if value is None or value == {} or value == []:
        return None
    text = json.dumps(value, ensure_ascii=False, default=str)
    if len(text.encode("utf-8")) > _MAX_CAPTURE_BYTES:
        return {"_truncated": True}
    return value


async def incoming_parameters(request: Request) -> dict[str, Any]:
    query = bounded(redact(collapse_pairs(list(request.query_params.multi_items()))))
    return {"query": query, "body": await _capture_body(request)}


def rss_bytes() -> int | None:
    try:
        return int(_process.memory_info().rss)
    except (psutil.Error, OSError):
        return None


def body_from_stream(stream: Any, content_type: str) -> Any | None:
    if "multipart/" in content_type:
        return {"_omitted": "multipart"}
    raw = getattr(stream, "_stream", None)
    if not isinstance(raw, (bytes, bytearray)):
        return None
    if len(raw) > _MAX_CAPTURE_BYTES:
        return {"_truncated": True}
    if "application/json" in content_type:
        try:
            return bounded(redact(json.loads(raw)))
        except json.JSONDecodeError:
            return {"_invalid_json": True}
    if "application/x-www-form-urlencoded" in content_type:
        parsed = parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True)
        collapsed = {
            key: values[0] if len(values) == 1 else values
            for key, values in parsed.items()
        }
        return bounded(redact(collapsed))
    return None


class CompactJsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "message": record.getMessage(),
            "Application": active_service_name,
        }
        span = trace.get_current_span()
        context = span.get_span_context()
        if context.is_valid:
            payload["trace_id"] = format(context.trace_id, "032x")
            payload["span_id"] = format(context.span_id, "016x")
        account_type = getattr(record, "account_type", None) or account_type_var.get()
        if account_type:
            payload["account.type"] = account_type
        for attr, key in (
            ("http_method", "http.method"),
            ("http_route", "http.route"),
            ("http_status_code", "http.status_code"),
            ("duration_ms", "duration_ms"),
            ("cpu_ms", "request.cpu_ms"),
            ("rss_bytes", "process.memory.rss_bytes"),
            ("request_query", "http.request.query"),
            ("request_path_params", "http.request.path_params"),
            ("request_body", "http.request.body"),
        ):
            value = getattr(record, attr, None)
            if value is not None:
                payload[key] = value
        return json.dumps(payload, ensure_ascii=False, default=str)


def _is_sensitive(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
    if not normalized:
        return False
    if normalized in _SENSITIVE_PARTS or "api_key" in normalized or "private_key" in normalized:
        return True
    return bool(set(normalized.split("_")) & _SENSITIVE_PARTS)


async def _capture_body(request: Request) -> Any | None:
    content_type = request.headers.get("content-type", "")
    if "multipart/" in content_type:
        return {"_omitted": "multipart"}
    if "application/json" not in content_type and "application/x-www-form-urlencoded" not in content_type:
        return None
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > _MAX_CAPTURE_BYTES:
        return {"_truncated": True}
    body = await request.body()
    if not body:
        return None
    if len(body) > _MAX_CAPTURE_BYTES:
        return {"_truncated": True}
    if "application/json" in content_type:
        try:
            return bounded(redact(json.loads(body)))
        except json.JSONDecodeError:
            return {"_invalid_json": True}
    parsed = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
    collapsed = {
        key: values[0] if len(values) == 1 else values
        for key, values in parsed.items()
    }
    return bounded(redact(collapsed))
