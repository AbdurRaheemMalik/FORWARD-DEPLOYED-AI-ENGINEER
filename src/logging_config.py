"""JSON logging (Exercise 3.3.2). One line per event, machine-readable.
Log ids, codes and timings only: never names, emails, complaint text or .env values."""
import json
import logging
import sys
from datetime import datetime, timezone

LOGGER_NAME = "complaints_api"
SAFE_FIELDS = ("correlation_id", "method", "path", "status", "duration_ms", "error_code")


class JsonFormatter(logging.Formatter):
    def format(self, record):
        line = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "level": record.levelname, "event": record.getMessage()}
        for field in SAFE_FIELDS:
            if hasattr(record, field):
                line[field] = getattr(record, field)
        return json.dumps(line)


def configure_logging(level="INFO"):
    """One stdout handler with JsonFormatter on the LOGGER_NAME logger (added only once)."""
    logger = get_logger()
    if not any(getattr(h, "_complaints_json", False) for h in logger.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        handler._complaints_json = True   # marks our handler so create_app() can run many times
        logger.addHandler(handler)
    logger.setLevel(level)
    return logger


def get_logger():
    return logging.getLogger(LOGGER_NAME)
