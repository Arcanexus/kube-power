"""The languages of the UI: one JSON file of texts per language in locales/ (a new file is a new language).

The language of a request is the one chosen in the user menu (a cookie), else the browser's (Accept-Language),
else English. The API and the logs stay in English."""

from __future__ import annotations

import json
from contextvars import ContextVar
from pathlib import Path

from fastapi import FastAPI, Request

COOKIE = "kube_power_lang"
DEFAULT = "en"
LOCALES: dict[str, dict[str, str]] = {
    f.stem: json.loads(f.read_text(encoding="utf-8")) for f in sorted((Path(__file__).parent / "locales").glob("*.json"))
}
# The texts kube-power.js needs.
SCRIPT_PREFIXES = (
    "js.",
    "state.",
    "switch.",
    "unit.",
    "format.",
    "app.by",
    "app.frees",
    "filter.freed",
    "nodes.block",
    "nodes.takes",
    "nodes.preview",
    "nodes.card",
    "nodes.used",
    "nodes.reserved",
)

current: ContextVar[str] = ContextVar("lang", default=DEFAULT)


def _quality(params: str) -> float:
    for param in params.split(";"):
        name, _, value = param.strip().partition("=")
        if name == "q":
            try:
                return float(value)
            except ValueError:
                return 0.0
    return 1.0


def pick(cookie: str, accept: str) -> str:
    """The language of a request: the cookie's, else the best one of Accept-Language, else English."""
    if cookie in LOCALES:
        return cookie
    wanted = []
    for item in accept.split(","):
        tag, _, params = item.strip().partition(";")
        lang, quality = tag.strip().lower().split("-")[0], _quality(params)
        if lang in LOCALES and quality > 0:
            wanted.append((quality, lang))
    return max(wanted, key=lambda w: w[0])[1] if wanted else DEFAULT


def t(key: str, **values: object) -> str:
    return LOCALES[current.get()][key].format(**values)


def tn(key: str, n: int) -> str:
    """A text that depends on a number: `<key>_one` or `<key>_other`."""
    one = n == 1 or (n == 0 and t("format.zero_is") == "one")
    return t(f"{key}_{'one' if one else 'other'}", n=n)


def script_texts() -> dict[str, str]:
    return {k: v for k, v in LOCALES[current.get()].items() if k.startswith(SCRIPT_PREFIXES)}


def languages() -> dict[str, str]:
    return {lang: texts["lang.name"] for lang, texts in LOCALES.items()}


def _number(value: float, decimals: int) -> str:
    text = f"{value:.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", t("format.decimal"))


def mem(value: int | float | None) -> str:
    """Bytes in binary units: 2 GiB, 1.5 GiB, 512 MiB (2 Gio, 1,5 Gio, 512 Mio in French)."""
    if value is None:
        return "–"
    if value >= 1024**3:
        return f"{_number(value / 1024**3, 1)} {t('unit.gib')}"
    return f"{_number(value / 1024**2, 0)} {t('unit.mib')}"


def cpu(value: float | None) -> str:
    return "–" if value is None else f"{_number(value, 2)} CPU"


def when(value: str) -> str:
    """2026-12-21T10:00:00Z → 2026-12-21 10:00 UTC (kube-power.js shows it in the browser's format and time zone)."""
    if len(value) < 16:
        return value
    return t("format.date", y=value[:4], m=value[5:7], d=value[8:10], time=value[11:16])


def add_language(app: FastAPI) -> None:
    @app.middleware("http")
    async def language(request: Request, call_next):
        lang = pick(request.cookies.get(COOKIE, ""), request.headers.get("accept-language", ""))
        current.set(lang)
        response = await call_next(request)
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Content-Language"] = lang
            response.headers.append("Vary", "Accept-Language, Cookie")
        return response
