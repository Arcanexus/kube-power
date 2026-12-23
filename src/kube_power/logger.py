"""JSON logs, one object per line: errors on stderr, the rest on stdout.

Adapted from kube-tower's logger (JsonFormatter): the fields given with `extra=` are kept in the line,
so an action logs `{"msg": ..., "event": "power", "cluster": ..., "app": ...}` that log tools can filter.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import traceback
from datetime import UTC, datetime

# Attributes every LogRecord has: anything else was given with `extra=` and goes into the line.
_STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime", "taskName"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "thread": threading.current_thread().name,
            "msg": record.getMessage(),
        }
        line.update({k: v for k, v in vars(record).items() if k not in _STANDARD})
        if record.exc_info:
            line["exc"] = "".join(traceback.format_exception(*record.exc_info)).strip()
        return json.dumps(line, default=str)


def setup(level: str = "INFO") -> None:
    """Send every log of the process as JSON lines: below ERROR to stdout, ERROR and above to stderr."""
    root = logging.getLogger()
    root.setLevel(logging.getLevelName(level.upper()))
    root.handlers.clear()
    formatter = JsonFormatter()
    stdout = logging.StreamHandler(sys.stdout)
    stdout.addFilter(lambda record: record.levelno < logging.ERROR)
    stdout.setFormatter(formatter)
    stderr = logging.StreamHandler(sys.stderr)
    stderr.setLevel(logging.ERROR)
    stderr.setFormatter(formatter)
    root.addHandler(stdout)
    root.addHandler(stderr)
    # they write the URL of each request, and the one of a Discord webhook or a Telegram bot is a secret
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def get(name: str) -> logging.Logger:
    return logging.getLogger(name)
