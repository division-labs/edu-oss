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
    """Bind the current thread/task correlation ``X-Request-ID`` for structured logging.

    Args:
        request_id: Incoming HTTP or task correlation ID string.
    """
    _REQUEST_ID_CTX.set(request_id.strip())


def get_request_id() -> str:
    """Return the active correlation ``X-Request-ID`` (empty string when outside request scope).

    Returns:
        Active correlation ID string stored in ``_REQUEST_ID_CTX``.
    """
    return _REQUEST_ID_CTX.get()


class _JsonLineFormatter(logging.Formatter):
    """Emit compact single-line JSON records suitable for container log aggregation."""

    def format(self, record: logging.LogRecord) -> str:
        """Serialize ``record``, active ``request_id``, and ``eduoss_fields`` to JSON.

        Args:
            record: Standard ``logging.LogRecord`` instance.

        Returns:
            Single-line compact JSON string.
        """
        # Assemble baseline structured log payload with UTC ISO timestamp.
        payload: dict[str, object] = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            # Include log level name, logger path, and rendered message text.
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        # Inject active request correlation ID and optional `eduoss_fields` extras.
        req_id = get_request_id()
        if req_id:
            payload["request_id"] = req_id
        # Extract structured metadata dict attached via `extra={"eduoss_fields": ...}`.
        extra_fields = getattr(record, "eduoss_fields", None)
        if isinstance(extra_fields, dict):
            # Preserve reserved core keys when merging caller-provided extra fields.
            for k, v in extra_fields.items():
                # Skip reserved core fields (`timestamp_utc`, `level`, `logger`, `message`).
                if k not in payload:
                    payload[str(k)] = v
        # Format exception traceback inline when `exc_info` is attached.
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        # Emit single-line compact JSON without spaces.
        return json.dumps(payload, separators=(",", ":"), default=str)


def get_logger(name: str, fmt: str | None = None, level: str | None = None) -> logging.Logger:
    """Configure and return a logger honoring ``EDUOSS_LOG_FORMAT`` (``json``|``text``) and ``EDUOSS_LOG_LEVEL``.

    Args:
        name: Logger namespace (typically ``__name__``).
        fmt: Optional output format override (``"json"`` or ``"text"``).
        level: Optional log level name override (e.g. ``"INFO"``, ``"DEBUG"``).

    Returns:
        Configured ``logging.Logger`` emitting to stdout without root propagation.
    """
    # Resolve output format and log level from overrides or environment variables.
    chosen_fmt = (fmt or os.getenv("EDUOSS_LOG_FORMAT", "json")).strip().lower()
    chosen_lvl = (level or os.getenv("EDUOSS_LOG_LEVEL", "INFO")).strip().upper()
    logger = logging.getLogger(name)
    # Apply requested log severity and disable root propagation.
    logger.setLevel(getattr(logging, chosen_lvl, logging.INFO))
    logger.propagate = False
    # Attach stdout StreamHandler once to avoid duplicate log lines on re-import.
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        if chosen_fmt == "text":
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
        else:
            # Default to single-line JSON formatter for container log scrapers.
            handler.setFormatter(_JsonLineFormatter())
        logger.addHandler(handler)
    return logger


def log_event(logger: logging.Logger, level: int, message: str, **fields: object) -> None:
    """Emit a structured log record with safe operational metadata fields and optional OTLP export.

    Args:
        logger: Target ``logging.Logger`` returned by ``get_logger``.
        level: Numeric ``logging`` severity level (e.g. ``logging.INFO``).
        message: Human-readable event message.
        **fields: Structured key-value metadata attached under ``eduoss_fields``.
    """
    logger.log(level, message, extra={"eduoss_fields": fields})
    emit_otel_event(logger.name, message, **fields)


def emit_otel_event(service_name: str, event_name: str, **attributes: object) -> bool:
    """Best-effort OTLP/HTTP JSON log-event export when ``OTEL_EXPORTER_OTLP_ENDPOINT`` is set.

    Args:
        service_name: OpenTelemetry ``service.name`` resource attribute.
        event_name: Event body string emitted to ``/v1/logs``.
        **attributes: Key-value attributes coerced to OTLP ``stringValue`` entries.

    Returns:
        ``True`` if OTLP collector accepted the POST request, else ``False``.
    """
    # Short-circuit immediately when no OTLP collector endpoint is configured.
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip().rstrip("/")
    if not endpoint:
        return False
    # Lazily import `urllib` only when OTLP export is enabled.
    import urllib.error
    import urllib.request

    # Convert timestamp to nanoseconds and encode attributes + correlation ID for OTLP JSON.
    now_ns = str(int(datetime.now(UTC).timestamp() * 1_000_000_000))
    req_id = get_request_id()
    attrs = [{"key": str(k), "value": {"stringValue": str(v)}} for k, v in attributes.items()]
    # Propagate active request correlation ID into OTLP attributes.
    if req_id:
        attrs.append({"key": "request_id", "value": {"stringValue": req_id}})
    # Wrap log record in OTLP/HTTP `resourceLogs -> scopeLogs -> logRecords` schema.
    body = json.dumps(
        {
            "resourceLogs": [
                {
                    "resource": {
                        "attributes": [{"key": "service.name", "value": {"stringValue": service_name}}]
                    },
                    # Attach single scopeLog containing the timestamped event record.
                    "scopeLogs": [
                        {
                            "logRecords": [
                                {
                                    "timeUnixNano": now_ns,
                                    "body": {"stringValue": event_name},
                                    # Attach stringified event metadata attributes.
                                    "attributes": attrs,
                                }
                            ]
                        }
                    ],
                }
            ]
        }
    ).encode("utf-8")
    # Issue best-effort HTTP POST with 1.5s timeout so telemetry outages never block callers.
    req = urllib.request.Request(
        f"{endpoint}/v1/logs",
        data=body,
        # Set JSON Content-Type header for OTLP/HTTP collector.
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # Suppress network/timeout errors so telemetry remains strictly non-blocking.
    try:
        with urllib.request.urlopen(req, timeout=1.5):
            return True
    except (urllib.error.URLError, OSError, TimeoutError):
        return False
