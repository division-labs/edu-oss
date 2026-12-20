r"""Structured JSON / text logger helper for edu-oss services and operators (#118)."""

from __future__ import annotations

import json
import logging
import os
import sys
from contextvars import ContextVar
from datetime import UTC, datetime

_REQUEST_ID_CTX: ContextVar[str] = ContextVar("eduoss_request_id", default="")


def set_request_id(request_id: str) -> None:
    """Bind the current thread/task correlation X-Request-ID for structured logging."""
    _REQUEST_ID_CTX.set(request_id.strip())


def get_request_id() -> str:
    """Return the active correlation X-Request-ID (empty string when outside request scope)."""
    return _REQUEST_ID_CTX.get()


class _JsonLineFormatter(logging.Formatter):
    """Emit compact single-line JSON records suitable for container log aggregation."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        req_id = get_request_id()
        if req_id:
            payload["request_id"] = req_id
        extra_fields = getattr(record, "eduoss_fields", None)
        if isinstance(extra_fields, dict):
            for k, v in extra_fields.items():
                if k not in payload:
                    payload[str(k)] = v
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, separators=(",", ":"), default=str)


def get_logger(name: str, fmt: str | None = None, level: str | None = None) -> logging.Logger:
    """Configure and return a logger honoring `EDUOSS_LOG_FORMAT` (`json`|`text`) and `EDUOSS_LOG_LEVEL`."""
    chosen_fmt = (fmt or os.getenv("EDUOSS_LOG_FORMAT", "json")).strip().lower()
    chosen_lvl = (level or os.getenv("EDUOSS_LOG_LEVEL", "INFO")).strip().upper()
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, chosen_lvl, logging.INFO))
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        if chosen_fmt == "text":
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
        else:
            handler.setFormatter(_JsonLineFormatter())
        logger.addHandler(handler)
    return logger


def log_event(logger: logging.Logger, level: int, message: str, **fields: object) -> None:
    """Emit a structured log record with safe operational metadata fields and optional OTLP export."""
    logger.log(level, message, extra={"eduoss_fields": fields})
    emit_otel_event(logger.name, message, **fields)


def emit_otel_event(service_name: str, event_name: str, **attributes: object) -> bool:
    """Best-effort OTLP/HTTP JSON log-event export when OTEL_EXPORTER_OTLP_ENDPOINT is set."""
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip().rstrip("/")
    if not endpoint:
        return False
    import urllib.error
    import urllib.request

    now_ns = str(int(datetime.now(UTC).timestamp() * 1_000_000_000))
    req_id = get_request_id()
    attrs = [{"key": str(k), "value": {"stringValue": str(v)}} for k, v in attributes.items()]
    if req_id:
        attrs.append({"key": "request_id", "value": {"stringValue": req_id}})
    body = json.dumps(
        {
            "resourceLogs": [
                {
                    "resource": {
                        "attributes": [{"key": "service.name", "value": {"stringValue": service_name}}]
                    },
                    "scopeLogs": [
                        {
                            "logRecords": [
                                {
                                    "timeUnixNano": now_ns,
                                    "body": {"stringValue": event_name},
                                    "attributes": attrs,
                                }
                            ]
                        }
                    ],
                }
            ]
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{endpoint}/v1/logs",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=1.5):
            return True
    except (urllib.error.URLError, OSError, TimeoutError):
        return False
