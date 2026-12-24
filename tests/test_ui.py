import json
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from types import SimpleNamespace

import httpx
import pytest
from cronsim import CronSim

from kube_power import __version__
from kube_power import annotations as ann
from kube_power.config import NotificationTarget, ScheduleRule, SchedulesSettings
from kube_power.history import Entry
from kube_power.resources import requests_annotation
from kube_power.web import i18n, planning
from kube_power.web.cron_text import describe
from test_api import BOB, FakeHistory, _app, _bob, _client, _settings, _sources

OFF = {ann.STATE: "off", ann.BY: "alex", ann.REQUESTS: requests_annotation(0.5, 2 * 1024**3)}


class Tags(HTMLParser):
    """Every element with its attributes and the path of its parents."""

    def __init__(self):
        super().__init__()
        self.stack: list[tuple[str, dict]] = []
        self.elements: list[tuple[str, dict, list[tuple[str, dict]]]] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.elements.append((tag, attrs, list(self.stack)))
        if tag not in ("input", "img", "br", "meta", "link", "use", "path", "source", "hr"):
            self.stack.append((tag, attrs))

    def handle_startendtag(self, tag, attrs):
        self.elements.append((tag, dict(attrs), list(self.stack)))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break


def _parse(html: str) -> Tags:
    tags = Tags()
    tags.feed(html)
    return tags


def _card(html: str, key: str) -> str:
    start = html.index(f'data-app="{key}"')
    return html[start : html.index("</article>", start)]


def test_default_view_is_cards():
    c, _ = _client(_settings())
    with c:
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "cards"
        assert c.get("/?view=table", follow_redirects=False).headers["location"] == "table"
        assert c.get("/?view=nodes&cluster=k3s", follow_redirects=False).headers["location"] == "nodes?cluster=k3s"
        assert c.get("/?view=evil", follow_redirects=False).headers["location"] == "cards"
        page = c.get("/cards").text
        assert 'lang="fr"' in page and 'data-view="cards"' in page
        assert 'data-app="k3s/immich"' in page and 'data-app="lab/web"' in page


def test_view_switch_links():
    c, _ = _client(_settings())
    with c:
        page = c.get("/table?cluster=k3s").text
        links = [a for tag, a, _ in _parse(page).elements if tag == "a" and "view-link" in a.get("class", "")]
        assert [a["href"] for a in links] == ["cards?cluster=k3s", "table?cluster=k3s", "nodes?cluster=k3s"]
        assert [a.get("aria-current") for a in links] == [None, "page", None]
        assert all(a.get("aria-label") for a in links)
        assert "en direct" in page and 'aria-live="polite"' in page
        assert 'href="history?cluster=k3s"' in page
        # only k3s is shown
        assert 'data-app="k3s/immich"' in page and 'data-app="lab/web"' not in page


def test_a_protected_app_that_is_off_keeps_its_switch_to_start():
    sources = _sources()
    sources["k3s"].objects["Application"][0] = _app("immich", "immich", annotations={ann.STATE: "off"})
    settings = _settings()
    settings.protected.append("immich")
    c, _ = _client(settings, sources)
    with c:
        immich = _card(c.get("/cards").text, "k3s/immich")
        assert 'aria-label="Allumer immich"' in immich and "Protégée" not in immich


def test_protected_card_has_no_switch():
    c, _ = _client(_settings())
    with c:
        page = c.get("/cards").text
        argocd = _card(page, "k3s/argocd")
        assert 'role="switch"' not in argocd and "Protégée" in argocd
        immich = _card(page, "k3s/immich")
        assert 'role="switch"' in immich and 'aria-checked="true"' in immich
        assert 'aria-label="Éteindre immich"' in immich
        assert "allumée" in immich


def test_unstoppable_and_states():
    sources = _sources()
    sources["k3s"].objects["Application"][0] = _app("immich", "immich", annotations={ann.STATE: "off", ann.BY: "alex"})
    c, _ = _client(_settings(), sources)
    with c:
        immich = _card(c.get("/cards").text, "k3s/immich")
        assert 'aria-checked="false"' in immich and 'aria-label="Allumer immich"' in immich and "éteinte" in immich


def test_icons_have_labels():
    c, _ = _client(_settings(), history=FakeHistory())
    with c:
        pages = [c.get(p).text for p in ("/cards", "/table", "/nodes", "/history", "/apps/k3s/immich")]
    for page in pages:
        for tag, _attrs, parents in _parse(page).elements:
            if tag != "svg":
                continue
            holder = next(((t, a) for t, a in reversed(parents) if t in ("a", "button")), None)
            if holder is not None:
                assert holder[1].get("aria-label"), f"<{holder[0]}> with an icon has no aria-label: {holder[1]}"


def test_the_stop_is_confirmed_on_the_switch():
    c, _ = _client(_settings(), _sources(job_running=True))
    with c:
        page = c.get("/cards").text
        assert "<dialog" not in page and c.get("/apps/k3s/immich/confirm").status_code == 404
        (switch,) = [a for _, a, _ in _parse(_card(page, "k3s/immich")).elements if a.get("role") == "switch"]
        assert switch["data-action"] == "stop" and "data-armed" not in switch
        assert '<span class="confirm-word">Éteindre ?</span>' in _card(page, "k3s/immich")
        # what the window said is in the detail panel: what goes to 0, and why the stop is refused
        assert "Deployment immich/immich" in c.get("/apps/k3s/immich").text
        assert "1 job running" in c.get("/apps/k3s/n8n").text


def test_the_switch_says_when_a_stop_loses_data():
    settings, sources = _settings(), _sources()
    settings.loses_data = ["imm*"]
    volumes = {
        "volumes": [{"name": "data", "emptyDir": {}}],
        "containers": [{"volumeMounts": [{"name": "data", "mountPath": "/d"}]}],
    }
    (immich,) = [d for d in sources["k3s"].objects["Deployment"] if d["metadata"]["name"] == "immich"]
    immich["spec"].update(replicas=0, template={"spec": volumes})
    c, _ = _client(settings, sources)
    with c:
        page = c.get("/cards").text
        assert "data-loses-data" in _card(page, "k3s/immich") and "Éteindre et perdre les données ?" in _card(page, "k3s/immich")
        assert "data-loses-data" not in _card(page, "k3s/n8n") and "Éteindre ?" in _card(page, "k3s/n8n")
        detail = c.get("/apps/k3s/immich").text
        assert "Cette appli perd des données à chaque arrêt." in detail
        assert "Vidé à chaque arrêt (emptyDir)" in detail and "Deployment immich" in detail and "data: /d" in detail
        assert "emptyDir" not in c.get("/apps/k3s/n8n").text
        assert {a["name"]: a["losesData"] for a in c.get("/api/apps?cluster=k3s").json()} == {
            "argocd": False,
            "immich": True,
            "n8n": False,
        }


def test_readonly_controls_disabled(secret_dir):
    c, _ = _client(_settings(secret_dir, anonymous_role="readonly"))
    with c:
        page = c.get("/cards").text
        immich = _card(page, "k3s/immich")
        (switch,) = [a for tag, a, _ in _parse(immich).elements if a.get("role") == "switch"]
        assert "disabled" in switch and "lecture seule" in immich
        assert 'href="login"' in page  # log in to act
        admin = c.get("/cards", auth=("admin", "s3cret")).text
        (switch,) = [a for tag, a, _ in _parse(_card(admin, "k3s/immich")).elements if a.get("role") == "switch"]
        assert "disabled" not in switch
        assert "Se déconnecter" in admin


def test_pages_hide_invisible_clusters(secret_dir, monkeypatch):
    c, _ = _client(_bob(secret_dir, monkeypatch), history=FakeHistory())
    with c:
        page = c.get("/cards", auth=BOB).text
        assert "k3s" not in page.split("<main", 1)[1]
        assert c.get("/apps/k3s/immich", auth=BOB).status_code == 403
        assert c.get("/nodes?cluster=k3s", auth=BOB).status_code == 403
        assert "immich" not in c.get("/history", auth=BOB).text.split("<main", 1)[1]


def test_table_nodes_history_and_detail():
    c, cache = _client(_settings(), history=FakeHistory())
    with c:
        table = c.get("/table").text
        assert 'aria-sort="descending"' in table and "data-sort" in table
        nodes = c.get("/nodes").text
        assert "node-1" in nodes and "k3s" in nodes and "surcharge" not in nodes and 'aria-label="CPU réservé : ' in nodes
        pod = cache.stores["k3s"].pods[0]
        pod["spec"] = {"nodeName": "node-1", "containers": [{"resources": {"requests": {"memory": "7Gi"}}}]}
        nodes = c.get("/nodes").text
        assert (
            "surcharge mémoire" in nodes
            and "surcharge CPU" not in nodes
            and 'aria-label="immich : allumée, 7 Gio réservés"' in nodes
        )
        history = c.get("/history").text
        assert "alex" in history and "immich" in history
        detail = c.get("/apps/k3s/immich").text
        assert "Deployment immich/immich" in detail and "server-1" in detail
        assert 'aria-label="Ouvrir immich dans Argo CD"' in detail


def test_views_have_a_search_and_a_state_filter():
    sources = _sources()
    sources["k3s"].objects["Application"][0] = _app("immich", "immich", annotations=OFF)
    c, _ = _client(_settings(), sources)
    with c:
        for view in ("/cards", "/table", "/nodes"):
            page = c.get(view).text
            elements = _parse(page).elements
            (search,) = [a for tag, a, _ in elements if tag == "input" and a.get("data-filter") == "search"]
            assert search["type"] == "search" and search["aria-label"] == "Rechercher une application"
            buttons = [a for tag, a, _ in elements if tag == "button" and "data-state-choice" in a]
            assert [(b["data-state-choice"], b["aria-pressed"]) for b in buttons] == [
                ("", "true"),
                ("on", "false"),
                ("off", "false"),
            ]
            counts = [re.search(rf'data-count="{k}">(\d+)<', page)[1] for k in ("all", "on", "off")]
            assert counts == ["4", "3", "1"] and "2 Gio libérés" in page
            # each app once, with what the search looks in: name, cluster, category, namespaces
            (immich,) = [a for _, a, _ in elements if a.get("data-app") == "k3s/immich" and "data-search" in a]
            assert {"immich", "k3s"} <= set(immich["data-search"].split()) and immich["data-mem"] == str(2 * 1024**3)


def test_card_of_an_app_that_is_off():
    sources = _sources()
    sources["lab"].objects["Application"][0] = _app("web", "web", annotations=OFF)
    c, _ = _client(_settings(), sources)
    with c:
        web = _card(c.get("/cards").text, "lab/web")
    assert "Libère 2 Gio et 0,5 CPU" in web and "par alex" in web
    # no Argo CD link on this cluster and no URL: both places are kept
    assert web.count('class="icon-slot"') == 2


def test_the_link_of_an_app_that_is_off_is_disabled():
    sources = _sources()
    application = _app("immich", "immich")
    application["status"]["summary"] = {"externalURLs": ["https://photos.example.com/"]}
    sources["k3s"].objects["Application"][0] = application
    c, _ = _client(_settings(), sources)
    with c:
        immich = _card(c.get("/cards").text, "k3s/immich")
    # the style sheet shows one or the other, following the live state
    assert 'class="icon-link app-link"' in immich and 'class="icon-slot link-off"' in immich


def test_nodes_list_the_apps_that_are_off():
    sources = _sources()
    sources["k3s"].objects["Application"][0] = _app("immich", "immich", annotations=OFF)
    c, _ = _client(_settings(), sources)
    with c:
        page = c.get("/nodes").text
    start = page.index('data-app="k3s/immich"')
    row = page[start : page.index("</li>", start)]
    assert 'data-state="off"' in row and 'aria-label="Allumer immich"' in row and "Réservait 2 Gio" in row
    assert "width: 25.0%" in row  # 2 GiB on a node of 8
    assert "Éteintes sur k3s" in page and "8 Gio non réservés" in page


def test_nodes_show_what_is_really_used():
    sources = _sources()
    c, cache = _client(_settings(), sources)
    with c:
        store = cache.stores["k3s"]
        pod = store.pods[0]
        pod["spec"] = {"nodeName": "node-1", "containers": [{"resources": {"requests": {"memory": "6Gi"}}}]}
        store.rss = {(pod["metadata"]["namespace"], pod["metadata"]["name"]): 1024**3}
        assert "est pas mesurée" in c.get("/nodes?cluster=k3s").text  # nothing from metrics-server for the node
        store.node_metrics = {"node-1": (0.5, 3 * 1024**3)}
        page = c.get("/nodes?cluster=k3s").text
    assert "est pas mesurée" not in page and "3 Gio sur 8 Gio" in page and "6 Gio réservés" in page and "5 Gio libres" in page
    (block,) = [a for tag, a, _ in _parse(page).elements if tag == "button" and "block" in a.get("class", "").split()]
    assert block["aria-label"] == "immich : allumée, 1 Gio utilisés" and "12.5%" in block["style"]
    assert "Système, cache et autres pods : 2 Gio" in page and 'class="reserved-mark" style="left: 75.0%"' in page


def _preview(template: dict | None, node: dict | None = None) -> dict:
    """What the Nodes view says of immich, off, with this pod template (None: its workload is gone)."""
    sources = _sources()
    k3s = sources["k3s"]
    k3s.objects["Application"][0] = _app("immich", "immich", annotations=OFF)
    if template is None:
        k3s.objects["Deployment"] = [d for d in k3s.objects["Deployment"] if d["metadata"]["name"] != "immich"]
    for deployment in k3s.objects["Deployment"]:
        if deployment["metadata"]["name"] == "immich":
            deployment["metadata"]["annotations"] = {ann.REPLICAS: "2"}
            deployment["spec"]["template"] = {"spec": template}
    c, cache = _client(_settings(), sources)
    with c:
        cache.stores["k3s"].nodes[0].update(node or {})
        page = c.get("/nodes?cluster=k3s").text
    assert '"nodes.card_none"' in page and 'id="hover-card"' in page
    return json.loads(page.split('class="placements">')[1].split("</script>")[0])["immich"]


def _containers(memory: str, limit: str = "") -> dict:
    resources = {"requests": {"memory": memory, "cpu": "100m"}} | ({"limits": {"memory": limit}} if limit else {})
    return {"containers": [{"resources": resources}]}


def test_nodes_say_where_an_app_that_is_off_could_go():
    gib = 1024**3
    fits = _preview(_containers("1Gi", "2Gi"))
    assert fits["nodes"]["node-1"] == {"text": "immich devrait tenir ici", "tone": "ok", "size": 2 * gib}
    assert dict(fits["card"]) == {
        "Pods qui ont une place": "2 sur 2",
        "Réservé": "2 Gio, 0,2 CPU",
        "Limite": "4 Gio",
    }
    some = _preview(_containers("5Gi"))
    assert some["nodes"]["node-1"] == {"text": "Pods qui tiennent ici : 1 sur 2", "tone": "ok", "size": 5 * gib}
    assert some["card"][0][1] == "1 sur 2" and dict(some["card"])["Limite"] == "aucune"
    over = _preview(_containers("1Gi", "6Gi"))["nodes"]["node-1"]
    assert (over["text"], over["tone"]) == ("immich tient, mais pas jusqu'à sa limite (12 Gio)", "warn")
    lacks = _preview(_containers("9Gi"))["nodes"]["node-1"]
    assert lacks == {"text": "Il manque 1 Gio pour immich", "tone": "warn", "size": 0}


def test_nodes_say_which_rule_keeps_an_app_away():
    selector = _preview(_containers("1Gi") | {"nodeSelector": {"disk": "ssd"}})
    assert selector["nodes"]["node-1"]["text"] == "Sélecteur non respecté : disk=ssd"
    assert ["Nœuds exigés", "disk=ssd"] in selector["card"]
    cordoned = _preview(_containers("1Gi"), {"spec": {"unschedulable": True}})
    assert cordoned["nodes"]["node-1"]["text"] == "N'accepte pas de nouveaux pods (cordon)"


def test_an_app_without_a_known_pod_counts_as_one():
    # its operator creates its workloads again: the requests saved at the stop
    assert dict(_preview(None)["card"])["Réservé"] == "2 Gio, 0,5 CPU"


def test_the_cpu_gauge_opens_the_row_of_a_node():
    c, cache = _client(_settings())
    with c:
        cache.stores["k3s"].node_metrics = {"node-1": (3.5, 1024**3)}
        busy = c.get("/nodes?cluster=k3s").text
        cache.stores["k3s"].node_metrics = {"node-1": (1.0, 1024**3)}
        calm = c.get("/nodes?cluster=k3s").text
    assert 'aria-label="CPU utilisé : 3,5 CPU sur 4 CPU (88 %)"' in busy and 'stroke-dasharray="88 100"' in busy
    assert "surcharge CPU" in busy and "surcharge mémoire" not in busy and 'class="gauge high"' in busy
    assert "(25 %)" in calm and "surcharge" not in calm and 'class="gauge"' in calm
    assert busy.index('class="gauge high"') < busy.index('class="node-head"')


def test_an_app_that_is_off_takes_back_what_it_really_used():
    def row(requests, peaks):
        sources = _sources()
        sources["k3s"].objects["Application"][0] = _app("immich", "immich", annotations=OFF | {ann.REQUESTS: requests})
        c, cache = _client(_settings(), sources)
        with c:
            cache.stores["k3s"].peaks = peaks
            page = c.get("/nodes?cluster=k3s").text
        return page[page.index('data-app="k3s/immich"') :].split("</li>")[0], page

    gib = 1024**3
    used, page = row(requests_annotation(1, 4 * gib, gib), {"immich": (1, 2 * gib)})
    assert "Utilisait 1 Gio" in used and "width: 12.5%" in used and "1 Gio libérés" in page
    peak, _ = row(requests_annotation(1, 4 * gib), {"immich": (1, 2 * gib)})
    assert "Pic sur 7 j : 2 Gio" in peak and "width: 25.0%" in peak
    assert "Réservait 4 Gio" in row(requests_annotation(1, 4 * gib), {})[0]


def test_node_blocks_show_the_state():
    c, cache = _client(_settings())
    with c:
        cache.stores["k3s"].pods[0]["spec"] = {
            "nodeName": "node-1",
            "containers": [{"resources": {"requests": {"memory": "2Gi"}}}],
        }
        page = c.get("/nodes").text
    (block,) = [a for tag, a, _ in _parse(page).elements if tag == "button" and "block" in a.get("class", "").split()]
    assert block["data-state"] == "on" and block["aria-label"] == "immich : allumée, 2 Gio réservés"


def test_table_keeps_its_roles_as_a_list():
    c, _ = _client(_settings())
    with c:
        elements = _parse(c.get("/table").text).elements
    # its display changes on phones, which would drop the implicit roles
    roles = {tag: {a.get("role") for t, a, _ in elements if t == tag} for tag in ("table", "tr", "td")}
    assert roles == {"table": {"table"}, "tr": {"row"}, "td": {"cell"}}


def test_table_actions_start_with_aligned_links():
    c, _ = _client(_settings())
    with c:
        page = c.get("/table").text
    for key in ("k3s/immich", "lab/web"):
        row = page[page.index(f'data-app="{key}"') :]
        actions = row[row.index('class="actions"') : row.index("</tr>")]
        slots = [a for _, a, _ in _parse("<td " + actions).elements if a.get("class") in ("icon-link", "icon-slot")]
        assert len(slots) == 2, key  # a missing link keeps its place, so that the columns stay aligned
        last = max(actions.rindex(f'class="{name}"') for name in ("icon-link", "icon-slot") if f'class="{name}"' in actions)
        assert last < actions.index('role="switch"'), key


def test_every_page_ends_with_the_version():
    c, _ = _client(_settings(), history=FakeHistory())
    with c:
        for path in ("/cards", "/table", "/nodes", "/history", "/about", "/administration"):
            page = c.get(f"{path}?cluster=k3s").text
            footer = page[page.index('<footer class="page-footer">') : page.index("</footer>", page.index("page-footer"))]
            assert f"v{__version__}" in footer and 'href="about?cluster=k3s"' in footer, path


def test_about_page():
    c, _ = _client(_settings())
    with c:
        page = c.get("/about").text
    main = page.split("<main", 1)[1]
    assert "À propos" in main and f"v{__version__}" in main and "Apache-2.0" in main
    links = {a["href"]: a for tag, a, _ in _parse(main).elements if tag == "a"}
    repo = "https://github.com/Arcanexus/kube-power"
    for url in (
        repo,
        f"{repo}/wiki",
        f"{repo}/releases",
        f"{repo}/issues",
        f"{repo}/blob/main/LICENSE",
        f"{repo}/security/policy",
    ):
        assert links[url]["target"] == "_blank" and links[url]["rel"] == "noopener", url
    assert "https://arcanexus.github.io/kube-power/" in links
    assert "k3s, lab" in main and "4 applications" in main


def test_about_page_and_the_test_of_the_notifications(tmp_path, secret_dir, monkeypatch):
    c, _ = _client(_settings())
    with c:
        page = c.get("/about").text
        assert "Aucune cible" in page and "data-notify-test" not in page
        r = c.post("/api/notifications/test")
        assert r.status_code == 409 and r.json() == {"error": "no notification target in the configuration"}
    settings = _bob(secret_dir, monkeypatch)
    phone = NotificationTarget("phone", "ntfy", url="https://ntfy.test", topic="hidden-topic")
    chat = NotificationTarget("chat", "discord", url_file=str(tmp_path / "missing"))
    settings.notifications.targets = [phone, chat]
    c, _ = _client(settings)
    c.app.state.notifier.transport = httpx.MockTransport(lambda request: httpx.Response(200))
    with c:
        assert c.post("/api/notifications/test", auth=BOB).status_code == 403
        assert "phone" not in c.get("/about", auth=BOB).text.split("<main", 1)[1]
        admin = ("admin", "s3cret")
        assert "rien d&#39;envoyé" in c.get("/about", auth=admin).text
        first, second = c.post("/api/notifications/test", auth=admin).json()
        assert first == {"name": "phone", "type": "ntfy", "ok": True, "error": ""}
        assert not second["ok"] and "missing or empty" in second["error"]
        page = c.get("/about", auth=admin).text
        assert "dernier message envoyé" in page and "dernier message non envoyé" in page and "data-notify-test" in page
        assert "ntfy.test" not in page and "hidden-topic" not in page


def test_about_page_hides_invisible_clusters(secret_dir, monkeypatch):
    c, _ = _client(_bob(secret_dir, monkeypatch))
    with c:
        assert "k3s" not in c.get("/about", auth=BOB).text.split("<main", 1)[1]


def test_static_and_formats():
    c, _ = _client(_settings())
    with c:
        assert c.get("/static/icons.svg").status_code == 200
        assert c.get("/static/kube-power.js").status_code == 200
    assert i18n.mem(None) == "–" and i18n.cpu(None) == "–" and i18n.cpu(2.0) == "2 CPU"
    assert i18n.when("oops") == "oops"


NIGHT = ScheduleRule(name="night", action="stop", cron="0 23 * * MON-FRI", apps=["*"])
LAB = ScheduleRule(name="lab-morning", action="start", cron="*/5 7 * * *", clusters=["lab"], force=False, timezone="UTC")
PAUSED = ScheduleRule(name="first", action="stop", cron="0 20 * * FRI#1", categories=["none"], paused=True)


def _scheduled(*rules, **kw):
    settings = _settings(**kw)
    settings.schedules = SchedulesSettings(rules=list(rules))
    return settings


def test_schedules_page():
    c, _ = _client(_scheduled(NIGHT, LAB, PAUSED))
    with c:
        page = c.get("/schedules").text
        assert "Du lundi au vendredi à 23:00" in page and "Le premier vendredi du mois à 20:00" in page
        assert "Europe/Paris" in page and "*/5 7 * * *" in page and page.count("respecte ce qui a été fait à la main") == 1
        assert "en pause" in page and "aucune application pour l" in page
        assert "argocd <small>" not in page and "immich <small>k3s</small>" in page  # protected: never stopped
        agenda = page[page.index("data-agenda") : page.index('aria-labelledby="rules-title"')]
        assert agenda.count('class="run"') == 16 and agenda.count(" hidden>") == 8  # 8 of each rule that is not paused
        week = page[page.index('aria-labelledby="week-title"') : page.index("data-agenda")]
        assert "argocd" not in week and week.count("<article") == 3 and "off-time" in week
        assert page.count('data-kinds="paused"') == 1 and "Aucune règle ne correspond" in page
        k3s = c.get("/schedules?cluster=k3s").text
        assert 'data-rule="night"' in k3s and 'data-rule="lab-morning"' not in k3s and "web <small>" not in k3s
        assert 'href="schedules?cluster=k3s"' in k3s
        detail = c.get("/apps/k3s/immich").text
        assert "Prochaines actions planifiées" in detail and "extinction par la règle night" in detail
        assert "planifiées" not in c.get("/apps/k3s/argocd").text


@pytest.mark.parametrize(
    ("by", "force", "shown"), [("alex", True, True), ("alex", False, False), ("schedule:night", False, True)]
)
def test_detail_only_announces_a_start_that_will_happen(by, force, shown):
    sources = _sources()
    sources["k3s"].objects["Application"][0] = _app("immich", "immich", annotations={ann.STATE: "off", ann.BY: by})
    morning = ScheduleRule(name="morning", action="start", cron="0 7 * * *", apps=["immich"], force=force)
    c, _ = _client(_scheduled(morning), sources)
    with c:
        assert ("démarrage par la règle morning" in c.get("/apps/k3s/immich").text) is shown


def test_schedules_week_and_rules_of_many_apps():
    sources = _sources()
    sources["k3s"].objects["Application"] += [_app(f"app-{i}", "immich") for i in range(8)]
    rules = [
        ScheduleRule(name="stop", action="stop", cron="0 20 * * *", apps=["immich", "app-*"], timezone="UTC"),
        ScheduleRule(name="start", action="start", cron="0 8 * * *", apps=["immich"], timezone="UTC"),
        ScheduleRule(name="late", action="stop", cron="0 6 1 1 *", apps=["n8n"], timezone="UTC"),
    ]
    c, _ = _client(_scheduled(*rules), sources)
    with c:
        request = SimpleNamespace(app=c.app)
        now = datetime(2026, 12, 23, 12, tzinfo=UTC)
        plan = planning.view(request, ["k3s", "lab"], False, now)
        week = {a["name"]: a for a in plan["week"]}
        assert [b["start"] for b in week["immich"]["bars"]][:2] == ["2026-12-23T20:00:00Z", "2026-12-24T20:00:00Z"]
        assert week["immich"]["bars"][0] == {
            "left": 4.762,
            "width": 7.143,
            "start": "2026-12-23T20:00:00Z",
            "end": "2026-12-24T08:00:00Z",
        }
        assert week["app-1"]["bars"][0]["end"] == "" and len(week["app-1"]["bars"]) == 1
        assert week["n8n"]["bars"] == []
        assert plan["runs"][0]["at"] == "2026-12-23T20:00:00Z" and plan["counts"] == {"stop": 2, "start": 1, "paused": 0}
        assert "+ 3 autres" in c.get("/schedules").text


def test_schedules_periods():
    rules = [
        ScheduleRule(name="night", action="stop", cron="0 20 * * *", until="0 8 * * *", apps=["immich", "n8n"], timezone="UTC"),
        ScheduleRule(name="late", action="stop", cron="0 22 * * *", until="0 10 * * *", apps=["immich"], timezone="UTC"),
        ScheduleRule(name="weekend", action="stop", cron="0 20 * * FRI", until="0 8 * * MON", clusters=["lab"], timezone="UTC"),
        ScheduleRule(name="odd", action="stop", cron="0 20 1 * *", until="0 8 L * *", clusters=["lab"], timezone="UTC"),
    ]
    c, _ = _client(_scheduled(*rules))
    with c:
        plan = planning.view(SimpleNamespace(app=c.app), ["k3s", "lab"], False, datetime(2026, 12, 23, 12, tzinfo=UTC))
        week = {a["name"]: a for a in plan["week"]}
        assert (week["immich"]["bars"][0]["start"], week["immich"]["bars"][0]["end"]) == (
            "2026-12-23T20:00:00Z",
            "2026-12-24T10:00:00Z",
        )
        assert plan["counts"] == {"stop": 4, "start": 4, "paused": 0}
        end = next(r for r in plan["runs"] if r["at"] == "2026-12-24T08:00:00Z")
        assert (end["action"], end["held_by"]) == ("start", "late")
        assert ([a.name for a in end["apps"]], [a.name for a in end["left"]]) == (["n8n"], ["immich"])
        page = c.get("/schedules").text
        assert "Tous les jours à 20:00, jusqu&#39;à 08:00" in page and "jusqu&#39;au lundi à 08:00" in page
        assert "jusqu&#39;à 0 8 L * *" in page and "gardées par late" in page and "fin de night" in page
        night = c.get("/api/schedules").json()[0]
        assert night["until"] == "0 8 * * *" and len(night["next"]) == len(night["runs"]) == 3
        assert {r["action"] for r in night["runs"]} == {"stop", "start"}
        assert night["next"][0] in [r["at"] for r in night["runs"]]
        detail = c.get("/apps/k3s/immich").text
        # the end of the night does nothing: late still keeps the app off
        assert "démarrage par la règle late" in detail and "démarrage par la règle night" not in detail


def test_schedules_once_and_done():
    trip = ScheduleRule(name="trip", action="stop", at="2099-08-01 20:00", until="2099-08-15 08:00", apps=["immich"])
    past = ScheduleRule(name="past", action="stop", at="2020-12-24 20:00", until="2021-01-04 08:00", apps=["n8n"])
    c, _ = _client(_scheduled(trip, past))
    with c:
        coming, over = c.get("/api/schedules").json()
        assert (coming["at"], coming["until"], coming["done"]) == ("2099-08-01T18:00:00Z", "2099-08-15T06:00:00Z", False)
        assert coming["next"] == ["2099-08-01T18:00:00Z"] and [r["action"] for r in coming["runs"]] == ["stop", "start"]
        assert over["done"] and over["next"] == over["runs"] == [] and over["until"] == "2021-01-04T07:00:00Z"
        page = c.get("/schedules").text
        views, done = page.split('<details class="panel done">')
        assert 'data-rule="trip"' in views and "2099-08-15T06:00:00Z" in views and "une seule fois" in views
        assert "past" not in views and 'data-rule="past"' in done and "Terminées" in done and "2020-12-24T19:00:00Z" in done
    c, _ = _client(_scheduled(past))
    with c:
        page = c.get("/schedules").text
        assert 'data-rule="past"' in page and "Aucune règle" not in page and "data-plan-view" not in page


def test_week_does_not_announce_what_is_already_done():
    trip = ScheduleRule(name="trip", action="stop", at="2026-12-20 20:00", until="2099-01-20 08:00", apps=["immich"])
    c, _ = _client(_scheduled(trip))
    with c:  # immich is on: someone turned it on during the trip
        plan = planning.view(SimpleNamespace(app=c.app), ["k3s"], False, datetime(2026, 12, 23, 12, tzinfo=UTC))
        assert plan["week"][0]["next"] is None


def test_schedules_page_without_rule():
    c, _ = _client(_settings())
    with c:
        assert "Aucune règle de planification" in c.get("/schedules").text


def test_schedules_api_and_hidden_clusters(secret_dir, monkeypatch):
    c, _ = _client(_scheduled(NIGHT, LAB))
    with c:
        night, lab = c.get("/api/schedules").json()
        assert night["name"] == "night" and night["timezone"] == "Europe/Paris" and len(night["next"]) == 3
        assert {"cluster": "k3s", "name": "immich"} in night["apps"]
        assert lab["apps"] == [{"cluster": "lab", "name": "web"}] and not lab["force"] and night["force"] and not lab["paused"]
    settings = _bob(secret_dir, monkeypatch)
    settings.schedules = SchedulesSettings(rules=[NIGHT, LAB, PAUSED])
    c, _ = _client(settings)
    with c:
        rules = c.get("/api/schedules", auth=BOB).json()
        assert [r["name"] for r in rules] == ["night", "lab-morning"]  # not the one on nothing they see
        assert all(r["apps"] == [{"cluster": "lab", "name": "web"}] for r in rules)


def test_a_skipped_action_says_why():
    history = FakeHistory()
    history.entries.append(Entry("2026-12-21T23:30:00Z", "k3s", "n8n", "stop", "schedule:night", "skipped", 0.0, "1 job running"))
    c, _ = _client(_settings(), history=history)
    with c:
        page = c.get("/history").text
        assert "abandonnée" in page and "Raison : 1 job running" in page and "schedule:night" in page


@pytest.mark.parametrize(
    ("cron", "text"),
    [
        ("30 7,19 * * *", "Every day at 07:30 and 19:30"),
        ("0 8 * * 1,3,FRI", "Every Monday, Wednesday and Friday at 08:00"),
        ("0 8 * * 7", "Every Sunday at 08:00"),
        ("0 8 * * 5L", "The last Friday of the month at 08:00"),
        ("0 8 L * *", "The last day of the month at 08:00"),
        ("0 8 1,15 * *", "Day 1 and 15 of the month at 08:00"),
        ("*/5 8 * * *", ""),
        ("0 8 1 * MON", ""),
        ("0 8 1-5 * *", ""),
        ("0 8 * 6 *", ""),
        ("0 8 * * MON/2", ""),
        ("0 8 * * 1-5/2", ""),
    ],
)
def test_cron_in_words(cron, text):
    token = i18n.current.set("en")
    try:
        assert describe(cron) == text
        next(CronSim(cron, datetime.now(UTC)))
    finally:
        i18n.current.reset(token)
