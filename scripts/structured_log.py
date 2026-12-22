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
    """Bind the current thread/task correlation X-Request-ID for structured logging."""
    _REQUEST_ID_CTX.set(request_id.strip())


def get_request_id() -> str:
    """Return the active correlation X-Request-ID (empty string when outside request scope)."""
    return _REQUEST_ID_CTX.get()


@contextlib.contextmanager
def bound_request_id(request_id: str) -> Iterator[None]:
    """Context manager binding `request_id` for the current block/worker and resetting cleanly."""
    token = _REQUEST_ID_CTX.set(request_id.strip())
    try:
        yield
    finally:
        _REQUEST_ID_CTX.reset(token)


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
    """Configure and return a logger honoring `EDUOSS_LOG_FORMAT` (`json`|`text`), `EDUOSS_LOG_LEVEL`, and optional rotating file sink."""
    chosen_fmt = (fmt or os.getenv("EDUOSS_LOG_FORMAT", "json")).strip().lower()
    chosen_lvl = (level or os.getenv("EDUOSS_LOG_LEVEL", "INFO")).strip().upper()
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, chosen_lvl, logging.INFO))
    logger.propagate = False
    formatter: logging.Formatter = (
        logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        if chosen_fmt == "text"
        else _JsonLineFormatter()
    )
    if not logger.handlers:
        handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    if log_file is not None:
        resolved = log_file.resolve()
        has_file = any(
            isinstance(h, logging.handlers.RotatingFileHandler) and Path(h.baseFilename).resolve() == resolved
            for h in logger.handlers
        )
        if not has_file:
            resolved.parent.mkdir(parents=True, exist_ok=True)
            fh = logging.handlers.RotatingFileHandler(
                resolved,
                maxBytes=max_bytes,
                backupCount=backup_count,
                encoding="utf-8",
            )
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
    """Append a bounded JSONL diagnostic trace under a file lock with size rotation."""
    payload: dict[str, object] = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        **({"request_id": get_request_id()} if get_request_id() else {}),
        **record,
    }
    raw_think = payload.get("thinking_summary")
    if isinstance(raw_think, str) and len(raw_think) > max_thinking_chars:
        payload["thinking_summary"] = raw_think[: max(0, max_thinking_chars - 3)] + "..."

    trace_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = trace_path.with_name(f"{trace_path.name}.lock")
    with _TRACE_LOCK, lock_path.open("a+", encoding="utf-8") as lock_fh:
        if os.name != "nt":
            import fcntl

            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            if trace_path.exists() and trace_path.stat().st_size >= max_bytes:
                stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
                archived = trace_path.with_name(f"{trace_path.stem}.{stamp}{trace_path.suffix}")
                os.replace(trace_path, archived)
                old_archives = sorted(trace_path.parent.glob(f"{trace_path.stem}.*{trace_path.suffix}"))
                if len(old_archives) > max_archives:
                    for old_fp in old_archives[: len(old_archives) - max_archives]:
                        old_fp.unlink(missing_ok=True)
            with trace_path.open("a", encoding="utf-8") as tfh:
                tfh.write(json.dumps(payload, separators=(",", ":"), default=str) + "\n")
        finally:
            if os.name != "nt":
                import fcntl

                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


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
