"""Messages about the problems nobody is there to see: a stop or a start that fails, a rule that gives up.

A queue and one task: an action never waits for a message, and never fails because of one. The URLs and the tokens of the
targets are secrets: they never go in a log, a status or an answer of the API.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
from prometheus_client import Counter

from kube_power.config import NTFY_PRIORITIES, NotificationsSettings, NotificationTarget
from kube_power.metrics import REGISTRY
from kube_power.web.i18n import LOCALES

log = logging.getLogger(__name__)
GROUP = 30.0  # seconds a problem waits for the next ones, to go in the same message
WAITING = 1000  # problems kept until the next message; the ones after are only counted
LINES = 10  # problems in a message, the others are counted
REASON = 300  # characters of a reason in a text
RETRIES = (5.0, 30.0, 120.0)
RETRY_AFTER_MAX = 300.0
TIMEOUT = 10.0
TELEGRAM = "https://api.telegram.org"
RULE = "schedule:"  # the user of an action that a rule did, see schedule.py
SENT = Counter("kube_power_notifications", "Messages to the notification targets", ["target", "result"], registry=REGISTRY)


@dataclass(frozen=True)
class Problem:
    type: str  # failed, skipped or unreachable
    at: str
    cluster: str
    app: str  # empty when a cluster did not answer
    action: str
    user: str
    reason: str = ""


@dataclass(frozen=True)
class Message:
    title: str
    body: str
    url: str
    events: list[dict]


class SendError(Exception):
    """What went wrong, without any secret, and whether to try again."""

    def __init__(self, text: str, again: bool = False, after: float = 0.0):
        super().__init__(text)
        self.again, self.after = again, after


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _shorten(text: str, size: int) -> str:
    return text if len(text) <= size else text[: size - 1] + "…"


def _shorten_bytes(text: str, size: int) -> str:
    raw = text.encode()
    return text if len(raw) <= size else raw[: size - 3].decode(errors="ignore") + "…"


def _line(texts: dict[str, str], problem: Problem) -> str:
    rule = problem.user.startswith(RULE)
    who = texts["notify.rule"].format(rule=problem.user.removeprefix(RULE)) if rule else problem.user or "?"
    line = texts[f"notify.{problem.type}_{problem.action}"].format(app=problem.app, cluster=problem.cluster, who=who)
    reason = _shorten(" ".join(problem.reason.split()), REASON)
    return f"{line}\n  {reason}" if reason else line


def compose(problems: list[Problem], language: str, link: str, left_out: int = 0) -> Message:
    texts, n = LOCALES[language], len(problems) + left_out
    lines = [_line(texts, p) for p in problems[:LINES]]
    if n > LINES:
        lines.append(texts["notify.more"].format(n=n - len(problems[:LINES])))
    title = texts["notify.title_one" if n == 1 else "notify.title_other"].format(n=n)
    return Message(title, "\n".join(lines), link, [asdict(p) for p in problems])


def _read(path: str, what: str) -> str:
    """A mounted Secret, read at each send: a new token applies without restart."""
    try:
        value = Path(path).read_text().strip()
    except (OSError, UnicodeDecodeError):
        value = ""
    if not value:
        raise SendError(f"the {what} is missing or empty in the Secret ({path})")
    return value


def _with_link(message: Message, size: int) -> str:
    """The whole message as one text: what is too long is cut before the link."""
    end = f"\n{message.url}" if message.url else ""
    return _shorten(f"{message.title}\n{message.body}", size - len(end)) + end


def _priority(target: NotificationTarget, message: Message) -> int:
    """The highest one of the problems of the message; one without any problem is a test."""
    priorities = NTFY_PRIORITIES | (target.priorities or {})
    kinds = {e["action"] if e["type"] == "failed" else e["type"] for e in message.events} or {"test"}
    return max(priorities[kind] for kind in kinds)


def _request(target: NotificationTarget, message: Message) -> tuple[str, dict, dict]:
    """The URL, the headers and the JSON body for a target."""
    url = _read(target.url_file, "URL") if target.url_file else target.url
    token = _read(target.token_file, "token") if target.token_file else ""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if target.type == "ntfy":
        body = {"topic": target.topic, "title": message.title, "message": _shorten_bytes(message.body, 4096)}
        body["priority"] = _priority(target, message)
        return url.rstrip("/") + "/", headers, body | ({"click": message.url} if message.url else {})
    if target.type == "discord":  # no mention: a reason may hold @everyone
        return url, {}, {"content": _with_link(message, 2000), "allowed_mentions": {"parse": []}}
    if target.type == "telegram":  # plain text: a reason is never read as Markdown
        url = f"{(url or TELEGRAM).rstrip('/')}/bot{token}/sendMessage"
        return url, {}, {"chat_id": str(target.chat_id), "text": _with_link(message, 4096)}
    text = f"{message.title}\n{message.body}"
    return url, headers, {"title": message.title, "text": text, "url": message.url, "events": message.events}


def _retry_after(response: httpx.Response) -> float:
    """In seconds. It may also be a date: the usual delay then."""
    value = response.headers.get("retry-after", "").strip()
    return min(float(value), RETRY_AFTER_MAX) if re.fullmatch(r"\d{1,9}(\.\d+)?", value) else 0.0


class Notifier:
    def __init__(
        self,
        settings: NotificationsSettings,
        link: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self.settings, self.link, self.transport, self.sleep = settings, link, transport, sleep
        self.status: dict[str, dict] = {}  # by target, the last message since the start: at, ok, error
        self._waiting: list[Problem] = []
        self._left_out = 0
        self._wake = asyncio.Event()
        self._sending: set[asyncio.Task] = set()

    def add(self, problem: Problem) -> None:
        """Send it soon. Never raises, never waits; nothing without a target."""
        if not self.settings.targets:
            return
        if len(self._waiting) < WAITING:
            self._waiting.append(problem)
        else:
            self._left_out += 1
        self._wake.set()

    async def run(self) -> None:
        try:
            while True:
                await self._wake.wait()
                await self.sleep(GROUP)
                self._wake.clear()
                problems, self._waiting, left_out, self._left_out = self._waiting, [], self._left_out, 0
                try:
                    message = compose(problems, self.settings.language, self.link, left_out)
                except Exception:
                    log.exception("notifications: cannot write the message")
                    continue
                for target in self.settings.targets:  # a target that is slow or down never delays the others
                    task = asyncio.create_task(self._deliver(target, message))
                    self._sending.add(task)
                    task.add_done_callback(self._sending.discard)
        finally:
            for task in self._sending:
                task.cancel()

    async def test(self) -> list[dict]:
        """One message to each target, at once and without a second try."""
        texts = LOCALES[self.settings.language]
        message = Message(texts["notify.test_title"], texts["notify.test"], self.link, [])
        targets = self.settings.targets
        errors = await asyncio.gather(*(self._deliver(t, message, retries=()) for t in targets))
        return [{"name": t.name, "type": t.type, "ok": not e, "error": e} for t, e in zip(targets, errors, strict=True)]

    async def _deliver(self, target: NotificationTarget, message: Message, retries: tuple[float, ...] = RETRIES) -> str:
        """Send, and try again when it can help. The error, empty when it is sent."""
        for delay in (*retries, None):
            try:
                await self._send(target, message)
                error = ""
                break
            except SendError as exc:
                error = str(exc)
                if delay is None or not exc.again:
                    break
                log.info("notification %s: %s, trying again", target.name, error)
                await self.sleep(max(delay, exc.after))
        self.status[target.name] = {"at": _now(), "ok": not error, "error": error}
        SENT.labels(target.name, "failed" if error else "sent").inc()
        if error:
            log.warning("notification %s: not sent: %s", target.name, error)
        else:
            log.info("notification %s: sent", target.name)
        return error

    async def _send(self, target: NotificationTarget, message: Message) -> None:
        try:
            url, headers, body = _request(target, message)
            async with httpx.AsyncClient(timeout=TIMEOUT, transport=self.transport, follow_redirects=False) as http:
                response = await http.post(url, headers=headers, json=body)
        except SendError:
            raise
        # only the kind of an error: its text may hold the URL or the token
        except httpx.TimeoutException:
            raise SendError(f"no answer within {TIMEOUT:.0f} s", again=True) from None
        except httpx.ConnectError:
            raise SendError("cannot connect (address, name, certificate or network policy)", again=True) from None
        except (httpx.UnsupportedProtocol, httpx.LocalProtocolError, httpx.InvalidURL, ValueError):
            raise SendError("the URL or the token is not valid") from None
        except Exception as exc:  # noqa: BLE001 - a message never breaks anything
            raise SendError(exc.__class__.__name__, again=isinstance(exc, httpx.TransportError)) from None
        code = response.status_code
        if code == 429 or code >= 500:
            raise SendError(f"HTTP {code}", again=True, after=_retry_after(response))
        if 300 <= code < 400:
            raise SendError(f"HTTP {code}: redirected, which is not followed; use the final URL")
        if code >= 400:
            raise SendError(f"HTTP {code}")
