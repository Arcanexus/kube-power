from html.parser import HTMLParser

from kube_power import annotations as ann
from kube_power.web import ui
from test_api import BOB, FakeHistory, _app, _bob, _client, _settings, _sources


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
        pages = [
            c.get(p).text for p in ("/cards", "/table", "/nodes", "/history", "/apps/k3s/immich", "/apps/k3s/immich/confirm")
        ]
    for page in pages:
        for tag, _attrs, parents in _parse(page).elements:
            if tag != "svg":
                continue
            holder = next(((t, a) for t, a in reversed(parents) if t in ("a", "button")), None)
            if holder is not None:
                assert holder[1].get("aria-label"), f"<{holder[0]}> with an icon has no aria-label: {holder[1]}"


def test_confirm_button_names_app():
    c, _ = _client(_settings(), _sources(job_running=True))
    with c:
        dialog = c.get("/apps/k3s/immich/confirm").text
        assert ">Éteindre immich<" in dialog and "Annuler" in dialog
        assert "Les données sont gardées" in dialog and "Deployment immich/immich" in dialog
        blocked = c.get("/apps/k3s/n8n/confirm").text
        assert "1 job running" in blocked
        (button,) = [a for tag, a, _ in _parse(blocked).elements if tag == "button" and "data-confirm" in a]
        assert "disabled" in button and button["title"] == "1 job running"
        assert c.get("/apps/k3s/nope/confirm").status_code == 404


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
        assert "node-1" in nodes and "k3s" in nodes and "chargé" not in nodes
        pod = cache.stores["k3s"].pods[0]
        pod["spec"] = {"nodeName": "node-1", "containers": [{"resources": {"requests": {"memory": "7Gi"}}}]}
        nodes = c.get("/nodes").text
        assert "chargé" in nodes and 'aria-label="immich : 7 Gio"' in nodes
        history = c.get("/history").text
        assert "alex" in history and "immich" in history
        detail = c.get("/apps/k3s/immich").text
        assert "Deployment immich/immich" in detail and "server-1" in detail
        assert 'aria-label="Ouvrir immich dans Argo CD"' in detail


def test_cards_and_table_have_a_search_and_a_state_filter():
    c, _ = _client(_settings())
    with c:
        for view in ("/cards", "/table"):
            page = c.get(view).text
            elements = _parse(page).elements
            (search,) = [a for tag, a, _ in elements if tag == "input" and a.get("data-filter") == "search"]
            assert search["type"] == "search" and search["aria-label"] == "Rechercher une application"
            (state,) = [a for tag, a, _ in elements if tag == "select" and a.get("data-filter") == "state"]
            assert state is not None
            assert '<option value="on">allumée</option>' in page and '<option value="off">éteinte</option>' in page
            # what the search looks in: name, cluster, category, namespaces
            (immich,) = [a for _, a, _ in elements if a.get("data-app") == "k3s/immich" and "data-search" in a]
            assert {"immich", "k3s"} <= set(immich["data-search"].split())


def test_table_actions_start_with_aligned_links():
    c, _ = _client(_settings())
    with c:
        page = c.get("/table").text
    for key in ("k3s/immich", "lab/web"):
        row = page[page.index(f'data-app="{key}"') :]
        actions = row[row.index('<td class="actions">') : row.index("</tr>")]
        slots = [a for _, a, _ in _parse(actions).elements if a.get("class") in ("icon-link", "icon-slot")]
        assert len(slots) == 2, key  # a missing link keeps its place, so that the columns stay aligned
        last = max(actions.rindex(f'class="{name}"') for name in ("icon-link", "icon-slot") if f'class="{name}"' in actions)
        assert last < actions.index('role="switch"'), key


def test_static_and_formats():
    c, _ = _client(_settings())
    with c:
        assert c.get("/static/icons.svg").status_code == 200
        assert c.get("/static/kube-power.js").status_code == 200
    assert ui.mem(2 * 1024**3) == "2 Gio" and ui.mem(512 * 1024**2) == "512 Mio" and ui.mem(None) == "–"
    assert ui.cpu(0.25) == "0,25 CPU" and ui.cpu(2.0) == "2 CPU" and ui.cpu(None) == "–"
