r"""Structured JSON / text logger helper for edu-oss services and operators (#118)."""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import UTC, datetime


class _JsonLineFormatter(logging.Formatter):
    """Emit compact single-line JSON records suitable for container log aggregation."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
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
    """Emit a structured log record with safe operational metadata fields."""
    logger.log(level, message, extra={"eduoss_fields": fields})
