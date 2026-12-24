import json
import re
from string import Formatter

import pytest

from kube_power.web import i18n
from kube_power.web.templating import HERE, STATIC
from test_api import FakeHistory, _client, _settings

PAGES = ("/cards", "/table", "/nodes", "/history", "/schedules", "/about", "/administration", "/apps/k3s/immich")


def _fields(text):
    return {name for _, name, _, _ in Formatter().parse(text) if name}


def test_locales_have_the_same_texts():
    assert {"en", "fr"} <= set(i18n.LOCALES)
    reference = i18n.LOCALES["en"]
    for lang, texts in i18n.LOCALES.items():
        assert texts.keys() == reference.keys(), lang
        for key, text in texts.items():
            assert text, f"{lang}: {key} is empty"
            assert _fields(text) == _fields(reference[key]), f"{lang}: {key}"


def test_every_text_used_exists():
    sources = [*(HERE / "templates").glob("*.html"), *HERE.glob("*.py")]
    used = {k for f in sources for k in re.findall(r"""\bt\(\s*["']([\w.]+)["']""", f.read_text())}
    used |= set(re.findall(r"""\bt\(\s*"([\w.]+)\"""", (STATIC / "kube-power.js").read_text()))
    assert len(used) > 60
    assert used <= i18n.LOCALES["en"].keys()


def test_script_texts_are_sent_to_the_page():
    used = set(re.findall(r"""\bt\(\s*"([\w.]+)\"""", (STATIC / "kube-power.js").read_text()))
    assert used and used <= i18n.script_texts().keys()


@pytest.mark.parametrize(
    ("cookie", "accept", "expected"),
    [
        ("", "fr-CA,fr;q=0.9,en;q=0.8", "fr"),
        ("", "de,en;q=0.5,fr;q=0.7", "fr"),
        ("", "de-DE,de", "en"),
        ("", "", "en"),
        ("", "fr;q=0,en;q=0.1", "en"),
        ("", "fr;q=oops,en;q=0.1", "en"),
        ("en", "fr", "en"),
        ("../evil", "fr", "fr"),
    ],
)
def test_pick(cookie, accept, expected):
    assert i18n.pick(cookie, accept) == expected


def test_pages_follow_the_language():
    c, _ = _client(_settings(), history=FakeHistory())
    with c:
        c.headers["accept-language"] = "en-GB"
        for path in PAGES:
            r = c.get(path)
            assert r.headers["content-language"] == "en" and "Accept-Language" in r.headers["vary"]
            # the only accents left are in the name of the language itself
            assert not re.search("[éèàçêœ]", r.text.replace("Français", "")), path
        page = c.get("/cards").text
        assert '<html lang="en"' in page and 'aria-label="Turn off immich"' in page and "MiB" in page
        texts = json.loads(re.search(r'<script type="application/json" id="texts">(.*?)</script>', page, re.S)[1])
        assert texts["state.off"] == "off"
        c.cookies.set(i18n.COOKIE, "fr")
        assert 'aria-label="Éteindre immich"' in c.get("/cards").text
        assert "content-language" not in c.get("/api/apps").headers


def test_language_choice_in_the_menu():
    c, _ = _client(_settings())
    with c:
        page = c.get("/cards").text
        assert 'data-lang-choice="auto" aria-pressed="true"' in page
        c.cookies.set(i18n.COOKIE, "en")
        page = c.get("/cards").text
        assert 'data-lang-choice="en" aria-pressed="true"' in page and 'data-lang-choice="auto" aria-pressed="false"' in page


def test_numbers_and_plurals(monkeypatch):
    token = i18n.current.set("en")
    try:
        assert i18n.mem(1.5 * 1024**3) == "1.5 GiB" and i18n.cpu(0.25) == "0.25 CPU"
        assert i18n.tn("detail.jobs", 0) == "0 jobs running" and i18n.tn("detail.jobs", 1) == "1 job running"
        i18n.current.set("fr")
        assert i18n.mem(1.5 * 1024**3) == "1,5 Gio" and i18n.cpu(0.25) == "0,25 CPU"
        assert i18n.tn("detail.jobs", 0) == "0 job en cours" and i18n.tn("detail.jobs", 2) == "2 jobs en cours"
    finally:
        i18n.current.reset(token)
