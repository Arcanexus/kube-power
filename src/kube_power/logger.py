"""The logs: one line per event, as JSON (the default) or as coloured text (`logs.format: text`), errors on stderr, the
rest on stdout. The last ones are kept in memory for the Logs tab of the Administration page.

Adapted from kube-tower's logger and logbuffer: the fields given with `extra=` are kept in the line, so an action logs
`{"msg": ..., "event": "power", "cluster": ..., "app": ...}` that log tools can filter and the Logs tab can colour.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
import time
import traceback
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime

# Attributes every LogRecord has: anything else was given with `extra=` and goes into the line.
_STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime", "taskName"}
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
KEPT = 2000  # lines in memory
_CREDENTIALS = re.compile(r"(?<=://)[^/\s@]+@")  # user:password@ of a URL
RESET = "\033[0m"
COLOURS = {"DEBUG": "\033[90m", "INFO": "\033[94m", "WARNING": "\033[93m", "ERROR": "\033[91m", "CRITICAL": "\033[91m"}
PART_COLOURS = {"app": "\033[1;96m", "user": "\033[95m", "ok": "\033[92m", "off": "\033[1m", "err": "\033[91m"}
RESULTS = {"on": "ok", "off": "off", "error": "err"}


def _message(record: logging.LogRecord) -> str:
    return _CREDENTIALS.sub("••••••@", record.getMessage())


def _exception(record: logging.LogRecord) -> str:
    if not record.exc_info:
        return ""
    return _CREDENTIALS.sub("••••••@", "".join(traceback.format_exception(*record.exc_info)).strip())


def _fields(record: logging.LogRecord) -> dict:
    return {k: v for k, v in vars(record).items() if k not in _STANDARD}


def _time(record: logging.LogRecord) -> str:
    return datetime.fromtimestamp(record.created, UTC).isoformat(timespec="seconds")


def parts(message: str, fields: dict) -> list[tuple[str, str]]:
    """The message cut into (text, kind): what its fields name (app, user, ok, off, err), the rest without a kind."""
    kinds: dict[str, str] = {}
    cluster, app = fields.get("cluster"), fields.get("app")
    if cluster and app:
        kinds[f"{cluster}/{app}"] = "app"
    for value, kind in ((app, "app"), (cluster, "app"), (fields.get("user"), "user")):
        if value:
            kinds.setdefault(str(value), kind)
    if (result := fields.get("result")) in RESULTS:
        kinds.setdefault(result, RESULTS[result])
    if not kinds:
        return [(message, "")]
    terms = "|".join(re.escape(k) for k in sorted(kinds, key=len, reverse=True))
    cut = re.split(rf"(?<![\w/-])({terms})(?![\w/-])", message)
    return [(text, kinds[text] if i % 2 else "") for i, text in enumerate(cut) if text]


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "time": _time(record),
            "level": record.levelname,
            "logger": record.name,
            "thread": threading.current_thread().name,
            "msg": _message(record),
        }
        line.update(_fields(record))
        if exc := _exception(record):
            line["exc"] = exc
        return json.dumps(line, default=str)


class TextFormatter(logging.Formatter):
    """For people reading `kubectl logs`: the time, the level in its colour, where it comes from, the message."""

    def format(self, record: logging.LogRecord) -> str:
        colour = COLOURS.get(record.levelname, "")
        text = "".join(
            f"{PART_COLOURS[kind]}{part}{RESET}" if kind else part for part, kind in parts(_message(record), _fields(record))
        )
        exc = f"\n{COLOURS['DEBUG']}{exc}{RESET}" if (exc := _exception(record)) else ""
        when = _time(record)[:19].replace("T", " ")
        grey = COLOURS["DEBUG"]
        return f"{grey}{when}{RESET} {colour}{record.levelname:<8}{RESET} {grey}{short(record.name)}{RESET} {text}{exc}"


FORMATS = {"json": JsonFormatter, "text": TextFormatter}


def short(name: str) -> str:
    """kube_power.web.login → login: what the reader needs of the name of a logger."""
    return name.rpartition(".")[2] if name.startswith("kube_power.") else name


@dataclass(frozen=True)
class LogLine:
    seq: int
    time: str
    level: str
    source: str
    message: str
    exc: str = ""
    fields: dict = field(default_factory=dict)

    @property
    def parts(self) -> list[tuple[str, str]]:
        return parts(self.message, self.fields)

    def as_dict(self) -> dict:
        about = {k: v for k in ("cluster", "app", "user") if (v := self.fields.get(k))}
        line = {"seq": self.seq, "time": self.time, "level": self.level, "source": self.source, "message": self.message}
        return {**line, **about, **({"exc": self.exc} if self.exc else {})}


class LogBuffer(logging.Handler):
    """The last lines. Their numbers only grow, also after a restart: a page left open goes on with the new ones."""

    def __init__(self, capacity: int = KEPT):
        super().__init__(level=logging.DEBUG)
        self.lines: deque[LogLine] = deque(maxlen=capacity)
        self.seq = int(time.time() * 1000)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            # called with self.lock held: the lines come from the event loop and from threads
            self.seq += 1
            line = (_time(record), record.levelname, short(record.name), _message(record), _exception(record), _fields(record))
            self.lines.append(LogLine(self.seq, *line))
        except Exception:  # noqa: BLE001 - logging must never break the application
            self.handleError(record)

    def since(self, after: int = 0) -> list[LogLine]:
        with self.lock:
            return [line for line in self.lines if line.seq > after]


def setup(level: str = "INFO", format: str = "json") -> LogBuffer:
    """Send every log of the process below ERROR to stdout, ERROR and above to stderr, and all of them to the buffer
    returned."""
    root = logging.getLogger()
    root.setLevel(logging.getLevelName(level.upper()))
    root.handlers.clear()
    formatter = FORMATS[format]()
    stdout = logging.StreamHandler(sys.stdout)
    stdout.addFilter(lambda record: record.levelno < logging.ERROR)
    stdout.setFormatter(formatter)
    stderr = logging.StreamHandler(sys.stderr)
    stderr.setLevel(logging.ERROR)
    stderr.setFormatter(formatter)
    buffer = LogBuffer()
    for handler in (stdout, stderr, buffer):
        root.addHandler(handler)
    # httpx writes the URL of each request, and the one of a Discord webhook or a Telegram bot is a secret; uvicorn says
    # again what main.py says at startup
    for name in ("httpx", "httpcore", "uvicorn"):
        logging.getLogger(name).setLevel(logging.WARNING)
    return buffer


def get(name: str) -> logging.Logger:
    return logging.getLogger(name)
