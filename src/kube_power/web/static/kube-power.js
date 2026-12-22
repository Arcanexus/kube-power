// kube-power: live states (SSE), counts refreshed every 30 s, switches, confirmation, detail panel, table sort and
// filters, theme and remembered view. No framework, no build step. Links are relative: the UI works under a sub-path.
(() => {
  "use strict";
  const STATE_WORDS = { on: "allumée", stopping: "extinction…", off: "éteinte", starting: "démarrage…", error: "erreur", interrupted: "interrompue" };
  const STATE_ICONS = { on: "ok", stopping: "loader", off: "power-off", starting: "loader", error: "error", interrupted: "warning" };
  const REFRESH = 30000;
  const VIEWS = ["cards", "table", "nodes"];
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const sprite = () => { const use = $("svg use"); return use ? use.getAttribute("href").split("#")[0] : "static/icons.svg"; };

  function store(key, value) { try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value); } catch (e) { return null; } }

  // --- theme (auto, light, dark) ------------------------------------------------------------------
  function cycleTheme() {
    const order = [undefined, "light", "dark"];
    const next = order[(order.indexOf(document.documentElement.dataset.theme) + 1) % order.length];
    if (next) { document.documentElement.dataset.theme = next; store("kp-theme", next); }
    else { delete document.documentElement.dataset.theme; try { localStorage.removeItem("kp-theme"); } catch (e) { /* private mode */ } }
  }

  // --- announcements and errors ------------------------------------------------------------------
  function announce(text) { const region = $("#announce"); if (region) { region.textContent = ""; setTimeout(() => { region.textContent = text; }, 50); } }
  let toastTimer;
  function toast(text) {
    const box = $("#toast"); if (!box) return;
    box.textContent = text; box.hidden = false; clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { box.hidden = true; }, 6000);
  }

  // --- in-place updates (never re-sorted while visible) ------------------------------------------
  function mem(value) {
    if (value === null || value === undefined) return "–";
    const fmt = (v, d) => v.toFixed(d).replace(/\.?0+$/, "").replace(".", ",") || "0";
    return value >= 1024 ** 3 ? fmt(value / 1024 ** 3, 1) + " Gio" : fmt(value / 1024 ** 2, 0) + " Mio";
  }
  function cpu(value) { return value === null || value === undefined ? "–" : (value.toFixed(2).replace(/\.?0+$/, "").replace(".", ",") || "0") + " CPU"; }

  function setState(element, app) {
    const state = app.state, name = app.app || app.name;
    element.dataset.state = state;
    $$("[data-state-label]", element).forEach((label) => {
      label.className = "state state-" + state;
      const use = $("use", label); if (use) use.setAttribute("href", sprite() + "#i-" + STATE_ICONS[state]);
      const word = $(".state-word", label); if (word) word.textContent = STATE_WORDS[state];
    });
    $$("[role=switch]", element).forEach((button) => {
      const on = state !== "off", verb = on ? "Éteindre" : "Allumer";
      button.setAttribute("aria-checked", String(on));
      button.dataset.action = on ? "stop" : "start";
      if (button.title !== "lecture seule") {
        button.setAttribute("aria-label", verb + " " + name);
        const busy = state === "stopping" || state === "starting";
        button.disabled = busy; button.title = busy ? "Une action est en cours" : verb + " " + name;
      }
    });
    applyFilters();
  }

  function setCounts(element, app) {
    const r = app.resources;
    const fields = { memRequest: mem(r.memRequest), cpuRequest: cpu(r.cpuRequest), pods: r.podsReady + "/" + r.podsExpected, jobsRunning: String(r.jobsRunning) };
    Object.entries(fields).forEach(([key, text]) => $$(`[data-field="${key}"]`, element).forEach((f) => { f.textContent = text; }));
    const jobs = $("[data-chip=jobs]", element); if (jobs) jobs.hidden = !r.jobsRunning;
  }

  function elementsOf(key) { return $$(`[data-app="${CSS.escape(key)}"]`).filter((e) => !e.classList.contains("block")); }

  async function refetch() {
    if (!$("[data-app]")) return;
    try {
      const response = await fetch("api/apps", { headers: { Accept: "application/json" } });
      if (!response.ok) return;
      for (const app of await response.json()) {
        for (const element of elementsOf(app.cluster + "/" + app.name)) {
          if (element.dataset.state !== app.state) setState(element, app);
          setCounts(element, app);
        }
      }
    } catch (e) { /* offline: the live indicator says so */ }
  }
  let refetchTimer;
  function refetchSoon() { clearTimeout(refetchTimer); refetchTimer = setTimeout(refetch, 1500); }

  // --- live events, reconnected with a backoff --------------------------------------------------
  function live(online) {
    const box = $("[data-live]"); if (!box) return;
    box.classList.toggle("offline", !online);
    $("[data-live-text]", box).textContent = online ? "en direct" : "reconnexion…";
  }
  function connect(delay = 1000) {
    if (!window.EventSource) return;
    const source = new EventSource("api/events");
    source.onopen = () => { live(true); delay = 1000; };
    source.addEventListener("state", (message) => {
      const event = JSON.parse(message.data), key = event.cluster + "/" + event.app;
      const elements = elementsOf(key);
      elements.forEach((element) => setState(element, event));
      if (elements.length) announce(event.app + " : " + STATE_WORDS[event.state] + (event.error ? " (" + event.error + ")" : ""));
      refetchSoon();
    });
    source.addEventListener("removed", () => refetchSoon());
    source.onerror = () => {
      live(false);
      if (source.readyState === EventSource.CLOSED) setTimeout(() => connect(Math.min(delay * 2, 30000)), delay);
    };
  }

  // --- actions ------------------------------------------------------------------------------------
  function keyOf(element) { const holder = element.closest("[data-app]"); return holder ? holder.dataset.app : ""; }
  function apiPath(key, action) { const [cluster, name] = key.split("/"); return `api/clusters/${encodeURIComponent(cluster)}/apps/${encodeURIComponent(name)}/${action}`; }

  async function act(key, action) {
    try {
      const response = await fetch(apiPath(key, action), { method: "POST", headers: { Accept: "application/json" } });
      const body = await response.json().catch(() => ({}));
      if (response.status === 202) { elementsOf(key).forEach((e) => setState(e, { name: key.split("/")[1], state: body.state })); return; }
      toast(body.error || body.detail || "Refusé (" + response.status + ")");
    } catch (e) { toast("kube-power est injoignable, réessayez."); }
  }

  async function confirmStop(key) {
    const dialog = $("#confirm"); const [cluster, name] = key.split("/");
    const response = await fetch(`apps/${encodeURIComponent(cluster)}/${encodeURIComponent(name)}/confirm`);
    if (!response.ok) { toast("Impossible de préparer l'extinction (" + response.status + ")"); return; }
    dialog.innerHTML = await response.text();
    dialog.showModal();
    const button = $("[data-confirm]", dialog);
    if (button && !button.disabled) button.focus();
  }

  // --- detail panel --------------------------------------------------------------------------------
  let opener = null;
  async function openDetail(key, from) {
    const drawer = $("#detail"); const [cluster, name] = key.split("/");
    const response = await fetch(`apps/${encodeURIComponent(cluster)}/${encodeURIComponent(name)}`);
    if (!response.ok) { toast("Détails indisponibles (" + response.status + ")"); return; }
    drawer.innerHTML = await response.text();
    drawer.hidden = false; opener = from;
    localTimes(drawer);
    const close = $("[data-close]", drawer); if (close) close.focus();
  }
  function closeDetail() { const drawer = $("#detail"); if (drawer.hidden) return; drawer.hidden = true; drawer.innerHTML = ""; if (opener) opener.focus(); }

  // --- table sort and filters ---------------------------------------------------------------------
  function sortTable(button) {
    const table = button.closest("table"), th = button.closest("th"), column = Number(button.dataset.sort);
    const descending = th.getAttribute("aria-sort") !== "descending";
    $$("th", table.tHead).forEach((h) => h.removeAttribute("aria-sort"));
    th.setAttribute("aria-sort", descending ? "descending" : "ascending");
    const numeric = button.hasAttribute("data-numeric");
    const value = (row) => { const cell = row.children[column]; const v = cell ? cell.dataset.sortValue || "" : ""; return numeric ? Number(v) : v.toLowerCase(); };
    const rows = $$("tbody tr[data-app]", table);
    rows.sort((a, b) => (value(a) > value(b) ? 1 : value(a) < value(b) ? -1 : 0) * (descending ? -1 : 1));
    rows.forEach((row) => table.tBodies[0].appendChild(row));
  }
  // Search and filters of the Cards and Table views, applied while typing and after each state change.
  const plain = (text) => text.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  function applyFilters() {
    const fields = $$("[data-filter]"); if (!fields.length) return;
    const filters = fields.map((f) => [f.dataset.filter, f.value.trim()]).filter(([, v]) => v);
    const matches = (app) => filters.every(([key, v]) => {
      if (key === "search") { const text = plain(app.dataset.search); return plain(v).split(/\s+/).every((word) => text.includes(word)); }
      return key === "namespaces" ? app.dataset.namespaces.split(" ").includes(v) : app.dataset[key] === v;
    });
    const apps = $$("main [data-search]");
    apps.forEach((app) => { app.hidden = !matches(app); });
    $$(".group").forEach((group) => {
      const shown = $$("[data-search]:not([hidden])", group).length;
      group.hidden = !shown; $("h2 small", group).textContent = shown;
    });
    const shown = apps.filter((app) => !app.hidden).length;
    const text = !filters.length ? "" : shown ? `${shown} sur ${apps.length}` : "Aucune application ne correspond.";
    const count = $("[data-filter-count]"); if (count.textContent !== text) count.textContent = text;
  }
  // The search and the state are kept in the tab, from one view or grouping to another.
  const KEPT_FILTERS = ["search", "state"];
  function saveFilters() {
    try { KEPT_FILTERS.forEach((key) => sessionStorage.setItem("kp-filter-" + key, $(`[data-filter=${key}]`).value)); } catch (e) { /* private mode */ }
  }
  function restoreFilters() {
    if (!$("[data-filter]")) return;
    try { KEPT_FILTERS.forEach((key) => { $(`[data-filter=${key}]`).value = sessionStorage.getItem("kp-filter-" + key) || ""; }); } catch (e) { /* private mode */ }
    applyFilters();
  }

  function localTimes(root = document) {
    $$("time[datetime]", root).forEach((t) => {
      const date = new Date(t.getAttribute("datetime"));
      if (!isNaN(date)) t.textContent = date.toLocaleString("fr-FR", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" });
    });
  }

  // --- wiring --------------------------------------------------------------------------------------
  document.addEventListener("click", (event) => {
    const target = event.target.closest("button, a");
    if (!target) return;
    if (target.matches("[data-theme-toggle]")) { cycleTheme(); return; }
    if (target.matches("[data-close]")) { closeDetail(); return; }
    if (target.matches("[data-detail]")) { openDetail(keyOf(target), target); return; }
    if (target.matches(".sort")) { sortTable(target); return; }
    if (target.matches("[data-confirm]")) { const dialog = $("#confirm"); const key = keyOf(target); dialog.close(); act(key, "stop"); return; }
    if (target.matches("button[data-action]") && !target.disabled) {
      const key = keyOf(target);
      if (target.dataset.action === "stop") confirmStop(key); else act(key, "start");
    }
  });
  document.addEventListener("change", (event) => {
    if (event.target.matches("[data-autosubmit]")) event.target.form.submit();
  });
  document.addEventListener("input", (event) => { if (event.target.matches("[data-filter]")) { saveFilters(); applyFilters(); } });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") closeDetail(); });

  document.addEventListener("DOMContentLoaded", () => {
    const view = document.body.dataset.view;
    if (VIEWS.includes(view)) store("kp-view", view);
    const remembered = store("kp-view");
    const home = $("[data-home]");
    if (home && VIEWS.includes(remembered)) home.setAttribute("href", remembered + location.search);
    localTimes();
    restoreFilters();
    if ($("[data-app]")) { connect(); setInterval(refetch, REFRESH); }
  });
})();
