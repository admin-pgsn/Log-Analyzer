/* CDR Analysis workspace shell (shared by the D1, D2 and D3 frontends).
 * Static asset (public/cdr-workspace-shell.js + .css), loaded by each index.html - no dev-server injection, so it is part of
 * the production build and works under the Nginx CSP (script-src / style-src 'self': the Moss theme is a separate .css file).
 * Header (global search, shared case selector, profile), 12-section sidebar, breadcrumb + Back + section tabs.
 * The app is named by <meta name="cdr-app" content="d1|d2|d3">. Optional /cdr-workspace.config.json may set
 * {"origins": {"d1": "...", "d2": "...", "d3": "...", "session": "..."}}; without it the isolated-environment ports are used.
 * CDR-HOST: this copy is the HOST-APPLICATION variant. The bundles are served by the host app under the URL prefix BASE (/cdr-ui),
 * same origin, no ports, no /cdr-workspace.config.json. Session = GET /api/cdr/shell/session (cookie cdr_session, read-only; the
 * host owns case switching and sign-out: "Sign out" posts {type:"CDR_EXIT"} to the parent window). Every internal href is BASE + path;
 * route matching works on the pathname with BASE removed. To serve the apps at another prefix change BASE below (and Vite --base).
 * (Original text:) Identity: the shell asks the same-origin endpoint /__cdr_it/session. That endpoint exists ONLY in the DEV-ONLY integration
 * environment (integration/frontend/cdr-it-session.mjs); no real identity provider is integrated (platform session C-13 pending).
 * When it is absent the shell shows "Not signed in" and the apps keep working with their own authentication. Same-origin calls only;
 * no credential is ever shown or stored here. */
(function () {
  "use strict";
  /* CDR-HOST: URL prefix of the three bundles on the host origin (no trailing slash). Must equal the Vite --base used for the build. */
  var BASE = "/cdr-ui";
  var ORIGIN = { d1: BASE, d2: BASE, d3: BASE, session: BASE };
  /* CDR-HOST: the current pathname with BASE removed ("/cdr-ui/cases/X/map" -> "/cases/X/map"); all route regexes work on this. */
  function appPath() {
    var p = location.pathname;
    if (p === BASE || p.indexOf(BASE + "/") === 0) p = p.slice(BASE.length) || "/";
    return p;
  }
  var appMeta = document.querySelector('meta[name="cdr-app"]');
  var APP = appMeta ? appMeta.getAttribute("content") : "";
  /* CDR-HOST: the three former applications are one (meta "cdr"): the app of a page is worked out from its address, by the same rule as
     the host's page_owner (backend/app/api/cdr_ui.py) and the application's own owner.ts. d1 = import, d3 = location, d2 = the rest. */
  if (APP === "cdr") {
    var ap = appPath();
    APP = /^\/(upload|import|imports)(\/|$)/.test(ap) ? "d1" : /^\/(cases|towers)(\/|$)/.test(ap) ? "d3" : "d2";
  }
  var ICONS = {
    import: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="M17 8l-5-5-5 5"/><path d="M12 3v12"/>',
    search: '<circle cx="11" cy="11" r="8"/><path d="M21 21l-4.3-4.3"/>',
    graph: '<circle cx="5" cy="12" r="3"/><circle cx="19" cy="5" r="3"/><circle cx="19" cy="19" r="3"/><path d="M7.6 10.6l8.8-4.2M7.6 13.4l8.8 4.2"/>',
    frequency: '<path d="M3 3v18h18"/><path d="M8 17v-6M13 17V7M18 17v-9"/>',
    devices: '<rect x="7" y="2" width="10" height="20" rx="2"/><path d="M12 18h.01"/>',
    map: '<path d="M20 10c0 6-8 12-8 12S4 16 4 10a8 8 0 0 1 16 0z"/><circle cx="12" cy="10" r="3"/>',
    timeline: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    coloc: '<circle cx="9" cy="12" r="6"/><circle cx="15" cy="12" r="6"/>',
    anomaly: '<path d="M10.3 3.9L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>',
    audit: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="M9 12l2 2 4-4"/>',
    report: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h8"/>',
    back: '<path d="M19 12H5M12 19l-7-7 7-7"/>',
    menu: '<path d="M4 6h16M4 12h16M4 18h16"/>',
    out: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>'
  };
  function svg(name, size) {
    var s = size || 18;
    return '<svg width="' + s + '" height="' + s + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">' + (ICONS[name] || "") + "</svg>";
  }

  /* ---------------------------------------------------------------- workspace map: 11 sections -> existing pages */
  function sections(c) {
    var k = ORIGIN.d3 + "/cases/" + encodeURIComponent(c);
    var d3 = function (v) { return new RegExp("^/cases/[^/]+/" + v + "/?$"); };
    return [
      { id: "import", label: "Import & Evidence", icon: "import", subs: [
        /* New import = the wizard (upload, settings, mapping). While the wizard is past its first step only an exit link shows (focus).
           Import history also covers one import's details, progress and validation errors (Back is shown on those). */
        { label: "New import", href: ORIGIN.d1 + "/upload", app: "d1", re: /^\/upload|^\/import\/(settings|mapping)|\/remap$/, focus: /^\/import\/(settings|mapping)|\/remap$/, wizardRe: /^\/imports\/[^/]+\/progress\/?$/ },
        { label: "Import history", id: "history", href: ORIGIN.d1 + "/imports", app: "d1", re: /^\/imports(\/|$)/, detail: /^\/imports\/(?!latest)[^/]+/ },
        { label: "Evidence verification", href: k + "/evidence", app: "d3", re: d3("evidence") } ] },
      { id: "search", label: "Search & Analytics", icon: "search", subs: [
        { label: "Analytics dashboard", href: ORIGIN.d2 + "/", app: "d2", re: /^\/$/ },
        { label: "Advanced search", href: ORIGIN.d2 + "/search", app: "d2", re: /^\/search/ },
        { label: "Contacts", href: ORIGIN.d2 + "/contacts", app: "d2", re: /^\/(contacts|top-contacts|common-contacts)/ },
        { label: "Merge analysis", href: ORIGIN.d2 + "/merge", app: "d2", re: /^\/merge/ } ] },
      { id: "graph", label: "Call Graph", icon: "graph", subs: [{ label: "Call graph", href: ORIGIN.d2 + "/graph", app: "d2", re: /^\/graph/ }] },
      { id: "frequency", label: "Frequency & Behaviour", icon: "frequency", subs: [{ label: "Frequency & behaviour", href: ORIGIN.d2 + "/frequency", app: "d2", re: /^\/frequency/ }] },
      { id: "devices", label: "Devices & SIMs", icon: "devices", subs: [{ label: "Device associations", href: ORIGIN.d2 + "/devices", app: "d2", re: /^\/devices/ }] },
      { id: "map", label: "Map & Location", icon: "map", subs: [
        { label: "Tower map", href: k + "/map", app: "d3", re: d3("map") },
        { label: "Geographic search", href: k + "/geo-search", app: "d3", re: d3("geo-search") },
        { label: "Movement", href: k + "/movement", app: "d3", re: d3("movement") },
        { label: "Common towers", href: k + "/common-towers", app: "d3", re: d3("common-towers") },
        { label: "Tower master data", href: ORIGIN.d3 + "/towers", app: "d3", re: /^\/towers\/?$/ } ] },
      { id: "timeline", label: "Timeline", icon: "timeline", subs: [{ label: "Timeline", href: k + "/timeline", app: "d3", re: d3("timeline") }] },
      { id: "coloc", label: "Co-location", icon: "coloc", subs: [{ label: "Co-location", href: k + "/co-location", app: "d3", re: d3("co-location") }] },
      { id: "anomalies", label: "Anomalies", icon: "anomaly", subs: [
        { label: "Communication anomalies", href: ORIGIN.d2 + "/anomalies", app: "d2", re: /^\/anomalies/ },
        { label: "Location anomalies", href: k + "/anomalies", app: "d3", re: d3("anomalies") } ] },
      { id: "audit", label: "Audit & Custody", icon: "audit", subs: [
        { label: "Audit trail", href: k + "/audit", app: "d3", re: d3("audit") },
        { label: "Chain of custody", href: k + "/custody", app: "d3", re: d3("custody") } ] },
      { id: "reports", label: "Reports", icon: "report", subs: [
        { label: "Location reports", href: k + "/reports", app: "d3", re: d3("reports") },
        { label: "Analysis report", href: ORIGIN.d2 + "/report", app: "d2", re: /^\/report/ } ] }
    ];
  }
  /* The importer navigates to the progress page with router state { processError, ... } right after the wizard (and after a mapping
     retry); opening the same page from Import history carries no such state. react-router keeps that state in history.state.usr. */
  function fromWizard() {
    var st = window.history.state;
    return !!(st && st.usr && typeof st.usr === "object" && "processError" in st.usr);
  }
  function locate(list) {
    var path = appPath();
    // A sub-page with `wizardRe` belongs to it while the user is still in the flow that led there (e.g. the result of an import
    // just made stays under "New import"; the same page opened from history belongs to "Import history").
    for (var a = 0; a < list.length; a++)
      for (var b = 0; b < list[a].subs.length; b++) {
        var w = list[a].subs[b];
        if (w.app === APP && w.wizardRe && w.wizardRe.test(path) && fromWizard()) return { s: list[a], sub: w };
      }
    for (var i = 0; i < list.length; i++)
      for (var j = 0; j < list[i].subs.length; j++)
        if (list[i].subs[j].app === APP && list[i].subs[j].re.test(path)) return { s: list[i], sub: list[i].subs[j] };
    return null;
  }

  function el(tag, props, kids) {
    var e = document.createElement(tag);
    Object.keys(props || {}).forEach(function (k) { if (k === "html") e.innerHTML = props[k]; else if (k === "attrs") Object.keys(props[k]).forEach(function (a) { e.setAttribute(a, props[k][a]); }); else e[k] = props[k]; });
    (kids || []).forEach(function (c) { e.append(c); });
    return e;
  }

  var sessionProblem = "expired"; /* CDR-HOST: why there is no session: "expired" (HTTP 401) or "unavailable" (any other failure) */
  var head = el("header", { id: "cdr-ws-head" });
  var nav = el("nav", { id: "cdr-it-nav", attrs: { "aria-label": "Workspace" } });
  var ctx = el("div", { id: "cdr-ws-ctx" });

  function go(list, text, session) {
    var q = text.trim();
    if (!q) return;
    var low = q.toLowerCase();
    for (var i = 0; i < list.length; i++) {
      if (list[i].label.toLowerCase().indexOf(low) >= 0) { location.assign(list[i].subs[0].href); return; }
      for (var j = 0; j < list[i].subs.length; j++)
        if (list[i].subs[j].label.toLowerCase().indexOf(low) >= 0) { location.assign(list[i].subs[j].href); return; }
    }
    location.assign(ORIGIN.d2 + "/search?q=" + encodeURIComponent(q));
    void session;
  }

  function renderHead(session, list) {
    head.textContent = "";
    head.append(el("button", { className: "ib menu", html: svg("menu"), attrs: { "aria-label": "Toggle navigation" }, onclick: function () { document.body.classList.toggle("cdr-open"); } }));
    head.append(el("a", { className: "brand", href: session ? list[0].subs[0].href : ORIGIN.session + "/", html: "<i>CA</i><span>CDR Analysis</span>" }));
    if (!session) { /* CDR-HOST: no "Sign in" link - the session belongs to the host application */
      head.append(el("span", { className: "sp" }));
      return;
    }
    var input = el("input", { type: "search", placeholder: "Search a number, IMEI or a page", attrs: { "aria-label": "Global search", list: "cdr-ws-pages", autocomplete: "off" } });
    var dl = el("datalist", { id: "cdr-ws-pages" });
    list.forEach(function (s) { dl.append(el("option", { value: s.label })); });
    var form = el("form", { attrs: { role: "search" }, onsubmit: function (e) { e.preventDefault(); go(list, input.value, session); } });
    form.insertAdjacentHTML("beforeend", svg("search", 16));
    form.append(input, dl);
    head.append(form);
    /* CDR-HOST: read-only case label. The host application owns case switching (it re-mints the session and reloads this frame). */
    head.append(el("label", { className: "case" }, [el("span", { textContent: "Case" }), el("b", { className: "case-ro", textContent: session.case, attrs: { "aria-label": "Current case" } })]));
    head.append(el("span", { className: "sp" }));
    /* No user chip and no "DEV-ONLY" badge in the header (owner request 2026-11-17). Only the explicit sign-in mode keeps a Sign out button. */
    if (!session.auto) {
      head.append(el("div", { className: "me" }, [
        /* CDR-HOST: the shell runs inside an iframe of the host app; the host performs the sign-out. */
        el("button", { className: "ib", html: svg("out", 16) + "<span>Sign out</span>", onclick: function () { window.parent.postMessage({ type: "CDR_EXIT" }, window.location.origin); } })
      ]));
    }
  }

  function renderNav(session, list, here) {
    nav.textContent = "";
    if (!session) {
      /* CDR-HOST: no sign-in page here; the user returns to the host application's main menu. */
      nav.append(el("p", { className: "msg", textContent: sessionProblem === "unavailable" ? "CDR session unavailable \u2014 reopen CDR Analysis from the main menu" : "Session expired \u2014 reopen CDR Analysis from the main menu" }));
      return;
    }
    list.forEach(function (s) {
      var a = el("a", { href: s.subs[0].href, html: svg(s.icon) + "<span></span>", attrs: { "data-section": s.id } });
      a.querySelector("span").textContent = s.label;
      if (here && here.s === s) a.setAttribute("aria-current", "page");
      nav.append(a);
    });
  }

  function renderCtx(session, list, here) {
    ctx.textContent = "";
    if (!session) { ctx.style.display = "none"; return; }
    ctx.style.display = "";
    var home = list[0].subs[0];
    /* No breadcrumb and, since 2026-11-17, no Back button on top-level pages: the active menu item, the page heading and the tabs show where
       you are. Back appears only on detail pages (sub.detail); a wizard step (sub.focus) shows only an exit link and no tabs. */
    var path = appPath();
    var focus = !!(here && here.sub.focus && here.sub.focus.test(path));
    var detail = !here || !!(here.sub.detail && here.sub.detail.test(path));
    if (focus) {
      ctx.append(el("div", { className: "row" }, [el("a", { className: "exit", href: here.s.subs[0].href, textContent: "Exit wizard" })]));
      return;
    }
    if (detail) {
      var back = el("button", { className: "bk", type: "button", html: svg("back", 15) + "<span>Back</span>", onclick: function () {
        if (history.length > 1 && document.referrer && document.referrer.indexOf(location.hostname) >= 0) history.back(); else location.assign(home.href);
      } });
      ctx.append(el("div", { className: "row" }, [back]));
    }
    if (here && here.s.subs.length > 1) {
      var tabs = el("nav", { className: "tabs", attrs: { "aria-label": here.s.label + " pages" } });
      here.s.subs.forEach(function (s) {
        var a = el("a", { href: s.href, textContent: s.label });
        if (s === here.sub) a.setAttribute("aria-current", "page");
        if (s.id && badges[s.id]) a.append(el("span", { className: "tab-badge", textContent: String(badges[s.id].n), attrs: { title: badges[s.id].title } }));
        tabs.append(a);
      });
      ctx.append(tabs);
    } else ctx.append(el("div", { className: "notab" }));
  }

  /* Internal labels (data-set names, adapter / store identifiers, dev identities) are never shown to the investigator. */
  var RULES = [
    [/SYNTHETIC\s+SAMPLE-D3-v1\s*/g, ""],
    [/\(?\s*SAMPLE-D3-v1(-user-it-)?\s*\)?/g, ""],
    [/\b(dev1_db_view|shared_audit_query_api|dev1_custody_view|[a-z0-9_]*adapter[a-z0-9_]*)\b/gi, "case data"],
    [/\bdev-analyst\b/g, "Investigator"],
    [/\bfixture store\b/gi, "store"]
  ];
  var cleaning = false;
  function clean(root) {
    if (cleaning || !root) return;
    cleaning = true;
    try {
      var w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
      var n;
      while ((n = w.nextNode())) {
        var p = n.parentNode;
        if (!p || /^(SCRIPT|STYLE|TEXTAREA|INPUT)$/.test(p.nodeName) || (p.closest && p.closest("#cdr-ws-head,#cdr-it-nav,#cdr-ws-ctx"))) continue;
        var v = n.nodeValue, o = v;
        if (!/SAMPLE|adapter|dev1_|shared_audit|dev-analyst|fixture/i.test(v)) continue;
        RULES.forEach(function (r) { v = v.replace(r[0], r[1]); });
        if (v !== o) n.nodeValue = v.replace(/\s{2,}/g, " ");
      }
    } finally { cleaning = false; }
  }
  var pending = 0;
  function watch() {
    var root = document.getElementById("root") || document.body;
    new MutationObserver(function () {
      if (pending) return;
      pending = setTimeout(function () { pending = 0; clean(root); }, 60);
    }).observe(root, { childList: true, subtree: true, characterData: true });
    clean(root);
  }

  /* Global search hand-off: D2 Search page opens with the number already entered. */
  function applySearchParam() {
    if (APP !== "d2" || !/^\/search/.test(appPath())) return;
    var q = new URLSearchParams(location.search).get("q");
    if (!q) return;
    var tries = 0;
    var t = setInterval(function () {
      tries += 1;
      var lab = [].slice.call(document.querySelectorAll("label")).filter(function (l) { return l.textContent.trim().indexOf("Phone number") === 0; })[0];
      var input = lab && (lab.control || lab.querySelector("input"));
      if (input) {
        clearInterval(t);
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, q);
        input.dispatchEvent(new Event("input", { bubbles: true }));
        setTimeout(function () { if (input.form) input.form.requestSubmit(); }, 100);
        history.replaceState(null, "", location.pathname);
      } else if (tries > 50) clearInterval(t);
    }, 100);
  }

  /* Count badge on "Import history": imports of the selected case with rejected rows or a failure. Same-origin D1 API only (single-port
     gateway, or the D1 app itself); silently absent otherwise. */
  var badges = {};
  function loadBadges(session) {
    if (!session) return;
    /* CDR-HOST: D1 API through the host proxy (/api/cdr/proxy/d1/<p> -> D1 backend /<p>); same origin for every app. */
    fetch("/api/cdr/proxy/d1/imports?limit=200", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || !Array.isArray(d.items)) return;
        var n = d.items.filter(function (i) { return i.case_id === session.case && (i.rejected_rows > 0 || i.status === "failed"); }).length;
        badges.history = n > 0 ? { n: n, title: n + (n === 1 ? " import" : " imports") + " of this case with rejected rows or a failure" } : null;
        onRoute();
      })
      .catch(function () { /* the badge is optional */ });
  }

  var current = null;
  function render(session) {
    current = session;
    var list = session ? sections(session.case) : [];
    var here = session ? locate(list) : null;
    renderHead(session, list.length ? list : sections("-"));
    renderNav(session, list, here);
    renderCtx(session, list, here);
    if (here) document.title = here.sub.label + " - CDR Analysis";
  }

  /* The apps (D1, D2) are single-page apps: refresh the current-item marker, breadcrumb and tabs on every route change. */
  function onRoute() {
    if (!current) return;
    var list = sections(current.case);
    var here = locate(list);
    renderNav(current, list, here);
    renderCtx(current, list, here);
    if (here) document.title = here.sub.label + " - CDR Analysis";
  }
  ["pushState", "replaceState"].forEach(function (m) {
    var orig = history[m];
    history[m] = function () { var r = orig.apply(this, arguments); setTimeout(onRoute, 0); return r; };
  });
  window.addEventListener("popstate", function () { setTimeout(onRoute, 0); });

  function start() {
    if (!APP) return;
    document.body.classList.add("cdr-shell");
    document.body.prepend(ctx);
    document.body.append(head, nav);
    /* CDR-HOST: session from the host application (cookie cdr_session). 401 = expired; no config.json fetch, no sign-in. */
    fetch("/api/cdr/shell/session", { credentials: "same-origin" })
      .then(function (r) {
        if (r.ok) return r.json();
        sessionProblem = r.status === 401 ? "expired" : "unavailable";
        return null;
      })
      .then(function (s) {
        // D3 case comes from its URL: show it when it is one of the session's cases (display only; the host owns case switching).
        var m = appPath().match(/^\/cases\/([^/]+)/);
        if (s && m && m[1] !== s.case && Array.isArray(s.cases) && s.cases.indexOf(m[1]) >= 0) s.case = m[1];
        render(s);
      })
      .catch(function () { sessionProblem = "unavailable"; render(null); })
      .then(function () { watch(); applySearchParam(); loadBadges(current); });
  }
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
})();
