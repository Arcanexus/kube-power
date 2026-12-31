// kube-power product site: menu, screenshot tour, copy button, latest release (adapted from kube-tower's)
(function () {
  "use strict";

  // Phone menu
  var menu = document.querySelector(".menu");
  var links = document.getElementById("nav-links");
  menu.addEventListener("click", function () {
    var open = links.classList.toggle("open");
    menu.setAttribute("aria-expanded", String(open));
  });
  links.addEventListener("click", function (e) {
    if (e.target.closest("a")) { links.classList.remove("open"); menu.setAttribute("aria-expanded", "false"); }
  });

  // Screenshot tour
  var captions = {
    "cards": "Cards, the default view: the apps grouped by category, namespace or cluster, each with its switch, its reserved memory and CPU, its pods and its links to Argo CD and to the app; search as you type, filter by state. An app that is off has a red border and says what it frees.",
    "table": "Table: one row per app, sorted by reserved memory, every column sortable, a search as you type, filters by state, namespace and kind. On phones it becomes a list.",
    "nodes": "Nodes: one bar per node split into the memory each app really uses, a line for what is reserved, a CPU gauge per node, overloads marked, so you see which app to turn off to make room, and under them the apps that are off. Point at an app to see what each node gains without it, or where it would fit, node selectors, affinities and taints included.",
    "detail": "App details: state, links, requests, limits, current use (RSS memory) and 7-day peak, what goes to 0, its pods, its next scheduled actions and its last actions.",
    "confirm": "The stop is confirmed on the switch itself: a first click asks, a second one turns the app off. No window opens.",
    "schedules": "Schedules: the rules of the configuration in plain words, their next runs and the apps they act on.",
    "administration-logs": "Administration: the logs live, in colour, with a search and a level, next to the configuration in use, the clusters, the API keys and the MCP server. Read only, without any secret.",
    "dark": "A dark theme, chosen by your system or by you."
  };
  var img = document.getElementById("tour-img");
  var caption = document.getElementById("tour-caption");
  var tabs = document.querySelectorAll(".tabs [data-shot]");
  function show(tab) {
    var name = tab.getAttribute("data-shot");
    tabs.forEach(function (t) { t.setAttribute("aria-selected", String(t === tab)); });
    img.classList.add("fading");
    var next = new Image();
    next.onload = next.onerror = function () {
      img.src = next.src;
      img.width = (next.naturalWidth || 2560) / 2;
      img.height = (next.naturalHeight || 1800) / 2;
      img.classList.remove("fading");
    };
    next.src = "images/" + name + ".png";
    img.alt = captions[name];
    caption.textContent = captions[name];
  }
  tabs.forEach(function (t) { t.addEventListener("click", function () { show(t); }); });
  caption.textContent = captions.cards;
  img.alt = captions.cards;

  // Copy the quick start commands
  var copy = document.querySelector(".copy");
  copy.addEventListener("click", function () {
    var text = document.querySelector(".code pre").innerText;
    var label = copy.querySelector("span");
    navigator.clipboard.writeText(text).then(function () {
      label.textContent = "Copied";
      setTimeout(function () { label.textContent = "Copy"; }, 1800);
    });
  });

  // Latest release in the hero pill (all releases may be pre-releases: take the newest one)
  fetch("https://api.github.com/repos/Arcanexus/kube-power/releases?per_page=1")
    .then(function (r) { return r.ok ? r.json() : []; })
    .then(function (list) {
      if (!list.length) { return; }
      document.querySelector("[data-release-text]").textContent = list[0].tag_name + " is out · Apache-2.0";
      document.querySelector("[data-release]").href = list[0].html_url;
    })
    .catch(function () { /* keep the static text */ });
})();
