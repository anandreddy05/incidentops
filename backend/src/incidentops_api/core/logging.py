"""Structured logging: one JSON object per line on stderr."""

import json
import logging
from datetime import UTC, datetime


class JsonFormatter(logging.Formatter):
    """Format each log record as a single-line JSON object.

    Keys: ``timestamp`` (UTC, taken when the record is formatted), ``level``,
    ``logger``, ``message`` and, when the record carries exception info,
    ``exception`` with the formatted traceback.
    """

    def format(self, record: logging.LogRecord) -> str:
        """Return the record as a JSON string."""
        log_data = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        if record.exc_info:
            log_data["exception"] = self.formatException(record.exc_info)

        return json.dumps(log_data)


def configure_logging(log_level: str = "INFO") -> None:
    """Route all logging through one JSON handler on the root logger.

    Removes the root logger's existing handlers first, so calling it twice does
    not duplicate output. :mod:`incidentops_api.main` calls it at import time.

    Args:
        log_level: Level name such as ``"INFO"``; case-insensitive.
    """
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(log_level.upper())
