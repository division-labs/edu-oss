r"""Structured JSON / text logger helper for edu-oss services and operators (#118)."""

from __future__ import annotations

import contextlib
import json
import logging
import logging.handlers
import os
import sys
import threading
from collections.abc import Iterator
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

_REQUEST_ID_CTX: ContextVar[str] = ContextVar("eduoss_request_id", default="")
_TRACE_LOCK = threading.Lock()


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


@contextlib.contextmanager
def bound_request_id(request_id: str) -> Iterator[None]:
    """Context manager binding ``request_id`` for the current block/worker and resetting cleanly.

    Args:
        request_id: Correlation identifier propagated from HTTP ``X-Request-ID``.

    Yields:
        Control to the wrapped block while ``_REQUEST_ID_CTX`` holds ``request_id``.
    """
    token = _REQUEST_ID_CTX.set(request_id.strip())
    try:
        yield
    finally:
        _REQUEST_ID_CTX.reset(token)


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


def get_logger(
    name: str,
    fmt: str | None = None,
    level: str | None = None,
    *,
    log_file: Path | None = None,
    max_bytes: int = 5 * 1024 * 1024,
    backup_count: int = 3,
    stream: TextIO | None = None,
) -> logging.Logger:
    """Configure and return a logger honoring ``EDUOSS_LOG_FORMAT`` (``json``|``text``) and ``EDUOSS_LOG_LEVEL``.

    Args:
        name: Logger namespace (typically ``__name__``).
        fmt: Optional output format override (``"json"`` or ``"text"``).
        level: Optional log level name override (e.g. ``"INFO"``, ``"DEBUG"``).
        log_file: Optional rotating JSONL file path attached via ``RotatingFileHandler``.
        max_bytes: Maximum bytes per rotating log file before rollover.
        backup_count: Number of rotated log archive files retained.
        stream: Optional output stream (defaults to ``sys.stdout``).

    Returns:
        Configured ``logging.Logger`` emitting structured JSON or text records.
    """
    # Resolve output format and log level from overrides or environment variables.
    chosen_fmt = (fmt or os.getenv("EDUOSS_LOG_FORMAT", "json")).strip().lower()
    chosen_lvl = (level or os.getenv("EDUOSS_LOG_LEVEL", "INFO")).strip().upper()
    logger = logging.getLogger(name)
    # Apply requested log severity and disable root propagation.
    logger.setLevel(getattr(logging, chosen_lvl, logging.INFO))
    logger.propagate = False
    # Select human-readable text format or default structured JSON-lines formatter.
    formatter: logging.Formatter = (
        logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        if chosen_fmt == "text"
        else _JsonLineFormatter()
    )
    # Attach stdout/stderr StreamHandler once to avoid duplicate log lines on re-import.
    if not logger.handlers:
        handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    # Attach optional RotatingFileHandler once per resolved file path.
    if log_file is not None:
        resolved = log_file.resolve()
        # Check existing handlers by canonical path to make repeated get_logger calls idempotent.
        has_file = any(
            isinstance(h, logging.handlers.RotatingFileHandler) and Path(h.baseFilename).resolve() == resolved
            for h in logger.handlers
        )
        # Create parent directory and register JSONL RotatingFileHandler if missing.
        if not has_file:
            resolved.parent.mkdir(parents=True, exist_ok=True)
            # Configure size-capped UTF-8 log rotation to bound disk growth.
            fh = logging.handlers.RotatingFileHandler(
                resolved,
                # Enforce per-file size ceiling and fixed archive rollover count.
                maxBytes=max_bytes,
                backupCount=backup_count,
                encoding="utf-8",
            )
            # Format rotated file records as single-line JSON and attach handler.
            fh.setFormatter(_JsonLineFormatter())
            logger.addHandler(fh)
    return logger


def append_compact_trace(
    trace_path: Path,
    record: dict[str, object],
    *,
    max_bytes: int = 2 * 1024 * 1024,
    max_archives: int = 3,
    max_thinking_chars: int = 512,
) -> None:
    """Append a bounded JSONL diagnostic trace under a file lock with size rotation.

    Args:
        trace_path: Target JSONL trace file path.
        record: Compact trace metadata dictionary.
        max_bytes: Maximum bytes before rotating to timestamped archive.
        max_archives: Maximum rotated trace archive files retained on disk.
        max_thinking_chars: Hard truncation limit for ``thinking_summary``.
    """
    # Stamp UTC timestamp, optional request_id, and bound thinking_summary length.
    payload: dict[str, object] = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        **({"request_id": get_request_id()} if get_request_id() else {}),
        **record,
    }
    # Truncate verbose reasoning summaries so compact trace entries remain bounded in size.
    raw_think = payload.get("thinking_summary")
    if isinstance(raw_think, str) and len(raw_think) > max_thinking_chars:
        payload["thinking_summary"] = raw_think[: max(0, max_thinking_chars - 3)] + "..."

    # Acquire thread + POSIX advisory flock around size-based rotation and append.
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = trace_path.with_name(f"{trace_path.name}.lock")
    with _TRACE_LOCK, lock_path.open("a+", encoding="utf-8") as lock_fh:
        # Lock sibling `.lock` file across processes on POSIX hosts.
        if os.name != "nt":
            import fcntl

            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        # Rotate oversized trace file, prune old archives, and append compact JSONL record.
        try:
            if trace_path.exists() and trace_path.stat().st_size >= max_bytes:
                # Atomically move active trace file to UTC-stamped archive.
                stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
                archived = trace_path.with_name(f"{trace_path.stem}.{stamp}{trace_path.suffix}")
                os.replace(trace_path, archived)
                # Prune oldest rotated trace files beyond `max_archives`.
                old_archives = sorted(trace_path.parent.glob(f"{trace_path.stem}.*{trace_path.suffix}"))
                if len(old_archives) > max_archives:
                    for old_fp in old_archives[: len(old_archives) - max_archives]:
                        old_fp.unlink(missing_ok=True)
            # Append compact single-line JSON trace entry.
            with trace_path.open("a", encoding="utf-8") as tfh:
                tfh.write(json.dumps(payload, separators=(",", ":"), default=str) + "\n")
        finally:
            # Release POSIX advisory lock after rotation/append completes.
            if os.name != "nt":
                import fcntl

                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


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
