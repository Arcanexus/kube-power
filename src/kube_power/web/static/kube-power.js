// kube-power: live states (SSE), counts refreshed every 30 s, switches and their confirmation, detail panel, table sort and
// filters, theme, language and remembered view. No framework, no build step. Links are relative: the UI works under a sub-path.
(() => {
  "use strict";
  const STATE_ICONS = { on: "ok", stopping: "loader", off: "power-off", starting: "loader", error: "error", interrupted: "warning" };
  const REFRESH = 30000;
  const VIEWS = ["cards", "table", "nodes"];
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const sprite = () => { const use = $("svg use"); return use ? use.getAttribute("href").split("#")[0] : "static/icons.svg"; };

  // The texts of the page's language (locales/*.json), with their {fields}.
  const LANG = document.documentElement.lang;
  const TEXTS = JSON.parse($("#texts").textContent);
  const t = (key, values = {}) => TEXTS[key].replace(/\{(\w+)\}/g, (_, name) => values[name]);
  const stateWord = (state) => TEXTS["state." + state] || state;

  function store(key, value) { try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value); } catch (e) { return null; } }

  // --- theme (auto, light, dark) ------------------------------------------------------------------
  function showTheme() {
    const theme = document.documentElement.dataset.theme || "auto";
    $$("[data-theme-choice]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.themeChoice === theme)));
  }
  function setTheme(theme) {
    if (theme !== "auto") { document.documentElement.dataset.theme = theme; store("kp-theme", theme); }
    else { delete document.documentElement.dataset.theme; try { localStorage.removeItem("kp-theme"); } catch (e) { /* private mode */ } }
    showTheme();
  }

  // --- language: a cookie read by the server; "auto" removes it, the browser's language is back ----
  function setLanguage(lang) {
    document.cookie = `kube_power_lang=${lang === "auto" ? "" : lang}; path=/; SameSite=Lax; max-age=${lang === "auto" ? 0 : 31536000}`;
    location.reload();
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
  const number = (v, d) => { const text = v.toFixed(d); return (text.includes(".") ? text.replace(/\.?0+$/, "") : text).replace(".", t("format.decimal")); };
  function mem(value) {
    if (value === null || value === undefined) return "–";
    return value >= 1024 ** 3 ? number(value / 1024 ** 3, 1) + " " + t("unit.gib") : number(value / 1024 ** 2, 0) + " " + t("unit.mib");
  }
  function cpu(value) { return value === null || value === undefined ? "–" : number(value, 2) + " CPU"; }

  // The line of a card that says who turned the app off and when, or the error.
  function setSub(element, app) {
    const sub = $("[data-sub]", element); if (!sub || app.by === undefined) return;
    sub.textContent = app.error || (app.by && app.state !== "on" ? t("app.by", { user: app.by }) : "");
    sub.title = app.error || "";
    if (!app.error && sub.textContent && app.at) {
      const time = document.createElement("time"); time.setAttribute("datetime", app.at);
      sub.append(", ", time); localTimes(sub);
    }
  }

  function setState(element, app) {
    const state = app.state, name = app.app || app.name;
    if (armed && element.contains(armed.button) && element.dataset.state !== state) disarm();
    element.dataset.state = state;
    $$("[data-state-label]", element).forEach((label) => {
      label.className = "state state-" + state;
      const use = $("use", label); if (use) use.setAttribute("href", sprite() + "#i-" + STATE_ICONS[state]);
      const word = $(".state-word", label); if (word) word.textContent = stateWord(state);
    });
    $$("[role=switch]", element).forEach((button) => {
      const on = state !== "off", label = on ? t("switch.stop", { app: name }) : t("switch.start", { app: name });
      button.setAttribute("aria-checked", String(on));
      button.dataset.action = on ? "stop" : "start";
      if (!button.hasAttribute("data-readonly")) {
        button.setAttribute("aria-label", label);
        const busy = state === "stopping" || state === "starting";
        button.disabled = busy; button.title = busy ? t("switch.busy") : label;
      }
    });
    setSub(element, app);
  }

  // The blocks of an app in the bars of the nodes: its state now, its size with the next refresh.
  function setBlock(block, app) {
    block.dataset.state = app.state;
    const locked = block.dataset.kind === "protected" && app.state === "on";
    $("use", block).setAttribute("href", sprite() + "#i-" + (locked ? "lock" : STATE_ICONS[app.state]));
    const label = t("nodes.block", { app: app.app || app.name, state: stateWord(app.state), mem: block.dataset.sizeText });
    block.setAttribute("aria-label", label);
  }
  function setStates(key, app) {
    const elements = elementsOf(key);
    elements.forEach((element) => setState(element, app));
    $$(`.block[data-app="${CSS.escape(key)}"]`).forEach((block) => setBlock(block, app));
    applyFilters();
    return elements.length > 0;
  }

  // What an app that is off takes back once on: used before the stop, else its 7-day peak, else reserved.
  function takes(r) {
    if (r.memUsedBefore) return [r.memUsedBefore, t("nodes.takes_used", { mem: mem(r.memUsedBefore) })];
    if (r.memPeak7d) return [r.memPeak7d, t("nodes.takes_peak", { mem: mem(r.memPeak7d) })];
    return [r.memRequest, t("nodes.takes_reserved", { mem: mem(r.memRequest) })];
  }

  function setCounts(element, app) {
    const r = app.resources;
    const fields = { memRequest: mem(r.memRequest), cpuRequest: cpu(r.cpuRequest), pods: r.podsReady + "/" + r.podsExpected, jobsRunning: String(r.jobsRunning),
      frees: t("app.frees", { mem: mem(r.memRequest), cpu: cpu(r.cpuRequest) }), freesMem: t("app.frees_mem", { mem: mem(r.memRequest) }) };
    Object.entries(fields).forEach(([key, text]) => $$(`[data-field="${key}"]`, element).forEach((f) => { f.textContent = text; }));
    const jobs = $("[data-chip=jobs]", element); if (jobs) jobs.hidden = !r.jobsRunning;
    const ghost = $(".ghost", element), [taken, takenText] = takes(r);
    if (ghost) {
      const largest = Number(ghost.closest("[data-largest]").dataset.largest);
      $("[data-field=takes]", element).textContent = takenText;
      ghost.style.width = (largest ? Math.min(taken / largest, 1) * 100 : 0) + "%";
    }
    if (element.dataset.memRequest !== undefined) { element.dataset.memRequest = r.memRequest || 0; element.dataset.memLimit = r.memLimit || 0; }
    if (element.dataset.mem !== undefined) element.dataset.mem = ghost ? taken : r.memRequest;
  }

  function elementsOf(key) { return $$(`[data-app="${CSS.escape(key)}"]`).filter((e) => !e.classList.contains("block")); }

  async function refetch() {
    if (!$("[data-app]")) return;
    try {
      const response = await fetch("api/apps", { headers: { Accept: "application/json" } });
      if (!response.ok) return;
      for (const app of await response.json()) {
        const key = app.cluster + "/" + app.name;
        for (const element of elementsOf(key)) {
          if (element.dataset.state !== app.state) setStates(key, app); else setSub(element, app);
          setCounts(element, app);
        }
      }
      if (document.body.dataset.view === "nodes") await refreshBars();
      applyFilters();
      previewAgain();
    } catch (e) { /* offline: the live indicator says so */ }
  }
  // The bars are drawn by the server: take them again from the page, and keep the focus where it was.
  async function refreshBars() {
    const response = await fetch(location.href, { headers: { Accept: "text/html" } });
    if (!response.ok) return;
    const fresh = $$(".node-list", new DOMParser().parseFromString(await response.text(), "text/html")), shown = $$(".node-list");
    if (fresh.length !== shown.length) return;
    shown.forEach((list, i) => {
      const focused = list.contains(document.activeElement) ? document.activeElement.dataset.app : "";
      list.innerHTML = fresh[i].innerHTML;
      const block = focused && $(`.block[data-app="${CSS.escape(focused)}"]`, list); if (block) block.focus();
    });
  }

  // --- nodes: pointing at an app (or reaching it with the keyboard) shows what turning it off or on changes --------
  let previewed = null, pointer = null, clearTimer;
  const PREVIEWABLE = ".block, .off-row, .gauge";
  function clearPreview() {
    clearTimeout(clearTimer);
    if (!previewed) return;
    previewed = null;
    $("#hover-card").hidden = true;
    $$(".ghost-here").forEach((ghost) => ghost.remove());
    $$(".node-list").forEach((list) => list.classList.remove("previewing"));
    $$(".block.hot").forEach((block) => block.classList.remove("hot"));
    $$(".node-free[data-preview]").forEach((free) => { delete free.dataset.preview; delete free.dataset.tone; });
  }
  function preview(element) {
    clearTimeout(clearTimer);
    if (previewed === element) return;
    clearPreview();
    previewed = element;
    if (element.matches(".off-row")) previewStart(element);
    else if (element.dataset.app) previewStop(element);
    else showCard(element, [element.dataset.tip]);
  }
  function setFree(node, text, tone) {
    const free = $(".node-free", node);
    free.dataset.preview = text; free.dataset.tone = tone;  // drawn over the free memory: nothing moves
  }
  // An app that is on: its blocks on every node, and what each node gets back without it.
  function previewStop(block) {
    const key = block.dataset.app, name = key.slice(key.indexOf("/") + 1);
    const blocks = $$(`.block[data-app="${CSS.escape(key)}"]`), row = elementsOf(key)[0];
    block.closest(".node-list").classList.add("previewing");
    blocks.forEach((b) => {
      const node = b.closest(".node").dataset;
      b.classList.add("hot");
      if (b.dataset.kind === "protected") return;
      const free = Math.max(Number(node.total) - Number(node.filled), 0) + Number(b.dataset.size);
      setFree(b.closest(".node"), t(node.real === "true" ? "nodes.preview_free" : "nodes.preview_unreserved", { mem: mem(free), app: name }), "ok");
    });
    const real = block.closest(".node").dataset.real === "true", total = blocks.reduce((sum, b) => sum + Number(b.dataset.size), 0);
    const lines = [name + " · " + stateWord(block.dataset.state), [t("nodes.preview_here", { node: $(".node-name strong", block.closest(".node")).textContent }), block.dataset.sizeText]];
    if (blocks.length > 1) lines.push([t("nodes.preview_total"), t(real ? "nodes.used" : "nodes.reserved", { mem: mem(total) })]);
    if (real && row) lines.push([t("nodes.preview_app_reserved"), mem(Number(row.dataset.memRequest))]);
    if (row) lines.push([t("nodes.card_limit"), Number(row.dataset.memLimit) ? mem(Number(row.dataset.memLimit)) : t("nodes.card_none")]);
    showCard(block, lines);
  }
  // An app that is off: what each node says of it (computed by the server, placement.py) and the memory it would take there.
  function previewStart(row) {
    const name = row.dataset.app.slice(row.dataset.app.indexOf("/") + 1), list = $(".node-list", row.closest(".cluster"));
    const placement = JSON.parse($(".placements", list).textContent)[name];
    if (!placement) return;  // it starts, or was just turned off: with the next refresh
    $$(".node", list).forEach((element) => {
      const node = element.dataset, there = placement.nodes[node.node], total = Number(node.total), filled = Number(node.filled);
      setFree(element, there.text, there.tone);
      if (!there.size) return;
      const ghost = document.createElement("span");
      ghost.className = "ghost-here"; ghost.dataset.tone = there.tone;
      ghost.style.left = Math.min(filled / total, 1) * 100 + "%";
      ghost.style.width = Math.max(Math.min(there.size / total, 1 - filled / total), 0) * 100 + "%";
      $(".bar", element).append(ghost);
    });
    showCard(row, [name + " · " + stateWord(row.dataset.state), ...placement.card], true);
  }
  // Above the block, or under it without room (`under`: the other way round, not to hide the nodes); `lines`: a title, then [label, value].
  function showCard(anchor, [title, ...lines], under = false) {
    const card = $("#hover-card"), heading = document.createElement("strong");
    heading.textContent = title;
    card.replaceChildren(heading, ...lines.flatMap((line) => line.map((text) => { const span = document.createElement("span"); span.textContent = text; return span; })));
    card.hidden = false;
    const at = anchor.getBoundingClientRect(), box = card.getBoundingClientRect(), width = document.documentElement.clientWidth;
    card.style.left = Math.max(8, Math.min(at.left + at.width / 2 - box.width / 2, width - box.width - 8)) + "px";
    const above = at.top - box.height - 8, below = at.bottom + 8, fits = below + box.height <= window.innerHeight;
    card.style.top = ((under ? !fits : above >= 64) ? above : below) + "px";
  }
  // The bars were drawn again under the pointer, or under the focus.
  function previewAgain() {
    if (!previewed) return;
    const under = pointer ? document.elementFromPoint(pointer.x, pointer.y) : document.activeElement;
    clearPreview();
    const element = under && under.closest(PREVIEWABLE); if (element) preview(element);
  }
  function wirePreview() {
    document.addEventListener("pointerover", (event) => {
      if (event.pointerType !== "mouse") return;
      pointer = { x: event.clientX, y: event.clientY };
      const element = event.target.closest(PREVIEWABLE);
      if (element) preview(element);
      else if (previewed) { clearTimeout(clearTimer); clearTimer = setTimeout(clearPreview, 80); }  // the gap between two blocks
    });
    document.addEventListener("pointermove", (event) => { if (event.pointerType === "mouse") pointer = { x: event.clientX, y: event.clientY }; });
    document.documentElement.addEventListener("pointerleave", clearPreview);
    document.addEventListener("focusin", (event) => {
      const element = event.target.closest(PREVIEWABLE);
      if (element && event.target.matches(":focus-visible")) { pointer = null; preview(element); }
    });
    document.addEventListener("focusout", (event) => { if (!pointer && event.target.closest(PREVIEWABLE)) clearPreview(); });
    window.addEventListener("scroll", () => { $("#hover-card").hidden = true; }, { passive: true });
    document.addEventListener("click", clearPreview);
  }

  let refetchTimer;
  function refetchSoon() { clearTimeout(refetchTimer); refetchTimer = setTimeout(refetch, 1500); }

  // --- live events, reconnected with a backoff --------------------------------------------------
  function live(online) {
    const box = $("[data-live]"); if (!box) return;
    box.classList.toggle("offline", !online);
    $("[data-live-text]", box).textContent = online ? t("js.live") : t("js.reconnecting");
  }
  function connect(delay = 1000) {
    if (!window.EventSource) return;
    const source = new EventSource("api/events");
    source.onopen = () => { live(true); delay = 1000; };
    source.addEventListener("state", (message) => {
      const event = JSON.parse(message.data), key = event.cluster + "/" + event.app;
      if (setStates(key, event)) announce(t("js.announce", { app: event.app, state: stateWord(event.state) }) + (event.error ? " (" + event.error + ")" : ""));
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
      if (response.status === 202) { setStates(key, { name: key.split("/")[1], state: body.state }); return; }
      toast(body.error || body.detail || t("js.refused", { status: response.status }));
    } catch (e) { toast(t("js.unreachable")); }
  }

  // One message to every notification target, and what each one answered in its line.
  async function testNotifications(button) {
    button.disabled = true;
    try {
      const response = await fetch("api/notifications/test", { method: "POST", headers: { Accept: "application/json" } });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) { toast(body.error || body.detail || t("js.refused", { status: response.status })); return; }
      for (const result of body) {
        const line = $(`[data-target="${CSS.escape(result.name)}"]`), text = result.ok ? t("js.notify_sent") : t("js.notify_failed", { error: result.error });
        if (!line) continue;
        line.textContent = text;
        const time = $("time", line.parentElement); if (time) time.remove();
      }
      const failed = body.filter((result) => !result.ok).length;
      toast(failed ? t("js.notify_some", { n: failed }) : t("js.notify_all"));
    } catch (e) { toast(t("js.unreachable")); } finally { button.disabled = false; }
  }

  // A stop is confirmed on its switch: the first click arms it, the second one stops the app. It is disarmed after a
  // while, by Escape, by a click elsewhere, when the focus leaves it or when the state changes.
  const ARMED = 6000, DOUBLE_CLICK = 400;
  let armed = null;
  function arm(button) {
    disarm();
    const app = keyOf(button).split("/")[1];
    armed = { button, at: performance.now(), label: button.getAttribute("aria-label"), title: button.title, timer: setTimeout(disarm, ARMED) };
    button.dataset.armed = "";
    const data = "losesData" in button.dataset ? "_data" : "";
    const label = t(`switch.confirm_app${data}`, { app });
    button.setAttribute("aria-label", label); button.title = label;
    announce(t(`switch.confirm_say${data}`, { app }));
  }
  function disarm() {
    if (!armed) return;
    const { button, label, title, timer } = armed; armed = null; clearTimeout(timer);
    delete button.dataset.armed; button.setAttribute("aria-label", label); button.title = title;
  }
  function pressStop(button) {
    if (!armed || armed.button !== button) { arm(button); return; }
    if (performance.now() - armed.at < DOUBLE_CLICK) return;  // a double click is not a confirmation
    disarm(); act(keyOf(button), "stop");
  }

  // --- detail panel --------------------------------------------------------------------------------
  let opener = null;
  async function openDetail(key, from) {
    const drawer = $("#detail"); const [cluster, name] = key.split("/");
    const response = await fetch(`apps/${encodeURIComponent(cluster)}/${encodeURIComponent(name)}`);
    if (!response.ok) { toast(t("js.detail_failed", { status: response.status })); return; }
    drawer.innerHTML = await response.text();
    drawer.hidden = false; opener = from;
    localTimes(drawer);
    const close = $("[data-close]", drawer); if (close) close.focus();
  }
  function closeDetail() { disarm(); const drawer = $("#detail"); if (drawer.hidden) return; drawer.hidden = true; drawer.innerHTML = ""; if (opener) opener.focus(); }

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
  // Search and filters of the three views, applied while typing and after each state change.
  const plain = (text) => text.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  function applyFilters() {
    const fields = $$("[data-filter]"); if (!fields.length) return;
    const filters = fields.map((f) => [f.dataset.filter, f.value.trim()]).filter(([, v]) => v);
    const matches = (app) => filters.every(([key, v]) => {
      if (key === "search") { const text = plain(app.dataset.search); return plain(v).split(/\s+/).every((word) => text.includes(word)); }
      if (key === "state") return (app.dataset.state === "off") === (v === "off");
      return key === "namespaces" ? app.dataset.namespaces.split(" ").includes(v) : app.dataset[key] === v;
    });
    const apps = $$("main [data-search]");
    apps.forEach((app) => { app.hidden = !matches(app); });
    $$(".group").forEach((group) => {
      const shown = $$("[data-search]:not([hidden])", group).length;
      group.hidden = !shown; $("h2 small", group).textContent = shown;
    });
    $$(".block[data-app]").forEach((block) => {
      const row = $(`.off-row[data-app="${CSS.escape(block.dataset.app)}"]`);
      block.classList.toggle("dim", Boolean(row && row.hidden));
    });
    showTotals(apps);
    const shown = apps.filter((app) => !app.hidden).length;
    const text = !filters.length ? "" : shown ? t("js.count", { shown, total: apps.length }) : t("js.no_match");
    const count = $("[data-filter-count]"); if (count.textContent !== text) count.textContent = text;
  }
  function showTotals(apps) {
    const off = apps.filter((app) => app.dataset.state === "off"), state = $("[data-filter=state]").value;
    Object.entries({ all: apps.length, on: apps.length - off.length, off: off.length }).forEach(([key, n]) => { $(`[data-count=${key}]`).textContent = n; });
    const freed = $("[data-freed]"); freed.hidden = !off.length;
    freed.textContent = t("filter.freed", { mem: mem(off.reduce((sum, app) => sum + Number(app.dataset.mem), 0)) });
    $$("[data-state-choice]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.stateChoice === state)));
  }
  // The search and the state are kept in the tab, from one view or grouping to another.
  const KEPT_FILTERS = ["search", "state"];
  function saveFilters() {
    try { KEPT_FILTERS.forEach((key) => sessionStorage.setItem("kp-filter-" + key, $(`[data-filter=${key}]`).value)); } catch (e) { /* private mode */ }
  }
  function restoreFilters() {
    if (!$("[data-filter]")) return;
    try { KEPT_FILTERS.forEach((key) => { $(`[data-filter=${key}]`).value = sessionStorage.getItem("kp-filter-" + key) || ""; }); } catch (e) { /* private mode */ }
    const state = $("[data-filter=state]"); if (!["on", "off"].includes(state.value)) state.value = "";
    applyFilters();
  }

  function localTimes(root = document) {
    const locale = navigator.language.startsWith(LANG) ? navigator.language : LANG;
    $$("time[datetime]", root).forEach((time) => {
      const date = new Date(time.getAttribute("datetime"));
      if (isNaN(date)) return;
      const two = (n) => String(n).padStart(2, "0");
      time.textContent = time.dataset.show === "short" ? two(date.getHours()) + (date.getMinutes() ? ":" + two(date.getMinutes()) : "") : date.toLocaleString(locale, TIMES[time.dataset.show] || TIMES.full);
    });
  }
  const TIMES = {
    full: { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" },
    day: { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" },
    date: { weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" },
    hour: { hour: "2-digit", minute: "2-digit" },
    log: { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" },
  };

  // --- schedules: three views of the same rules, the same filters --------------------------------------
  const PLAN_VIEWS = ["week", "agenda", "table"];
  const DAY = 86400000;
  function planView(view) {
    $("[data-plan]").dataset.plan = view;
    $$("[data-plan-view]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.planView === view)));
  }
  function planDay(date, short) {  // "Today, Wednesday 23 December", or "Today" and "Fri 25" over the week
    const days = Math.round((new Date(date).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / DAY);
    const near = days < 2 ? new Intl.RelativeTimeFormat(LANG, { numeric: "auto" }).format(days, "day") : "";
    const name = date.toLocaleDateString(LANG, short ? { weekday: "short", day: "numeric" } : { weekday: "long", day: "numeric", month: "long" });
    const text = near ? (short ? near : near + ", " + name) : name;
    return text[0].toUpperCase() + text.slice(1);
  }
  function planFilter() {
    const words = plain($("[data-plan-search]").value.trim()).split(/\s+/), kind = $("[data-plan-kind][aria-pressed=true]").dataset.planKind;
    const matches = (item) => { const text = plain(item.dataset.text); return words.every((w) => text.includes(w)) && (!kind || item.dataset.kinds.split(" ").includes(kind)); };
    $$("[data-plan-item]").forEach((item) => { item.hidden = !matches(item); });
    $("[data-plan-none]").hidden = Boolean($(".rule[data-plan-item]:not([hidden])"));
    const agenda = $("[data-agenda]"); let last = "";
    $$(".day", agenda).forEach((day) => day.remove());
    $$(".run:not([hidden])", agenda).forEach((run, i) => {
      if (i >= Number(agenda.dataset.max)) { run.hidden = true; return; }
      const day = planDay(new Date(run.dataset.at));
      if (day !== last) { const title = document.createElement("h3"); title.className = "day"; title.textContent = last = day; run.before(title); }
    });
  }
  function wirePlan() {
    const plan = $("[data-plan]"); if (!plan) return;
    const start = new Date(plan.dataset.now), relative = new Intl.RelativeTimeFormat(LANG, { numeric: "always", style: "short" });
    $$("[data-rel]", plan).forEach((e) => {
      const minutes = Math.max(1, Math.round((new Date(e.dataset.rel) - Date.now()) / 60000));
      e.textContent = minutes < 60 ? relative.format(minutes, "minute") : minutes < 36 * 60 ? relative.format(Math.round(minutes / 60), "hour") : relative.format(Math.round(minutes / 1440), "day");
    });
    // the days of the browser's time zone: a line at each midnight, and its name above
    const days = [[0, start]];
    for (let i = 1; i <= 7; i++) { const day = new Date(start); day.setHours(0, 0, 0, 0); day.setDate(day.getDate() + i); const left = (day - start) / (7 * DAY) * 100; if (left < 100) days.push([left, day]); }
    days.forEach(([left, day], i) => {
      const next = days[i + 1] ? days[i + 1][0] : 100;
      const name = document.createElement("span"); name.style.left = left + "%"; name.style.width = next - left + "%"; name.textContent = next - left > 8 ? planDay(day, true) : "";
      $("[data-days]").append(name);
      if (i) $$("[data-ticks]").forEach((track) => { const tick = document.createElement("li"); tick.className = "tick"; tick.setAttribute("role", "presentation"); tick.style.left = left + "%"; track.prepend(tick); });
    });
    $$(".off-time", plan).forEach((bar) => { bar.title = $(".off-long", bar).textContent; });
    const kept = store("kp-plan-view"); if (PLAN_VIEWS.includes(kept)) planView(kept);
    planFilter();
  }

  // --- logs: the new lines every 2 seconds, the search and the level on the lines already there ----------
  const LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"];
  function filterLogs(lines = $$(".log")) {
    const words = $("[data-log-search]").value.toLowerCase().split(/\s+/).filter(Boolean), lowest = LEVELS.indexOf($("[data-log-level]").value);
    lines.forEach((line) => {
      const text = line.textContent.toLowerCase();
      line.hidden = LEVELS.indexOf(line.dataset.level) < lowest || !words.every((w) => text.includes(w));
    });
    $("[data-log-none]").hidden = $$(".log").some((line) => !line.hidden);
  }
  function wireLogs() {
    const box = $("[data-logs]"); if (!box) return;
    const end = () => { box.scrollTop = box.scrollHeight; }, pause = $("[data-log-pause]");
    const paused = () => pause.getAttribute("aria-pressed") === "true";
    let last = 0, reading = false;
    const seen = () => { const line = box.lastElementChild; if (line) last = Number(line.dataset.seq); };
    async function more() {
      if (reading || document.hidden || paused()) return;
      reading = true;
      try {
        const response = await fetch(`api/logs/lines?after=${last}`, { headers: { Accept: "text/html" } });
        live(response.ok);
        if (!response.ok || paused()) return;
        const follow = box.scrollHeight - box.scrollTop - box.clientHeight < 40, holder = document.createElement("div");
        holder.innerHTML = await response.text();
        const lines = Array.from(holder.children); if (!lines.length) return;
        localTimes(holder);
        box.append(...lines); seen();
        while (box.children.length > Number(box.dataset.kept)) box.firstElementChild.remove();
        filterLogs(lines);
        if (follow) end();
      } catch (e) { live(false); } finally { reading = false; }
    }
    pause.addEventListener("click", () => { pause.setAttribute("aria-pressed", String(!paused())); if (!paused()) more(); });
    $("[data-log-search]").addEventListener("input", () => { filterLogs(); end(); });
    $("[data-log-level]").addEventListener("change", () => { filterLogs(); end(); });
    seen(); filterLogs(); end();
    setInterval(more, 2000);
  }

  // --- wiring --------------------------------------------------------------------------------------
  document.addEventListener("click", (event) => {
    const target = event.target.closest("button, a");
    if (armed && target !== armed.button) disarm();
    if (!target) return;
    if (target.matches("[data-notify-test]")) { testNotifications(target); return; }
    if (target.matches("[data-theme-choice]")) { setTheme(target.dataset.themeChoice); return; }
    if (target.matches("[data-lang-choice]")) { setLanguage(target.dataset.langChoice); return; }
    if (target.matches("[data-state-choice]")) { $("[data-filter=state]").value = target.dataset.stateChoice; saveFilters(); applyFilters(); return; }
    if (target.matches("[data-plan-view]")) { store("kp-plan-view", target.dataset.planView); planView(target.dataset.planView); return; }
    if (target.matches("[data-plan-kind]")) { $$("[data-plan-kind]").forEach((b) => b.setAttribute("aria-pressed", String(b === target))); planFilter(); return; }
    if (target.matches("[data-close]")) { closeDetail(); return; }
    if (target.matches("[data-detail]")) { openDetail(keyOf(target), target); return; }
    if (target.matches(".sort")) { sortTable(target); return; }
    if (target.matches("button[data-action]") && !target.disabled) {
      const key = keyOf(target);
      // a stop to resume was already confirmed
      if (target.matches("[role=switch]") && target.dataset.action === "stop") pressStop(target); else act(key, target.dataset.action);
    }
  });
  document.addEventListener("change", (event) => {
    if (event.target.matches("[data-autosubmit]")) event.target.form.submit();
  });
  document.addEventListener("input", (event) => { if (event.target.matches("[data-filter]")) { saveFilters(); applyFilters(); } else if (event.target.matches("[data-plan-search]")) planFilter(); });
  document.addEventListener("keydown", (event) => { if (event.key !== "Escape") return; clearPreview(); if (armed) disarm(); else closeDetail(); });
  document.addEventListener("focusout", (event) => { if (armed && event.target === armed.button) disarm(); });

  document.addEventListener("DOMContentLoaded", () => {
    const view = document.body.dataset.view;
    if (VIEWS.includes(view)) store("kp-view", view);
    const remembered = store("kp-view");
    const home = $("[data-home]");
    if (home && VIEWS.includes(remembered)) home.setAttribute("href", remembered + location.search);
    showTheme();
    localTimes();
    restoreFilters();
    if (view === "nodes") wirePreview();
    wirePlan();
    wireLogs();
    if ($("[data-app]")) { connect(); setInterval(refetch, REFRESH); }
  });
})();
