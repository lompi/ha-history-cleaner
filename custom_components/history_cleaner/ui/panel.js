const requestedVersion = new URL(import.meta.url).searchParams.get("v");
const panelVersion =
  requestedVersion && /^[a-zA-Z0-9.+_-]+$/.test(requestedVersion)
    ? requestedVersion
    : "dev";
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const sources = ["states", "stats", "influx"];

const fold = (value) =>
  value
    .toLowerCase()
    .replaceAll("ł", "l")
    .normalize("NFD")
    .replace(/\p{M}/gu, "");
const uniqueCount = (ops) => new Set(ops.map((o) => o.entity)).size;

class HistoryCleanerPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.selected = new Map();
    this.page = 0;
    this.mode = "delete";
    this.onPop = () => {
      this.closeMenu();
      if (!this.el("work").inert) {
        this.restore();
        this.matchDates();
      }
    };
    this.onMove = () => {
      this.hideTip();
      const open = this.root.querySelector(".actions [popover]:popover-open");
      if (open) this.positionMenu(open.previousElementSibling, open);
    };
    this.filters = {
      search: "",
      status: "all",
      source: "any",
      domain: "",
      sort: "suggested",
      only: false,
    };
    this.data = {};
    this.root = this.shadowRoot;
  }
  set hass(value) {
    this.ha = value;
    if (!this.started && this.isConnected) this.ready = this.init();
  }
  connectedCallback() {
    if (this.ha && !this.started) this.ready = this.init();
  }
  disconnectedCallback() {
    this.loadGeneration = null;
    this.hideTip();
    this.helpEvents?.abort();
    this.unsubscribe?.then((stop) => stop()).catch(() => {});
    this.unsubscribe = null;
    this.ha?.connection?.removeEventListener?.("ready", this.onReady);
    clearTimeout(this.timer);
    clearInterval(this.clock);
    this.headerObserver?.disconnect();
    window.removeEventListener("popstate", this.onPop);
    window.removeEventListener("resize", this.onMove);
    this.removeEventListener("scroll", this.onMove);
    this.callToken = null;
    this.started = false;
  }
  loadFilters() {
    this.filters = {
      search: "",
      status: "all",
      source: "any",
      domain: "",
      sort: "suggested",
      only: false,
      age: "",
      date: "",
      size: "50",
      chosen: false,
      group: "",
    };
    try {
      const saved = JSON.parse(
        localStorage.getItem(this.storage + "-" + this.mode),
      );
      Object.assign(this.filters, saved, { chosen: false });
    } catch {}
  }
  saveFilters() {
    try {
      localStorage.setItem(
        this.storage + "-" + this.mode,
        JSON.stringify(this.filters),
      );
    } catch {}
  }
  get withDB() {
    return this.data.availability
      ? this.data.availability === "ready"
      : !!this.data.database;
  }
  get sources() {
    return this.withDB ? sources : ["states", "stats"];
  }
  get diagnostics() {
    const d = this.data;
    return (
      this.withDB &&
      d.database &&
      (!d.write_verified || d.status?.influx !== "ok" || d.indexes === "mixed")
    );
  }
  sanitize() {
    if (this.withDB) return;
    if (this.mode === "combine") {
      this.mode = "delete";
      this.selected.clear();
      this.loadFilters();
    }
    const f = this.filters;
    if (f.source === "influx") f.source = "any";
    if (["candidate", "checkPair"].includes(f.group)) f.group = "";
    if (f.exact) {
      f.exact = "";
      f.search = "";
    }
    f.only = false;
    if (f.sort === "suggested") f.sort = "oldest";
    for (const [id, value] of this.selected) {
      const keep = Array.isArray(value)
        ? value.filter((k) => this.sources.includes(k))
        : [];
      if (keep.length) this.selected.set(id, keep);
      else this.selected.delete(id);
    }
    if (!this.selected.size) f.chosen = false;
  }
  relative(value) {
    const age = Math.max(0, Date.now() - Date.parse(value));
    if (!Number.isFinite(age)) return "";
    const [unit, ms] =
      age >= 86400000
        ? ["day", 86400000]
        : age >= 3600000
          ? ["hour", 3600000]
          : age >= 60000
            ? ["minute", 60000]
            : ["second", 1000];
    return this.relativeFormat.format(-Math.floor(age / ms), unit);
  }
  updateClock() {
    for (const node of this.root.querySelectorAll("time[data-age]")) {
      node.textContent = this.relative(node.dateTime);
      const stale = Date.now() - Date.parse(node.dateTime) >= 86400000;
      if (node.nextElementSibling) node.nextElementSibling.hidden = !stale;
    }
  }
  info(key, label) {
    return `<button type="button" class="info" data-tip="${key}" aria-label="${esc(this.t("help") + " · " + this.t(label))}">i</button>`;
  }
  guidance() {
    const t = (k) => this.t(k);
    const list = (items) =>
      items
        .map(([label, topic]) => `<dt>${label}</dt><dd>${t(topic)}</dd>`)
        .join("");
    const group = (title, items) =>
      `<details><summary>${t(title)}</summary><dl>${list(items)}</dl></details>`;
    const types = this.sources.map((k) => [t(k), "tip_" + k]);
    const categories = [
      "absent",
      "disabled",
      "recent",
      ...(this.withDB ? ["candidate", "checkPair"] : []),
    ];
    return `<div class="guideHead"><h2 id="guideTitle">${t("welcomeTitle")}</h2><button id="closeHelp" aria-label="${t("closeHelp")}">×</button></div>
      <p>${t("welcomeBody")}</p><p>${t("howTo")}</p>
      ${group("guideSources", types)}
      ${group("categories", [...categories.map((k) => [t(this.words["group_" + k] ? "group_" + k : k), "tip_" + k]), [t("guideFilters"), "tip_filters"], [t("hideJobs"), "tip_hideJobs"]])}
      ${group("legend", [
        ["☐", "tip_available"],
        ["☑", "tip_approved"],
        ["—", "tip_missing"],
        ["🔒", "tip_blocked"],
        ["◷", "tip_queued"],
        ["?", "tip_unknown"],
      ])}
      ${group("delete", [
        [t("ok"), "tip_ok"],
        [t("limit"), "tip_limit"],
        [t("guideEnergy"), "tip_energy"],
        [t("ignore"), "tip_ignore"],
        [t("noWait"), "tip_noWait"],
      ])}
      ${this.withDB ? `<details><summary>${t("combine")}</summary><p>${t("guideMerge")}</p></details>` : ""}`;
  }
  hideTip() {
    clearTimeout(this.tipDelay);
    const tip = this.el("tip");
    if (tip?.matches(":popover-open")) tip.hidePopover();
    this.tipAnchor?.removeAttribute("aria-describedby");
    this.tipAnchor = null;
  }
  showTip(anchor) {
    this.hideTip();
    if (!anchor.isConnected || !anchor.dataset.tip) return;
    const tip = this.el("tip");
    tip.textContent = this.t(anchor.dataset.tip);
    this.tipAnchor = anchor;
    anchor.setAttribute("aria-describedby", "tip");
    tip.showPopover();
    const r = anchor.getBoundingClientRect(),
      width = document.documentElement.clientWidth;
    const height = window.visualViewport?.height || innerHeight;
    const x = Math.min(
      width - tip.offsetWidth - 10,
      Math.max(10, r.left + (r.width - tip.offsetWidth) / 2),
    );
    const top =
      r.bottom + 8 + tip.offsetHeight <= height - 10
        ? r.bottom + 8
        : r.top - tip.offsetHeight - 8;
    tip.style.left = x + "px";
    tip.style.top = Math.max(8, top) + "px";
  }
  installHelp() {
    const root = this.root,
      dialog = this.el("guide");
    const welcomeKey = this.storage + "-welcome";
    try {
      this.el("welcome").hidden = localStorage.getItem(welcomeKey) === "1";
    } catch {}
    this.el("gotIt").onclick = () => {
      this.el("welcome").hidden = true;
      try {
        localStorage.setItem(welcomeKey, "1");
      } catch {}
    };
    this.el("help").onclick = () => {
      this.hideTip();
      this.closeMenu();
      dialog.innerHTML = this.guidance();
      this.el("closeHelp").onclick = () => dialog.close();
      dialog.showModal();
    };
    const handlers = {
      pointerover: (e) => {
        if (e.pointerType !== "mouse") return;
        const b = e.target.closest("[data-tip]");
        if (!b || b.contains(e.relatedTarget)) return;
        clearTimeout(this.tipDelay);
        this.tipDelay = setTimeout(() => this.showTip(b), 350);
      },
      pointerout: (e) => {
        const b = e.target.closest("[data-tip]");
        if (e.pointerType === "mouse" && b && !b.contains(e.relatedTarget))
          this.hideTip();
      },
      keydown: (e) => {
        if (e.key === "Escape") this.hideTip();
      },
      focusin: (e) => {
        if (e.target.dataset.tip && e.target.matches(":focus-visible"))
          this.showTip(e.target);
      },
      focusout: (e) => {
        if (e.target === this.tipAnchor) this.hideTip();
      },
      click: (e) => {
        const b = e.target.closest("[data-tip]");
        if (b?.matches(".info,.symbol,.helpTarget,.connection"))
          this.showTip(b);
        else this.hideTip();
      },
    };
    this.helpEvents = new AbortController();
    for (const [name, fn] of Object.entries(handlers))
      root.addEventListener(name, fn, { signal: this.helpEvents.signal });
  }
  unavailable(button, key) {
    const wrapper = button.parentElement;
    if (button.disabled) {
      wrapper.dataset.tip = key;
      wrapper.tabIndex = 0;
      wrapper.setAttribute(
        "aria-label",
        button.textContent + " · " + this.t(key),
      );
    } else {
      delete wrapper.dataset.tip;
      wrapper.removeAttribute("tabindex");
      wrapper.removeAttribute("aria-label");
    }
  }
  feedback(data, intent) {
    const box = this.el("feedback");
    box.innerHTML = "";
    if (data.error) {
      const changed =
        data.results?.length || !["scan", "plan"].includes(intent);
      box.innerHTML = `<section class="notice error"><strong>${this.t("couldNotFinish")}</strong>
        <p>${this.t(data.error)}</p><small>${this.t(changed ? "verifyResult" : "noDelete")}</small></section>`;
    } else if (data.interrupted || data.queue_read_failed) {
      box.innerHTML = `<section class="notice warn">${this.t(data.interrupted ? "interrupted" : "connection")}</section>`;
    }
    if (data.indexes === "mixed" && data.error !== "mixed_indexes")
      box.insertAdjacentHTML(
        "beforeend",
        `<p class="caution">${this.t("mixed_indexes")}</p>`,
      );
  }
  health() {
    const d = this.data;
    const bad = Object.entries(d.status || {}).filter(
      ([, v]) => !["ok", "off", "preview", "unsupported", "choose"].includes(v),
    );
    this.partial = bad.length > 0;
    this.el("settings").hidden = [
      "absent",
      "skipped",
      "waiting",
      "unsupported",
    ].includes(d.availability);
    const status = d.status || {};
    const read = ["states", "stats"].filter((k) => status[k] === "ok").length;
    const haState =
      read === 2
        ? "ok"
        : read
          ? "partialRead"
          : status.states || status.stats
            ? "failedRead"
            : "idle";
    const source = (label, state) => {
      const tone =
        state === "ok"
          ? "good"
          : state === "failedRead"
            ? "bad"
            : state === "idle" || state === "off"
              ? "neutral"
              : "warn";
      const tip = state === "ok" ? ' tabindex="0" data-tip="tip_ok"' : "";
      return `<span class="sourceStatus"><b>${this.t(label)}</b><span class="connection ${tone}"${tip}>${this.t(state)}</span></span>`;
    };
    const dbState = bad.some(([k]) => k === "influx")
      ? "failedRead"
      : status.influx || "idle";
    if (this.el("guide").open) this.el("guide").close();
    this.el("guide").replaceChildren();
    this.el("status").innerHTML =
      source("databaseHA", haState) +
      (this.withDB ? source("influx", dbState) : "");
    this.el("scanTime").innerHTML =
      d.scan && d.cutoff
        ? `${this.t("scanned")} <time data-age datetime="${esc(d.cutoff)}" title="${new Date(d.cutoff).toLocaleString(this.locale)}"></time><span class="stale" hidden> · ${this.t("refreshHint")}</span>`
        : "";
    this.updateClock();
    const info = {
      setup: "dbSetup",
      unavailable: "dbOffline",
      unsupported: "dbVersion",
    }[d.availability];
    if (info)
      this.el("status").insertAdjacentHTML(
        "beforeend",
        `<span class="connection warn">${this.t(info)}</span>`,
      );
    if (this.diagnostics) {
      const label =
        d.status.influx === "preview"
          ? "preview"
          : d.status.influx !== "ok"
            ? "connection"
            : d.indexes === "mixed"
              ? "needsRepair"
              : d.write_verified
                ? "verified"
                : d.delete_blocked
                  ? "previous"
                  : !d.indexes || d.indexes === "unknown"
                    ? "noStats"
                    : "uniform";
      this.el("status").insertAdjacentHTML(
        "beforeend",
        `<button id="health" class="${d.delete_blocked ? "warning" : ""}">${esc(d.database)} · ${this.t(label)} ▾</button>`,
      );
      this.el("health").onclick = () => {
        const box = this.el("repair").querySelector("details");
        box.open = true;
        box.scrollIntoView({ block: "center" });
      };
    }
    if (this.partial && d.scan) {
      const details = bad
        .map(([k, reason]) => `<p><b>${this.t(k)}</b> · ${this.t(reason)}</p>`)
        .join("");
      this.el("feedback").insertAdjacentHTML(
        "beforeend",
        `<section class="notice warn"><details><summary>${this.t("partial")} ${bad.map(([k]) => this.t(k)).join(", ")}</summary>${details}</details><button id="retryRead">${this.t("retryRead")}</button></section>`,
      );
      this.el("retryRead").onclick = () =>
        this.call("retry_sources", { scan: d.scan });
    }
  }
  summary() {
    const groups =
      this.mode === "combine"
        ? ["allPairs", "candidate", "checkPair"]
        : [
            "allPairs",
            "absent",
            "disabled",
            "recent",
            ...(this.withDB ? ["candidate", "checkPair"] : []),
          ];
    return `<div class="summary">${groups.map((k) => `<button data-group="${k}" data-tip="tip_${k}">${this.t(this.words["group_" + k] ? "group_" + k : k)} <b></b></button>`).join("")}</div>`;
  }
  updateCounts(rows) {
    const active = this.filters.group || "allPairs";
    for (const button of this.root.querySelectorAll("[data-group]")) {
      const key = button.dataset.group;
      const count =
        key === "allPairs"
          ? rows.length
          : rows.reduce((n, [, r]) => n + Number(!!this.inGroup(key, r)), 0);
      button.querySelector("b").textContent = count;
      button.setAttribute("aria-pressed", String(key === active));
      button.hidden =
        !count && key !== active && ["candidate", "checkPair"].includes(key);
      button.disabled = !count && key !== active && key !== "allPairs";
    }
  }
  inGroup(k, r) {
    if (k === "allPairs") return true;
    if (k === "recent") return r.recent;
    if (k === "candidate") return r.suggestions.length > 0;
    if (k === "checkPair") return !!r.checks?.length;
    return !k || r.kind === k;
  }
  dates(r) {
    const dates = Object.entries(r.times || {}).filter(([, t]) =>
      Number.isFinite(t),
    );
    if (!dates.length) return "";
    return `<details class="dates"><summary>${this.t("sourceDates")}</summary>${dates
      .map(
        ([k, t]) =>
          `<small><b>${this.t(k)}</b> · ${new Date(t).toLocaleString(this.locale)}</small>`,
      )
      .join("")}</details>`;
  }
  difference(old, next) {
    let a = 0,
      b = 0;
    const min = Math.min(old.length, next.length);
    while (a < min && old[a] === next[a]) a++;
    while (b < min - a && old[old.length - 1 - b] === next[next.length - 1 - b])
      b++;
    const render = (v) => esc(v).replaceAll("_", "_<wbr>");
    const middle = next.slice(a, next.length - b);
    return (
      render(next.slice(0, a)) +
      (middle ? `<mark>${render(middle)}</mark>` : "") +
      render(next.slice(next.length - b))
    );
  }
  lastCell(r) {
    const stamp = r.last;
    if (!Number.isFinite(stamp)) return "—";
    const days = Math.floor((Date.parse(this.data.cutoff) - stamp) / 86400000);
    const desc = Object.entries(r.times)
      .map(
        ([k, t]) => this.t(k) + " · " + new Date(t).toLocaleString(this.locale),
      )
      .join("\n");
    return `<time title="${esc(desc)}">${new Date(stamp).toLocaleDateString(this.locale)}</time>
      <small>${this.relativeFormat.format(-days, "day")}</small>
      ${r.recent ? `<small class="caution">${this.t("recent")}</small>` : ""}`;
  }
  confirmRepair(btn) {
    const dialog = this.el("repairDialog");
    const db = this.data.database;
    dialog.innerHTML = `<h2 id="riskTitle">⚠ ${this.t("warningTitle")}</h2>
      <strong>InfluxDB · ${esc(db)}</strong><p>${this.t("warningBody")}</p>
      <p><strong>${this.t("warningBackup")}</strong></p>
      <div><button autofocus id="cancelRisk">${this.t("riskCancel")}</button>
      <button id="acceptRisk" class="danger">${this.t("riskAccept")}</button></div>`;
    this.el("cancelRisk").onclick = () => dialog.close();
    this.el("acceptRisk").onclick = () => {
      dialog.close();
      if (btn.isConnected && this.data.database === db)
        this.script("naprawa", btn);
    };
    dialog.showModal();
  }
  async script(mode, btn) {
    try {
      let response;
      for (const lang of new Set([
        this.locale,
        this.locale.split("-")[0],
        "en",
      ])) {
        const suffix = lang === "en" ? "" : "-" + lang;
        response = await fetch(
          new URL(
            "./influxdb-" + mode + suffix + ".txt?v=" + panelVersion,
            import.meta.url,
          ),
        );
        if (response.ok || response.status !== 404) break;
      }
      if (!response.ok) throw Error();
      const raw = await response.text();
      if (
        !raw.startsWith("bash /dev/fd/3") ||
        !raw.trimEnd().endsWith("KONIEC_SKRYPTU_INFLUXDB")
      )
        throw Error();
      const db = this.data.database;
      if (!/^[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(db)) throw Error();
      const text = raw
        .replace(/^db=homeassistant$/m, "db=" + db)
        .replace("[homeassistant]", "[" + db + "]")
        .replace("input:-homeassistant", "input:-" + db);
      try {
        await navigator.clipboard.writeText(text);
        btn.textContent = this.t("copiedText");
      } catch {
        const area = this.el("scriptText");
        area.hidden = false;
        area.value = text;
        area.focus();
        area.select();
        btn.textContent = this.t("manualCopy");
      }
    } catch {
      btn.textContent = this.t("connection");
    }
  }
  remember(push = false, review = null) {
    if (!this.isConnected || location.pathname !== this.path) return;
    const url = new URL(location.href);
    url.searchParams.set("view", this.mode);
    const hc = {
      user: this.ha.user.id,
      mode: this.mode,
      filters: this.filters,
      page: this.page,
      scroll: push ? 0 : this.scrollTop,
      scan: this.data.scan,
      selected: [...this.selected],
      review,
    };
    history[push ? "pushState" : "replaceState"](
      { ...history.state, hc },
      "",
      url,
    );
  }
  restore() {
    if (location.pathname !== this.path) return;
    const h = history.state?.hc;
    const tab = new URL(location.href).searchParams.get("view");
    this.mode = ["combine", "ignored", "jobs"].includes(tab) ? tab : "delete";
    this.loadFilters();
    this.page = 0;
    this.selected.clear();
    const same = h?.user === this.ha.user.id && h.mode === this.mode;
    if (same) {
      this.filters = { ...this.filters, ...h.filters };
      this.page = h.page;
      if (h.scan && h.scan === this.data.scan)
        this.selected = new Map(
          h.selected.filter(
            ([id]) => this.data.rows[id] && !this.data.ignored.includes(id),
          ),
        );
    }
    this.sanitize();
    if (!this.selected.size) this.filters.chosen = false;
    if (same && h.review && h.review === this.data.plan?.id && !this.intent)
      this.review();
    else this.list();
    if (this.el("work").hidden) this.restoreScroll = same ? h.scroll : 0;
    else this.scrollTop = same ? h.scroll : 0;
  }
  openMenu(button) {
    const menu = button.nextElementSibling;
    if (menu.matches(":popover-open")) {
      menu.hidePopover();
      return;
    }
    menu.showPopover();
    this.positionMenu(button, menu);
  }
  positionMenu(button, menu) {
    menu.style.maxHeight = "";
    const rect = button.getBoundingClientRect();
    const viewport = window.visualViewport;
    const width = viewport?.width || innerWidth,
      height = viewport?.height || innerHeight;
    if (rect.top < 0 || rect.bottom > height) {
      menu.hidePopover();
      return;
    }
    const above = rect.top,
      below = height - rect.bottom;
    const up = below < menu.offsetHeight + 12 && above > below;
    menu.style.maxHeight = Math.max(50, (up ? above : below) - 12) + "px";
    menu.style.left =
      Math.max(6, Math.min(width - 6, rect.right) - menu.offsetWidth) + "px";
    menu.style.top =
      Math.max(6, up ? rect.top - menu.offsetHeight - 5 : rect.bottom + 5) +
      "px";
    button.setAttribute("aria-expanded", "true");
    menu.ontoggle = () => {
      if (!menu.matches(":popover-open"))
        button.setAttribute("aria-expanded", "false");
    };
  }
  closeMenu() {
    this.root.querySelector(".actions [popover]:popover-open")?.hidePopover();
  }
  repair() {
    const d = this.data;
    const title = this.t("repairHeading");
    const host = d.addon ? "Home Assistant · InfluxDB v1" : "InfluxDB 1.x";
    const scripts = d.addon && /^[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(d.database);
    this.el("repair").innerHTML = `<details><summary>${title}</summary><section>
      <strong>${host} · ${esc(d.database)}</strong>
      <p>${this.t(d.indexes === "mixed" ? "needsRepair" : !d.indexes || d.indexes === "unknown" ? "noStats" : "uniform")}</p>
      ${`<p>${this.t("indexHint")}</p>`}
      ${
        scripts
          ? `<ol><li>${this.t("terminalHint")}
      <p><a href="/hassio/ingress/a0d7b954_ssh" target="_blank" rel="noopener">Advanced SSH &amp; Web Terminal</a></p><p><button data-script="diagnostyka">${this.t("terminalCopy")}</button></p></li>
      <li>${this.t("backupBefore")}
      <p><a href="/config/backup" target="_blank" rel="noopener">${this.t("backups")}</a></p></li>
      <li>${this.t("stopHint")}
      <p><button data-script="naprawa">${this.t("repairCopy")}</button></p></li></ol>
      <textarea id="scriptText" readonly hidden></textarea>`
          : `<p>${this.t("manualRepair")}</p>`
      }
      <a href="https://docs.influxdata.com/influxdb/v1/tools/influx_inspect/#buildtsi" target="_blank" rel="noopener">InfluxDB · buildtsi</a>
      ${d.scan ? `<p><button id="recheck">${this.t("recheckInflux")}</button></p>` : ""}</section></details>`;
    if (this.el("recheck"))
      this.el("recheck").onclick = () => this.call("recheck", { scan: d.scan });
    for (const btn of this.root.querySelectorAll("[data-script]"))
      btn.onclick = () =>
        btn.dataset.script === "naprawa"
          ? this.confirmRepair(btn)
          : this.script(btn.dataset.script, btn);
  }
  t(key) {
    if (key === "reused" && !this.withDB) key = "reuseOnly";
    if (
      key === "noWaitHelp" &&
      !this.data.plan?.ops.some((o) => o.source === "influx")
    )
      return this.t("noWaitLocal");
    return this.words[key] ?? this.words.connection;
  }
  el(id) {
    return this.root.getElementById(id);
  }
  async init() {
    this.started = true;
    const generation = (this.loadGeneration = Symbol());
    const locale = (this.ha.language || "en").toLowerCase();
    this.locale = /^[a-z]{2,3}(-[a-z0-9]{2,8})*$/.test(locale) ? locale : "en";
    const names = [...new Set(["en", this.locale.split("-")[0], this.locale])];
    const bundles = await Promise.all(
      names.map(async (name) => {
        try {
          const path = new URL(
            "./translations/" +
              name +
              ".json?v=" +
              encodeURIComponent(panelVersion),
            import.meta.url,
          );
          const response = await fetch(path);
          if (response.ok) return await response.json();
        } catch {
          /* Missing regional dictionaries use the base language. */
        }
        return {};
      }),
    );
    if (generation !== this.loadGeneration || !this.isConnected) return;
    if (!bundles[0].title) {
      this.root.textContent =
        "History Cleaner — failed to load translations. Reload the page.";
      return;
    }
    this.words = Object.create(null);
    for (const dict of bundles)
      for (const [key, value] of Object.entries(dict)) {
        if (typeof value === "string" && value.trim())
          this.words[key] = esc(value);
      }
    this.path = location.pathname;
    this.initial = true;
    window.addEventListener("popstate", this.onPop);
    window.addEventListener("resize", this.onMove);
    this.addEventListener("scroll", this.onMove);

    this.relativeFormat = new Intl.RelativeTimeFormat(this.locale, {
      numeric: "auto",
    });
    this.clock = setInterval(() => this.updateClock(), 60000);
    this.storage = "history-cleaner-07-" + this.ha.user.id;
    this.loadFilters();
    this.root.innerHTML = `<link rel="stylesheet" href="/history_cleaner_files/style.css?v=${panelVersion}">
      <header><button id="menu" aria-label="${this.t("menu")}"><ha-icon icon="mdi:menu"></ha-icon></button>
      <h1>${this.t("title")}</h1><small id="scanTime"></small><button id="help" aria-label="${this.t("help")}" title="${this.t("help")}">?</button><button id="settings" title="${this.t("settings")}" aria-label="${this.t("settings")}"><ha-icon icon="mdi:cog-outline"></ha-icon></button>
      <button id="scan" class="primary">${this.t("scan")}</button></header>
      <dialog id="repairDialog" role="alertdialog" aria-labelledby="riskTitle"></dialog><dialog id="guide" aria-labelledby="guideTitle"></dialog><div id="tip" popover="manual" role="tooltip"></div>
      <main><aside id="welcome" hidden><div><strong>${this.t("welcomeTitle")}</strong><p>${this.t("welcomeBody")}</p></div><button id="gotIt">${this.t("gotIt")}</button></aside>
      <div id="status"></div><div id="feedback" role="status"></div><div id="work"></div><div id="repair"></div><small class="version">History Cleaner · v${esc(panelVersion.replace(".build-", " · "))}</small></main>`;
    this.installHelp();
    this.headerObserver = new ResizeObserver(([entry]) =>
      this.style.setProperty("--top", entry.target.offsetHeight + "px"),
    );
    this.headerObserver.observe(this.root.querySelector("header"));
    this.el("settings").hidden = true;
    this.el("menu").onclick = () =>
      this.dispatchEvent(
        new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true }),
      );
    this.el("settings").onclick = () => this.settings();
    this.el("scan").onclick = () => this.call("scan");
    this.onReady = () => this.call("state");
    this.ha.connection?.addEventListener?.("ready", this.onReady);
    this.unsubscribe = this.ha.connection?.subscribeEvents(
      () => this.call("state"),
      "history_cleaner_sources_changed",
    );
    this.call("state");
  }
  matchDates() {
    if (
      this.mode === "combine" &&
      ["ok", "preview"].includes(this.data.status?.influx) &&
      this.data.needs_match &&
      this.data.scan &&
      !this.data.plan &&
      !this.data.error
    )
      return this.call("match", { scan: this.data.scan });
  }
  duration(seconds = 0) {
    const h = Math.floor(seconds / 3600),
      m = Math.floor(seconds / 60) % 60,
      s = seconds % 60;
    return [
      h && h + " " + this.t("hourShort"),
      m && m + " min",
      s || (!h && !m) ? s + " s" : "",
    ]
      .filter(Boolean)
      .join(" ");
  }
  needsRefresh(version) {
    if (!version) return false;
    const key = "history-cleaner-refresh";
    try {
      if (version === panelVersion) {
        sessionStorage.removeItem(key);
        return false;
      }
      if (sessionStorage.getItem(key) !== version) {
        sessionStorage.setItem(key, version);
        this.reloadPanel();
      }
    } catch {} // Storage may be disabled. Never reload repeatedly.
    return true;
  }
  reloadPanel() {
    window.location.reload();
  }
  progressTitle(p) {
    const step =
      p.steps > 1
        ? `${this.t("stepLabel")} ${p.step} ${this.t("ofSteps")} ${p.steps}`
        : "";
    const source =
      p.source === "influx"
        ? "InfluxDB"
        : p.source
          ? this.t("databaseHA") + " — " + this.t(p.source)
          : "";
    const label =
      p.stage === p.source && p.source
        ? this.t("deletingHistory")
        : this.t(p.stage || "busy");
    return [step, source, label].filter(Boolean).join(" · ");
  }
  async call(action, body = {}) {
    clearTimeout(this.timer);
    if (action === "plan") {
      this.returnScroll = this.scrollTop;
      this.remember();
    }
    if (action === "apply" || action === "dismiss") this.remember(false, null);
    if (action !== "state") this.intent = action;
    this.hideTip();
    this.closeMenu();
    const token = (this.callToken = Symbol());
    if (action !== "state") {
      this.scrollTop = 0;
      this.el("feedback").textContent = this.t("processing");
    }
    for (const id of ["work", "repair"]) {
      this.el(id).hidden = true;
      this.el(id).inert = true;
    }
    this.el("status").inert = true;
    this.el("scan").disabled = this.el("settings").disabled = true;
    try {
      const data = await this.ha.callWS({
        type: "history_cleaner/command",
        action,
        body: { ...body, brief: true },
      });
      if (!this.isConnected || token !== this.callToken) return;
      if (data.busy) {
        const p = data.progress || {};
        this.scrollTop = 0;
        const phase = { preflight: 0, copy: 1, verify: 2 }[p.stage];
        const steps =
          phase !== undefined && this.mode === "combine" && !p.source
            ? this.mergeSteps(this.intent === "plan" ? 0 : phase)
            : "";
        this.el("feedback").innerHTML =
          `<section>${steps}${this.progressTitle(p)} ${p.total ? p.done + " / " + p.total : ""}
          · ${this.duration(p.elapsed)} ${p.points ? " · " + this.t("points") + " " + p.points.toLocaleString(this.locale) : ""}
          <progress ${p.total ? 'value="' + p.done + '" max="' + p.total + '"' : ""}></progress>
          ${data.mine ? '<button id="stop">' + this.t("cancel") + "</button>" : ""}</section>`;
        if (this.el("stop"))
          this.el("stop").onclick = () => this.call("cancel");
        this.timer = setTimeout(() => this.call("state", { brief: true }), 800);
        return;
      }
      if (this.needsRefresh(data.panel_version)) {
        this.el("feedback").textContent = this.t("updatePanel");
        return;
      }
      const intent = this.intent;
      this.intent = null;
      if (data.scan !== this.data.scan) {
        const preserve =
          ["recheck", "retry_sources"].includes(intent) && data.scan;
        this.dismissedResults = null;
        if (!preserve) {
          this.selected.clear();
          this.filters.chosen = false;
        } else
          for (const [id, value] of this.selected) {
            const row = data.rows[id];
            if (
              !row ||
              data.ignored.includes(id) ||
              (Array.isArray(value)
                ? value.some((k) => !row.sources.includes(k))
                : !Object.hasOwn(data.active, value))
            )
              this.selected.delete(id);
          }
      }
      this.data = data;
      if (data.availability === "absent" || data.availability === "skipped")
        this.sanitize();
      if (this.retry && data.scan) {
        for (const op of this.retry) {
          const row = data.rows[op.entity];
          if (
            row?.queued?.includes(op.source) ||
            !row?.sources.includes(op.source) ||
            data.ignored.includes(op.entity) ||
            row.reused
          )
            continue;
          if (
            op.source === "influx" &&
            (data.status.influx !== "ok" ||
              (!op.destination && (row.pending || data.indexes === "mixed")))
          )
            continue;
          if (op.destination) {
            if (Object.hasOwn(data.active, op.destination))
              this.selected.set(op.entity, op.destination);
          } else {
            this.selected.set(op.entity, [
              ...new Set([...(this.selected.get(op.entity) || []), op.source]),
            ]);
          }
        }
        this.retry = null;
      }
      this.feedback(data, intent);
      this.el("repair").innerHTML = "";
      if (this.diagnostics) this.repair();

      this.health();
      if (data.delete_blocked) this.el("feedback").after(this.el("repair"));
      else this.el("work").after(this.el("repair"));
      if (
        intent === "recheck" &&
        this.mode === "combine" &&
        this.selected.size &&
        data.scan &&
        data.status.influx === "ok" &&
        data.indexes !== "mixed"
      ) {
        return this.call("plan", {
          scan: data.scan,
          selection: Object.fromEntries(this.selected),
          mode: "verify",
        });
      }
      if (data.plan?.mode === "cleanup" && !data.error) {
        this.initial = false;
        this.mode = "combine";
        this.review();
        this.scrollTop = 0;
        this.remember(intent === "plan", data.plan.id);
      } else if (this.initial) {
        this.initial = false;
        this.restore();
      } else if (data.plan && (intent === "plan" || intent === "apply")) {
        this.review();
        this.scrollTop = 0;
        this.remember(intent === "plan", data.plan.id);
      } else {
        this.list();
        if (data.error || data.results || data.verification) this.scrollTop = 0;
        else if (intent === "dismiss")
          this.restoreScroll = this.returnScroll || 0;
        this.remember();
      }
    } catch (e) {
      if (token !== this.callToken) return;
      this.intent = null;
      this.el("feedback").textContent = this.t(
        this.words[e.message] ? e.message : "unknownResult",
      );
      this.el("repair").innerHTML = "";
      this.el("work").innerHTML = "";
      this.retry = null;
    }
    for (const id of ["work", "repair"]) {
      this.el(id).hidden = false;
      this.el(id).inert = false;
    }
    this.el("status").inert = false;
    if (this.restoreScroll != null) {
      this.scrollTop = this.restoreScroll;
      this.restoreScroll = null;
    }
    this.el("scan").disabled = this.el("settings").disabled = false;
    if (
      action !== "match" &&
      !this.data.error &&
      this.data.scan &&
      this.el("rows")
    )
      this.matchDates();
  }
  options(keys, current) {
    return keys
      .map(
        (k) =>
          `<option value="${k}" ${k === current ? "selected" : ""}>${this.t(k)}</option>`,
      )
      .join("");
  }
  settings() {
    location.assign("/config/integrations/integration/history_cleaner");
  }
  verification() {
    const checks = this.data.verification;
    if (!checks) return "";
    const confirmed = checks.filter((o) => o.check === "copied").length;
    const compact = confirmed === checks.length;
    return `<section><details ${compact ? "" : "open"}><summary>${this.t("details")} · ${this.t("copied")} ${confirmed} / ${checks.length}</summary>${checks
      .map(
        (o) => `
      <p>${esc(o.entity)} → ${esc(o.destination)} · ${esc(o.policy)} / ${esc(o.measurement)}
      <small>${this.t("limit")} ${new Date(o.cutoff).toLocaleString(this.locale)}</small>
      ${o.overlap && o.check !== "copied" ? `<small>${this.t("overlap")} ${this.t("oldEnd")} ${new Date(o.old_end).toLocaleString(this.locale)} · ${this.t("newStart")} ${new Date(o.new_start).toLocaleString(this.locale)}</small>` : ""}
      <br><strong>${this.t(o.check)}</strong> ${o.conflict_at != null ? new Date(o.conflict_at).toLocaleString(this.locale) : ""} ${o.total ? this.t("matched") + " " + (o.total - o.missing) + " / " + o.total : ""}</p>`,
      )
      .join("")}</details></section>`;
  }
  switchTab(mode, id = "") {
    if (mode === this.mode) return;
    this.remember();
    const group = this.filters.group;
    this.selected.clear();
    this.page = 0;
    this.mode = mode;
    this.loadFilters();
    if (
      id ||
      (["candidate", "checkPair"].includes(group) && mode !== "ignored")
    ) {
      Object.assign(this.filters, {
        group: id ? "" : group,
        search: id,
        exact: id,
        only: false,
        status: "all",
        age: "",
        date: "",
        domain: "",
        source: "any",
        chosen: false,
      });
    }
    this.list();
    this.scrollTop = 0;
    this.remember(true);
    this.matchDates();
  }
  jobsPanel() {
    const jobs = this.data.jobs || [];
    const date = (v) => new Date(v).toLocaleString(this.locale);
    this.el("jobList").innerHTML =
      `<p>${this.t("jobHelp")} ${this.info("tip_noWait", "jobs")}</p>
      ${this.data.checked_jobs ? `<p>${this.t("finishedJobs")} · ${this.data.checked_jobs.join(" / ")}</p>` : ""}
      ${jobs.length ? `<label><input id="allJobs" type="checkbox">${this.t("jobs")} (${jobs.length})</label>` : this.t("none")}
      ${jobs
        .map(
          (
            j,
          ) => `<article><label><input type="checkbox" data-job="${esc(j.id)}"><span>
      <strong>${esc(j.entity)} · ${this.t(j.source)}</strong>
      <small>${this.t("ageOfJob")} <time data-age datetime="${esc(j.submitted)}" title="${date(j.submitted)}"></time><span class="stale" hidden> · ${this.t("checkLater")}</span> · ${this.t("tries")} ${j.attempts}</small>
      <small>${this.t("limit")} ${date(j.cutoff)}</small>
      ${j.allowed ? "" : `<small class="caution">${this.t("unsafeJob")}</small>`}</span></label></article>`,
        )
        .join("")}
      ${jobs.length ? `<footer><span id="jobCount"></span>${["check_jobs", "retry_jobs", "forget_jobs"].map((k) => `<button data-task="${k}">${this.t(k)}</button>`).join("")}</footer>` : ""}`;
    this.updateClock();
    const boxes = [...this.root.querySelectorAll("[data-job]")],
      all = this.el("allJobs");
    if (!all) return;
    const picked = () => jobs.filter((j, i) => boxes[i].checked);
    const update = () => {
      const rows = picked();
      all.checked = rows.length === jobs.length;
      all.indeterminate = rows.length > 0 && !all.checked;
      this.el("jobCount").textContent = this.t("count") + " " + rows.length;
      for (const b of this.root.querySelectorAll("[data-task]")) {
        const action = b.dataset.task;
        b.disabled =
          !rows.length ||
          (action === "retry_jobs" && rows.some((r) => !r.allowed));
        b.onclick = () => {
          if (
            action !== "check_jobs" &&
            !confirm(
              this.t(action === "retry_jobs" ? "retryAsk" : "forgetAsk") +
                " (" +
                rows.length +
                ")",
            )
          )
            return;
          this.call(action, {
            ids: rows.map((r) => r.id),
            confirm: action !== "check_jobs",
          });
        };
      }
    };
    all.onchange = () => {
      for (const box of boxes) box.checked = all.checked;
      update();
    };
    for (const box of boxes) box.onchange = update;
    update();
  }
  empty(kind, help = "", action = "", target = "") {
    const icon =
      kind === "clean"
        ? "check-circle-outline"
        : kind === "none"
          ? "magnify"
          : kind === "waitingOnly"
            ? "clock-outline"
            : kind === "ignoredOnly"
              ? "eye-off-outline"
              : "alert-outline";
    return `<section class="blank ${kind}" role="status"><ha-icon icon="mdi:${icon}"></ha-icon>
      <h2>${this.t(kind)}</h2>${help ? `<p>${this.t(help)}</p>` : ""}
      ${action ? `<button id="blankAction" data-target="${target}">${this.t(action)}</button>` : ""}</section>`;
  }
  list() {
    this.sanitize();
    const d = this.data,
      ignored = new Set(d.ignored || []),
      jobs = d.jobs || [];
    const rows = Object.entries(d.rows || {}).filter(
      ([id]) => !ignored.has(id),
    );
    const canMerge = ([, r]) =>
      this.withDB &&
      r.kind === "absent" &&
      !r.reused &&
      r.sources.includes("influx");
    const tabs = ["delete"];
    if (d.scan && rows.some(canMerge)) tabs.push("combine");
    if (jobs.length) tabs.push("jobs");
    if (ignored.size) tabs.push("ignored");
    if (!tabs.includes(this.mode)) {
      this.mode = "delete";
      this.loadFilters();
      this.selected.clear();
      this.page = 0;
      this.remember();
    }
    const merge = this.mode === "combine",
      results =
        d.verification || this.dismissedResults === d.results
          ? []
          : d.results || [];
    this.available = merge ? rows.filter(canMerge) : rows;
    for (const id of this.selected.keys())
      if (ignored.has(id) || !d.rows?.[id]) this.selected.delete(id);
    const domains = [
      ...new Set(this.available.map(([id]) => id.split(".")[0])),
    ].sort();
    if (this.filters.domain && !domains.includes(this.filters.domain))
      domains.push(this.filters.domain);
    const uncertain =
      this.partial ||
      d.queue_read_failed ||
      d.error ||
      d.interrupted ||
      ["unavailable", "setup", "waiting", "unsupported"].includes(
        d.availability,
      );
    const onlyJobs =
      jobs.length &&
      rows.every(([, r]) => r.sources.every((k) => r.queued?.includes(k)));
    let blank = "";
    if (d.scan && !rows.length && uncertain)
      blank = this.empty("uncertain", "", "scan", "scan");
    else if (d.scan && onlyJobs && !uncertain)
      blank = this.empty("waitingOnly", "", "jobs", "jobs");
    else if (d.scan && !rows.length)
      blank = Object.keys(d.rows).length
        ? this.empty("ignoredOnly", "ignoredHelp", "ignored", "ignored")
        : this.empty("clean", "cleanHelp");
    const queued = results.filter((r) => r.result === "queued");
    const verified = results.filter((r) => r.result === "success");
    const problems = results.filter(
      (r) => !["success", "queued"].includes(r.result),
    );
    const retryable = problems.filter(
      (r) =>
        r.result !== "energy" &&
        !(r.result === "pending" && r.source !== "influx"),
    );
    const remaining = retryable.some((r) => r.destination)
      ? retryable.filter((r) => r.destination)
      : retryable;
    const counts = ["states", "stats", "influx"].flatMap((k) => {
      const ok = verified.filter((o) => o.source === k),
        pending = queued.filter((o) => o.source === k);
      return [
        ok.length &&
          `${this.t(k)} · ${this.t(ok[0].mode === "copy" ? "copied" : "removedCount")} · ${uniqueCount(ok)}`,
        pending.length &&
          `${this.t(k)} · ${this.t("submittedCount")} · ${uniqueCount(pending)}`,
      ].filter(Boolean);
    });
    const protectedRows = problems.filter((o) => o.result === "energy");
    const unfinished = problems.filter((o) => o.result !== "energy");
    this.hideTip();
    this.el("work").innerHTML =
      `${d.checked_jobs && !jobs.length ? `<p class="connection good">${this.t("finishedJobs")} · ${d.checked_jobs.join(" / ")}</p>` : ""}${
        results.length
          ? `<section id="outcome"><h2>${this.t("processed")} · ${uniqueCount(results)}</h2>
      ${counts.map((label) => `<div class="outcomeLine">${label}</div>`).join("")}
      ${queued.length ? `<p class="caution">${this.t("queued")} · ${uniqueCount(queued)}. ${this.t("queuedHelp")}</p>` : ""}
      ${protectedRows.length ? `<p class="caution">${this.t("protectedCount")} · ${uniqueCount(protectedRows)}</p>` : ""}
      ${unfinished.length ? `<p class="caution">${this.t("unfinishedCount")} · ${uniqueCount(unfinished)}</p>` : ""}
      <button id="backList">${this.t("backList")}</button>
      ${remaining.length ? `<button id="retry">${this.t("retry")}</button>` : ""}
      ${problems.length ? `<details><summary>${this.t("details")} · ${problems.length}</summary>${problems.map((r) => `<p>${esc(r.entity)} · ${this.t(r.source)} · ${r.copied ? this.t("copiedOnly") + " " : ""}${this.t(r.result)}</p>`).join("")}</details>` : ""}</section>`
          : ""
      }
      ${this.verification()}
      ${d.verification && d.indexes === "mixed" ? `<p>${this.t("mixed_indexes")} <button id="checkAgain">${this.t("recheck")}</button></p>` : ""}
      ${tabs.length > 1 ? `<nav>${tabs.map((k) => `<button data-mode="${k}" aria-pressed="${this.mode === k}">${this.t(k)}${k === "jobs" ? " · " + jobs.length : k === "ignored" ? " · " + ignored.size : ""}</button>`).join("")}</nav>` : ""}
      ${(tabs.length > 1 || d.scan) && !blank ? `<p class="tabIntro">${this.t({ delete: "introDelete", combine: "introCombine", ignored: "introIgnored", jobs: "introJobs" }[this.mode])}</p>` : ""}
      ${d.status?.influx === "preview" ? `<p><button id="configure">${this.t("scope")}</button></p>` : ""}
      ${
        this.mode === "jobs"
          ? '<section id="jobList"></section>'
          : this.mode === "ignored"
            ? `<section><button id="restoreGroup" disabled>${this.t("restoreGroup")}</button>${d.ignored.map((id) => `<article><label><input type="checkbox" data-ignored="${esc(id)}">${esc(id)}</label><button data-restore="${esc(id)}">${this.t("restore")}</button></article>`).join("") || this.t("none")}</section>`
            : !d.scan
              ? `<p>${this.t("start")}</p>`
              : blank ||
                `
      ${this.summary()}
      ${merge && this.filters.group === "candidate" && Object.values(d.rows).some((r) => r.checks?.length) ? `<small>${this.t("reclassified")}</small>` : ""}

      <div class="filterBox" role="group" aria-label="${this.t("filtersLabel")}">
      <div class="filters searchRow"><input id="search" type="search" aria-label="${this.t("search")}" placeholder="${this.t("search")}" value="${esc(this.filters.search)}">
      <button id="filterToggle" data-tip="tip_filters" aria-controls="moreFilters" aria-expanded="false">${this.t("filtersLabel")}</button>
      <button id="reset">${this.t("reset")}</button></div>
      <div id="moreFilters"><div class="filters selectors">
      <select id="domainFilter" aria-label="${this.t("domain")}"><option value="">${this.t("domain")}</option>${domains.map((k) => `<option ${this.filters.domain === k ? "selected" : ""}>${esc(k)}</option>`).join("")}</select>
      ${
        merge
          ? ""
          : `<select id="statusFilter" aria-label="${this.t("status")}">${this.options(["all", "disabled", "absent"], this.filters.status)}</select>
      <select id="sourceFilter" aria-label="${this.t("any")}">${this.options(["any", ...this.sources], this.filters.source)}</select>`
      }
      <select id="age" aria-label="${this.t("allDates")}">${this.options(["allDates"], this.filters.age)}
      ${[30, 90, 365].map((n) => `<option value="${n}" ${this.filters.age === String(n) ? "selected" : ""}>${this.t("older")} ${n} ${this.t("days")}</option>`).join("")}${this.options(["date"], this.filters.age)}</select>
      <input id="date" aria-label="${this.t("date")}" type="date" value="${esc(this.filters.date)}" ${this.filters.age === "date" ? "" : "hidden"}>
      <select id="sortFilter" aria-label="${this.t("sort")}">${this.options(["alphabetical", ...(this.withDB ? ["suggested"] : []), "oldest", "newest"], this.filters.sort)}</select>
      </div><div class="filterChecks">${this.info("tip_filters", "filtersLabel")}
      ${merge ? `<label><input id="only" type="checkbox" ${this.filters.only ? "checked" : ""}>${this.t("suggestedOnly")}</label>` : `<label data-tip="tip_hideJobs"><input type="checkbox" id="hideJobs" ${this.filters.hideJobs ? "checked" : ""}>${this.t("hideJobs")}</label>`}
      <label><input type="checkbox" id="chosen" ${this.filters.chosen ? "checked" : ""}>${this.t("onlyChosen")}</label>
      </div></div></div>
      <div class="pager" role="group" aria-label="${this.t("pagerLabel")}">
      <span id="range" aria-live="polite"></span>
      <label>${this.t("perPage")} <select id="size">${[25, 50, 100, 200].map((n) => `<option ${this.filters.size === String(n) ? "selected" : ""}>${n}</option>`).join("")}</select></label>
      <div class="pageNav"><button id="prev" aria-label="${this.t("prevPage")}">←</button>
      <span id="pageNumber"></span><button id="next" aria-label="${this.t("nextPage")}">→</button></div></div>
      <div id="rows"></div><footer><span id="counter"></span><button id="clear">${this.t("clear")}</button>
      ${merge ? "" : `<span class="helpTarget"><button id="ignoreGroup" data-tip="tip_ignore">${this.t("ignoreGroup")}</button></span>`}<span class="helpTarget"><button id="preview" class="primary">${this.t("plan")}</button></span></footer>`
      }`;
    if (this.el("backList"))
      this.el("backList").onclick = () => {
        this.dismissedResults = d.results;
        this.el("outcome").remove();
        this.scrollTop = this.returnScroll || 0;
      };
    if (this.el("blankAction"))
      this.el("blankAction").onclick = (e) => {
        const target = e.currentTarget.dataset.target;
        if (target === "scan") this.call("scan");
        else this.switchTab(target);
      };
    for (const b of this.root.querySelectorAll("[data-mode]"))
      b.onclick = () => this.switchTab(b.dataset.mode);
    if (this.el("checkAgain"))
      this.el("checkAgain").onclick = () => this.el("recheck")?.click();
    for (const btn of this.root.querySelectorAll("[data-group]"))
      btn.onclick = () => {
        const key =
          this.filters.group === btn.dataset.group ||
          btn.dataset.group === "allPairs"
            ? ""
            : btn.dataset.group;
        this.filters.group = key;
        this.page = 0;
        this.saveFilters();
        this.list();
      };
    if (this.el("restoreGroup")) {
      const selected = () =>
        Array.from(
          this.root.querySelectorAll("[data-ignored]:checked"),
          (b) => b.dataset.ignored,
        );
      for (const b of this.root.querySelectorAll("[data-ignored]"))
        b.onchange = () =>
          (this.el("restoreGroup").disabled = !selected().length);
      this.el("restoreGroup").onclick = () =>
        this.call("ignore", { entities: selected(), restore: true });
    }
    if (this.el("retry"))
      this.el("retry").onclick = () => {
        this.selected.clear();
        this.retry = remaining;
        this.mode = remaining[0].destination ? "combine" : "delete";
        this.loadFilters();

        this.call("scan");
      };
    if (this.el("configure"))
      this.el("configure").onclick = () => this.settings();
    for (const b of this.root.querySelectorAll("[data-restore]"))
      b.onclick = () =>
        this.call("ignore", { entity: b.dataset.restore, restore: true });
    if (this.mode === "jobs") {
      this.jobsPanel();
      return;
    }
    if (!d.scan || this.mode === "ignored" || blank) return;
    this.el("domainFilter").hidden =
      domains.length <= 1 && !this.filters.domain;
    if (!merge) {
      this.el("hideJobs").parentElement.hidden =
        !jobs.length &&
        !this.filters.hideJobs &&
        !rows.some(([, r]) => r.queued?.length);
      this.el("statusFilter").hidden =
        new Set(rows.map(([, r]) => r.kind)).size <= 1 &&
        this.filters.status === "all";
      this.el("sourceFilter").hidden =
        new Set(rows.flatMap(([, r]) => r.sources)).size <= 1 &&
        this.filters.source === "any";
    }
    this.el("filterToggle").onclick = () => {
      const expanded = this.el("moreFilters").classList.toggle("expanded");
      this.el("filterToggle").setAttribute("aria-expanded", expanded);
    };
    if (this.el("hideJobs"))
      this.el("hideJobs").onchange = (e) => {
        this.filters.hideJobs = e.target.checked;
        this.page = 0;
        this.saveFilters();
        this.draw();
      };
    this.el("chosen").onchange = (e) => {
      this.filters.chosen = e.target.checked;
      this.page = 0;
      this.draw();
    };
    this.el("reset").onclick = () => {
      try {
        localStorage.removeItem(this.storage + "-" + this.mode);
      } catch {}
      const size = this.filters.size;
      this.loadFilters();
      this.filters.size = size;
      this.saveFilters();
      this.page = 0;
      this.list();
    };
    if (!merge)
      this.el("ignoreGroup").onclick = () => {
        if (confirm(this.t("ignoreAsk") + " (" + this.selected.size + ")")) {
          const entities = [...this.selected.keys()];
          this.selected.clear();
          this.filters.chosen = false;
          this.call("ignore", { entities });
        }
      };
    if (merge) {
      this.el("only").onchange = (e) => {
        this.filters.only = e.target.checked;
        this.saveFilters();
        this.page = 0;
        this.draw();
      };
    }
    for (const [id, key] of [
      ["size", "size"],
      ["age", "age"],
      ["date", "date"],
      ["search", "search"],
      ["domainFilter", "domain"],
      ["sortFilter", "sort"],
      ["statusFilter", "status"],
      ["sourceFilter", "source"],
    ]) {
      if (this.el(id))
        this.el(id).oninput = (e) => {
          if (key === "search") this.filters.exact = "";
          this.filters[key] =
            e.target.value === "allDates" && key === "age"
              ? ""
              : e.target.value;
          this.el("date").hidden = this.filters.age !== "date";
          this.page = 0;
          this.draw();
          this.saveFilters();
        };
    }
    this.el("clear").onclick = () => {
      this.selected.clear();
      this.filters.chosen = false;
      this.list();
    };
    this.el("preview").onclick = () =>
      this.call("plan", {
        scan: d.scan,
        mode: merge ? "verify" : "delete",
        selection: Object.fromEntries(this.selected),
      });
    this.draw();
  }
  draw() {
    const d = this.data,
      merge = this.mode === "combine",
      f = this.filters;
    const pageSize = [25, 50, 100, 200].includes(+f.size) ? +f.size : 50;
    for (const select of this.root.querySelectorAll(".filters select"))
      select.classList.toggle("active", select.selectedIndex > 0);
    const flagged = (r) =>
      r.reused ||
      (this.withDB &&
        (r.pending || r.known || r.suggestions.length || r.checks?.length));
    const terms = fold(f.search)
      .split(/[,;\n]+/)
      .map((x) => x.trim())
      .filter(Boolean);
    const matchesText = (id, r) => {
      const value = fold(id + " " + (r.name || ""));
      return terms.some((term) => value.includes(term));
    };
    const activeFilters = !!(
      f.hideJobs ||
      f.age ||
      f.chosen ||
      f.domain ||
      f.source !== "any" ||
      f.status !== "all" ||
      f.only
    );
    this.el("filterToggle").classList.toggle("active", activeFilters);
    this.el("reset").hidden = !(
      activeFilters ||
      f.search ||
      f.group ||
      f.sort !== (this.withDB ? "suggested" : "oldest")
    );
    const limit =
      f.age === "date"
        ? f.date
          ? Date.parse(f.date + "T00:00:00")
          : null
        : f.age
          ? Date.parse(d.cutoff) - Number(f.age) * 86400000
          : null;
    const writable = d.status.influx === "ok";
    const wrap = (v) => esc(v).replaceAll("_", "_<wbr>");
    const blocked = (r, k) =>
      r.queued?.includes(k)
        ? "queued"
        : k !== "influx"
          ? ""
          : r.pending
            ? "locked"
            : d.indexes === "mixed"
              ? "mixed_indexes"
              : !writable
                ? "readOnly"
                : "";
    const filtered = this.available.filter(
      ([id, r]) =>
        (merge ||
          !f.hideJobs ||
          !r.queued?.length ||
          r.sources.some((k) => !blocked(r, k))) &&
        (!f.domain || id.startsWith(f.domain + ".")) &&
        (!f.chosen || this.selected.has(id)) &&
        (limit === null || (Number.isFinite(r.last) && r.last < limit)) &&
        (!f.exact || id === f.exact) &&
        (!terms.length || matchesText(id, r)) &&
        (merge
          ? r.kind === "absent" &&
            r.sources.includes("influx") &&
            (!f.only || flagged(r))
          : (f.status === "all" || f.status === r.kind) &&
            (f.source === "any" || r.sources.includes(f.source))),
    );
    this.updateCounts(filtered);
    const items = f.group
      ? filtered.filter(([, r]) => this.inGroup(f.group, r))
      : filtered;
    if (f.sort === "oldest" || f.sort === "newest")
      items.sort(
        (a, b) => (a[1].last - b[1].last) * (f.sort === "oldest" ? 1 : -1),
      );
    if (f.sort === "suggested") {
      const score = (row) =>
        row.checks?.length ? 3 : row.known ? 2 : row.suggestions.length ? 1 : 0;
      items.sort((a, b) => score(b[1]) - score(a[1]));
    }
    const pages = Math.max(1, Math.ceil(items.length / pageSize));
    this.page = Math.max(0, Math.min(this.page, pages - 1));
    const visible = items.slice(
      this.page * pageSize,
      (this.page + 1) * pageSize,
    );
    const columns = f.source === "any" ? this.sources : [f.source];
    const reasons = (rows) => {
      const counts = new Map();
      for (const [, r] of rows)
        for (const k of columns) {
          const reason = blocked(r, k);
          if (reason && r.sources.includes(k))
            counts.set(reason, (counts.get(reason) || 0) + 1);
        }
      return [...counts]
        .map(
          ([reason, n]) =>
            this.t("skipped") + " · " + n + " — " + this.t(reason),
        )
        .join(" ");
    };
    const hint = (r) =>
      r.reused
        ? "reused"
        : r.pending
          ? "savedPair"
          : r.checks?.length
            ? "checkPair"
            : r.known
              ? "known"
              : d.needs_match
                ? "preliminary"
                : "similar";
    const explanation = (id, n, r) => {
      const labels = [];
      if (id.split(".")[0] === n.split(".")[0])
        labels.push(this.t("sameDomain"));
      for (const reason of r.evidence?.[n] || []) labels.push(this.t(reason));
      if (r.checks?.includes(n)) labels.push(this.t("checkPair"));
      else if (r.known) labels.push(this.t("known"));
      else labels.push(this.t(d.needs_match ? "preliminary" : "why"));
      return labels.join(" · ");
    };
    const proposal = (id, r) => {
      const names = [...new Set([...(r.checks || []), ...r.suggestions])];
      if (
        merge ||
        r.reused ||
        r.kind !== "absent" ||
        !r.sources.includes("influx") ||
        !names.length
      )
        return "";
      return `<div class="proposal"><strong>${this.difference(id, names[0])}</strong>
        ${
          names.length > 1
            ? `<details><summary>${this.t("morePairs")} (${names.length - 1})</summary>${names
                .slice(1)
                .map((n) => `<small>${this.difference(id, n)}</small>`)
                .join("")}</details>`
            : ""
        }
        <button data-jump="${esc(id)}">${this.t("jump")}</button></div>`;
    };
    const symbol = (text, key) =>
      `<button class="symbol" data-tip="${key}" aria-label="${esc(this.t(key))}">${text}</button>`;
    const choices = (id, r) =>
      columns
        .map((k) => {
          const reason = blocked(r, k),
            queued = reason === "queued";
          const tip = queued
            ? "tip_queued"
            : reason === "locked"
              ? "tip_locked"
              : reason;
          const input = `<input type="checkbox" aria-label="${this.t(k)} ${esc(id)}" data-source="${k}" data-id="${esc(id)}"
       ${reason ? "disabled hidden" : ""} ${!reason && this.selected.get(id)?.includes(k) ? "checked" : ""}>`;
          const missing = ["ok", "preview"].includes(d.status[k])
            ? symbol("—", "tip_missing")
            : symbol("?", "tip_unknown");
          return `<td class="source" data-label="${this.t(k)}">${
            r.sources.includes(k)
              ? input + (reason ? symbol(queued ? "◷" : "🔒", tip) : "")
              : missing
          }</td>`;
        })
        .join("");
    const destination = (id, r) =>
      r.reused
        ? `<td>${this.t("reused")}</td>`
        : `<td class="destination">
      ${[...(r.checks || []), ...r.suggestions]
        .map(
          (
            n,
          ) => `<button data-choice="${esc(n)}" aria-pressed="${this.selected.get(id) === n}" ${writable ? "" : "disabled"}>
      <small>${explanation(id, n, r)}</small>${this.difference(id, n)}</button>`,
        )
        .join("")}
      <details ${!flagged(r) || this.selected.has(id) ? "open" : ""}><summary>${this.t("manual")}</summary><input data-dest="${esc(id)}" list="ids-${id.split(".")[0]}"
      value="${esc(this.selected.get(id))}" placeholder="${this.t("target")}" ${writable ? "" : "disabled"}></details></td>`;
    this.el("range").textContent =
      this.t("resultsLabel") +
      " " +
      (items.length
        ? `${this.page * pageSize + 1}–${this.page * pageSize + visible.length} ${this.t("ofSteps")} ${items.length}`
        : "0");
    this.el("pageNumber").textContent =
      `${this.t("pageLabel")} ${this.page + 1} ${this.t("ofSteps")} ${pages}`;
    this.el("prev").disabled = this.page === 0;
    this.el("next").disabled = this.page + 1 >= pages;
    this.root.querySelector(".pager").hidden = !items.length;
    this.root.querySelector(".pageNav").hidden = pages === 1;
    this.el("rows").innerHTML = !visible.length
      ? this.empty("none", "filteredHelp", "reset")
      : `
      ${merge ? "" : `<div class="bulk"><button id="bulkToggle">${this.t("batchLabel")}</button><div class="bulkInner">${this.t(this.partial ? "incompleteScan" : "bulkHelp")} <button id="bulkAll" ${this.partial ? "disabled" : ""}>${this.t("bulkAll")}</button></div></div><small role="status" id="skipped">${reasons(visible)}</small>`}
      <table><thead><tr><th>${this.t("entity")}</th>
      ${merge ? `<th>${this.t("target")}</th>` : `<th class="last">${this.t("last")}</th><th class="state">${this.t("status")}</th>${columns.map((k) => `<th class="source"><span class="colTitle">${this.t(k)}${this.info("tip_" + k, k)}</span><label class="helpTarget"><span><input type="checkbox" aria-label="${this.t(k)}" data-all="${k}"><span class="ratio"></span></span></label></th>`).join("")}`}
      <th class="actions">${this.t("actions")}</th></tr></thead>
      <tbody>${visible
        .map(
          ([
            id,
            r,
          ]) => `<tr><td><strong>${r.name ? wrap(r.name) : merge && r.suggestions.length ? this.difference(r.suggestions[0], id) : wrap(id)}</strong>${r.name ? `<small>${wrap(id)}</small>` : ""}
       <button class="copyID" data-copyid="${esc(id)}" aria-label="${this.t("copyId")} ${esc(id)}" title="${this.t("copyId")}"><ha-icon icon="mdi:content-copy"></ha-icon></button>
       ${this.dates(r)}
       ${flagged(r) ? `<small class="hint">${this.t(hint(r))}</small>` : ""}${proposal(id, r)}</td>
       ${merge ? destination(id, r) : `<td class="last">${this.lastCell(r)}</td><td class="state">${this.t(r.kind)}</td>${choices(id, r)}`}
       <td class="actions"><button data-menu aria-expanded="false" aria-label="${this.t("actions")}">•••</button><div popover="auto">
       <button data-copyid="${esc(id)}">${this.t("copyId")}</button>
       <button data-ignore="${esc(id)}" data-tip="tip_ignore">${this.t("ignore")}</button></div></td></tr>`,
        )
        .join("")}</tbody></table>${
        pages > 1
          ? `<div class="pager bottomPager"><label>${this.t("perPage")} <select id="sizeBottom">${this.el("size").innerHTML}</select></label>
      <div class="pageNav"><button id="prevBottom" aria-label="${this.t("prevPage")}" ${this.page ? "" : "disabled"}>←</button>
      <span>${this.el("pageNumber").textContent}</span><button id="nextBottom" aria-label="${this.t("nextPage")}" ${this.page + 1 >= pages ? "disabled" : ""}>→</button></div></div>`
          : ""
      }`;
    if (this.el("blankAction"))
      this.el("blankAction").onclick = () => this.el("reset").click();
    if (this.el("sizeBottom")) {
      this.el("sizeBottom").value = String(pageSize);
      this.el("sizeBottom").oninput = (e) => {
        this.el("size").value = e.target.value;
        this.el("size").dispatchEvent(new Event("input"));
        this.root.querySelector(".pager").scrollIntoView({ block: "start" });
      };
      for (const key of ["prev", "next"])
        this.el(key + "Bottom").onclick = () => {
          this.el(key).click();
          this.root.querySelector(".pager").scrollIntoView({ block: "start" });
        };
    }
    for (const b of this.root.querySelectorAll("[data-jump]"))
      b.onclick = () => this.switchTab("combine", b.dataset.jump);
    for (const b of this.root.querySelectorAll("[data-menu]")) {
      b.popoverTargetElement = b.nextElementSibling;
      b.onclick = (e) => {
        e.preventDefault();
        this.openMenu(b);
      };
    }
    for (const b of this.root.querySelectorAll("[data-copyid]"))
      b.onclick = async () => {
        try {
          await navigator.clipboard.writeText(b.dataset.copyid);
          this.closeMenu();
          if (b.classList.contains("copyID")) {
            b.innerHTML = '<ha-icon icon="mdi:check"></ha-icon>';
            b.title = this.t("copiedId");
            setTimeout(() => {
              b.innerHTML = '<ha-icon icon="mdi:content-copy"></ha-icon>';
              b.title = this.t("copyId");
            }, 1500);
          }
        } catch {
          window.prompt(this.t("copyId"), b.dataset.copyid);
        }
      };
    if (this.el("bulkToggle"))
      this.el("bulkToggle").onclick = (e) =>
        e.target.nextElementSibling.classList.toggle("expanded");
    if (this.el("bulkAll"))
      this.el("bulkAll").onclick = () => {
        const batch = new Map();
        for (const [id, r] of items) {
          if (this.partial) continue;
          const keys = columns.filter(
            (k) => r.sources.includes(k) && !blocked(r, k),
          );
          if (keys.length) batch.set(id, keys);
        }
        const skipped = reasons(items);
        if (!batch.size) {
          this.el("skipped").textContent = skipped || this.t("none");
          return;
        }
        if (
          !confirm(
            this.t("bulkAsk") +
              " " +
              batch.size +
              (skipped ? "\n" + skipped : ""),
          )
        )
          return;
        for (const [id, keys] of batch)
          this.selected.set(id, [
            ...new Set([...(this.selected.get(id) || []), ...keys]),
          ]);
        this.draw();
      };
    this.el("prev").onclick = () => {
      this.page--;
      this.draw();
    };
    this.el("next").onclick = () => {
      this.page++;
      this.draw();
    };
    const visibleIds = new Set(visible.map(([id]) => id));
    const update = () => {
      let count = 0,
        hidden = 0;
      for (const [id, value] of this.selected) {
        const keys = merge ? ["influx"] : value;
        count += keys.length;
        hidden += visibleIds.has(id)
          ? keys.filter((k) => !merge && !columns.includes(k)).length
          : keys.length;
      }
      this.el("counter").textContent =
        this.t("count") +
        " " +
        count +
        (hidden ? " · " + hidden + " " + this.t("hidden") : "");
      this.el("preview").disabled = !count;
      if (!merge) this.el("ignoreGroup").disabled = !count;
      const footer = this.el("counter").closest("footer");
      footer.classList.toggle("empty", !count);
      footer.hidden = !count && !items.length;
      this.el("preview").textContent = this.t(merge ? "inspect" : "plan");
      this.unavailable(this.el("preview"), merge ? "tip_target" : "tip_pick");
      if (!merge) this.unavailable(this.el("ignoreGroup"), "tip_pick");
      for (const row of this.root.querySelectorAll("tbody tr"))
        row.classList.toggle(
          "selected",
          this.selected.has(row.querySelector("[data-ignore]").dataset.ignore),
        );
      for (const header of this.root.querySelectorAll("[data-all]")) {
        const boxes = [
          ...this.root.querySelectorAll(
            '[data-source="' + header.dataset.all + '"]:enabled',
          ),
        ];
        const n = boxes.filter((b) => b.checked).length;
        header.disabled = this.partial || !boxes.length;
        header.nextElementSibling.textContent = n + "/" + boxes.length;
        const locked = visible.find(
          ([, r]) =>
            r.sources.includes(header.dataset.all) &&
            blocked(r, header.dataset.all),
        );
        const reason = this.partial
          ? "incompleteScan"
          : boxes.length
            ? "pageSelection"
            : locked
              ? blocked(locked[1], header.dataset.all)
              : "noSource";
        const label = header.closest("label");
        if (header.disabled) {
          label.dataset.tip = reason;
          label.tabIndex = 0;
        } else {
          delete label.dataset.tip;
          label.removeAttribute("tabindex");
        }
        header.checked = boxes.length > 0 && boxes.every((b) => b.checked);
        header.indeterminate = !header.checked && boxes.some((b) => b.checked);
      }
    };
    const toggle = (b) => {
      const id = b.dataset.id,
        set = new Set(this.selected.get(id) || []);
      if (b.checked) set.add(b.dataset.source);
      else set.delete(b.dataset.source);
      if (set.size) this.selected.set(id, [...set]);
      else this.selected.delete(id);
    };
    const anchors = new Map();
    for (const b of this.root.querySelectorAll("[data-source]")) {
      b.onclick = (e) => {
        const key = b.dataset.source,
          first = anchors.get(key);
        if (first && e.shiftKey && !this.partial) {
          const boxes = [
            ...this.root.querySelectorAll(
              '[data-source="' + key + '"]:enabled',
            ),
          ];
          const from = boxes.indexOf(first),
            to = boxes.indexOf(b);
          for (const box of boxes.slice(
            Math.min(from, to),
            Math.max(from, to) + 1,
          )) {
            box.checked = b.checked;
            toggle(box);
          }
        }
        anchors.set(key, b);
      };
      b.onchange = () => {
        toggle(b);
        if (f.chosen) this.draw();
        else update();
      };
    }
    for (const b of this.root.querySelectorAll("[data-all]"))
      b.onchange = () => {
        anchors.delete(b.dataset.all);
        for (const box of this.root.querySelectorAll(
          '[data-source="' + b.dataset.all + '"]:enabled',
        )) {
          box.checked = b.checked;
          toggle(box);
        }
        if (f.chosen) this.draw();
        else update();
      };
    for (const b of this.root.querySelectorAll("[data-ignore]"))
      b.onclick = () => {
        this.selected.delete(b.dataset.ignore);
        this.call("ignore", { entity: b.dataset.ignore });
      };
    for (const input of this.root.querySelectorAll("[data-dest]")) {
      input.onfocus = () => {
        const domain = input.dataset.dest.split(".")[0];
        if (this.el("ids-" + domain)) return;
        const list = document.createElement("datalist");
        list.id = "ids-" + domain;
        for (const id of Object.keys(d.active))
          if (id.startsWith(domain + ".")) list.append(new Option(id, id));
        this.el("rows").append(list);
      };
      const buttons = input.closest("td").querySelectorAll("[data-choice]");
      input.oninput = () => {
        for (const b of buttons)
          b.setAttribute("aria-pressed", b.dataset.choice === input.value);
        if (input.value.trim())
          this.selected.set(input.dataset.dest, input.value.trim());
        else this.selected.delete(input.dataset.dest);
        update();
      };
      for (const b of buttons)
        b.onclick = () => {
          input.value =
            input.value === b.dataset.choice ? "" : b.dataset.choice;
          input.oninput();
        };
    }
    update();
  }
  mergeSteps(current, existing = false) {
    const steps = ["stepCompare", "stepCopy", "stepVerify", "stepDecide"];
    return `<ol class="steps">${steps
      .map((key, i) => {
        const done = i < current,
          skip = existing && i === 1;
        const title = skip
          ? "skippedStep"
          : done
            ? "doneStep"
            : i === current
              ? "nextStep"
              : "";
        return `<li class="${skip ? "skip" : done ? "done" : i === current ? "current" : ""}" ${i === current ? 'aria-current="step"' : ""}>
        <b aria-hidden="true">${skip ? "–" : done ? "✓" : i + 1}</b><span>${this.t(key)}${title ? `<small>${this.t(title)}</small>` : ""}</span></li>`;
      })
      .join("")}</ol>`;
  }
  mergePath(p) {
    const pairs = new Map(
      p.ops.filter((o) => o.destination).map((o) => [o.entity, o.destination]),
    );
    const lines = [...pairs].map(
      ([old, dest]) => `<div class="mergePath">
      <div><small>${this.t("oldEntity")}</small><strong>${esc(old)}</strong></div>
      <span class="direction" aria-hidden="true">→</span>
      <div><small>${this.t("newEntity")}</small><strong>${this.difference(old, dest)}</strong></div>
      </div>`,
    );
    return (
      this.mergeSteps(
        p.mode === "copy" ? 1 : 3,
        p.mode === "cleanup" && !p.copied_now,
      ) +
      lines.slice(0, 3).join("") +
      (lines.length > 3
        ? `<details><summary>${this.t("morePairs")} · ${lines.length - 3}</summary>${lines.slice(3).join("")}</details>`
        : "")
    );
  }
  removalSummary(ops) {
    const selected = ops.filter((o) => !o.skip),
      protectedOps = ops.filter((o) => o.skip === "energy");
    const count = (k) => uniqueCount(selected.filter((o) => o.source === k));
    const states = count("states"),
      stats = count("stats"),
      influx = count("influx");
    const line = (k, n) =>
      n ? `<div><span>${this.t(k)}</span><strong>${n}</strong></div>` : "";
    return `<section class="scopeSummary"><h3>${this.t("unique")} · ${uniqueCount(selected)}</h3>
      <div class="scopeGroups">
      ${states || stats ? `<div><b>${this.t("databaseHA")}</b>${line("states", states)}${line("stats", stats)}</div>` : ""}
      ${influx ? `<div><b>InfluxDB</b>${line("unique", influx)}</div>` : ""}</div>
      ${protectedOps.length ? `<p class="protected">🔒 ${this.t("protectedCount")} · ${uniqueCount(protectedOps)} ${this.info("tip_energy", "guideEnergy")}</p>` : ""}
      <p class="irreversible">${this.t(selected.length ? "irreversible" : "noEligible")}</p></section>`;
  }
  reviewWarning(key, ids) {
    if (!ids?.length) return "";
    const title = this.t(key) + " (" + ids.length + ")",
      list = ids.map(esc).join(", ");
    return ids.length > 4
      ? `<details class="caution"><summary>${title}</summary><p>${list}</p></details>`
      : `<p class="caution">${title} ${list}</p>`;
  }
  review() {
    const p = this.data.plan,
      count = p.ops.filter((o) => !o.skip).length;
    const copy = p.mode === "copy",
      cleanup = p.mode === "cleanup";
    const recOps = p.ops.filter((o) => ["states", "stats"].includes(o.source));
    const recorder = !copy && recOps.some((o) => !o.skip);
    const both = cleanup && recorder;
    const candidates =
      p.mode === "delete"
        ? [
            ...new Set(
              p.ops
                .filter(
                  (o) =>
                    !o.skip &&
                    o.source === "influx" &&
                    (this.data.rows[o.entity]?.suggestions.length ||
                      this.data.rows[o.entity]?.checks?.length ||
                      this.data.rows[o.entity]?.known),
                )
                .map((o) => o.entity),
            ),
          ]
        : [];
    const partial = copy && p.ops.some((o) => o.total > o.missing);
    const action = this.t(
      copy
        ? partial
          ? "complete"
          : "copy"
        : both
          ? "oldHistory"
          : cleanup
            ? "cleanup"
            : "remove",
    );
    this.el("work").innerHTML =
      `<h2>${this.t(cleanup ? "ready" : p.mode === "delete" ? "reviewTitle" : "analysis")}</h2>
      ${copy || cleanup ? this.mergePath(p) : ""}
      ${copy ? "" : this.removalSummary(p.ops)}
      ${this.reviewWarning("pairWarning", candidates)}
      ${this.reviewWarning("reused", p.reused)}
      ${p.retry_delete ? `<p class="caution">${this.t("previous")}</p>` : ""}
      ${this.reviewWarning("recentWarning", copy ? [] : p.recent)}
      ${
        p.mode === "delete"
          ? `<details class="scopeDetails"><summary>${this.t("reviewList")}</summary><p>${this.t("limit")} ${this.info("tip_limit", "limit")}</p>${p.ops
              .map(
                (o) => `<article><div><strong>${esc(o.entity)}</strong>
      <small>${this.t(o.source)} ${esc(o.measurement)} ${esc(o.policy)} · ${this.t("limit")} ${new Date(o.cutoff).toLocaleString(this.locale)}</small>
      ${o.skip ? this.t(o.skip) : ""}</div></article>`,
              )
              .join("")}</details>`
          : this.verification()
      }
      ${cleanup ? `<p>${this.t("limit")} ${this.info("tip_limit", "limit")} · ${new Date(p.ops[0].cutoff).toLocaleString(this.locale)}</p>` : ""}
      ${copy || cleanup ? `<p>${this.t(copy ? "copyHelp" : "cleanupHelp")}</p>` : ""}
      ${
        cleanup && (recOps.length || p.already_queued?.length)
          ? `<section id="recorderScope"><h3>${this.t("databaseHA")}</h3>
      ${both ? `<p class="caution">${this.t("recorderWarning")}</p>` : ""}
      ${[...recOps, ...(p.already_queued || [])]
        .map(
          (o) => `<p><strong>${esc(o.entity)}</strong> · ${this.t(o.source)}
      <small>${!o.cutoff ? this.t("alreadySubmitted") : o.skip ? this.t(o.skip) : this.t("limit") + " · " + new Date(o.cutoff).toLocaleString(this.locale)}</small></p>`,
        )
        .join("")}</section>`
          : ""
      }
      <footer>
      ${
        recorder
          ? `<div class="recorder-option"><label><input id="noWait" type="checkbox" autocomplete="off" aria-describedby="noWaitHelp">${this.t("noWait")}</label>${this.info("tip_noWait", "noWait")}
      <small id="noWaitHelp">${this.t("noWaitHelp")}</small></div>`
          : ""
      }
      <label><input type="checkbox" id="confirm" autocomplete="off">${this.t(copy ? "copyApproval" : both ? "confirmBoth" : "confirm")}</label>
      <button id="back">${this.t(cleanup ? "keep" : copy ? "back" : "cancelReview")}</button><span class="helpTarget"><button class="${copy ? "primary" : "danger"}" id="apply" disabled>${action}</button></span></footer>`;
    const confirm = this.el("confirm"),
      apply = this.el("apply");
    confirm.disabled = !count;
    confirm.onchange = () => {
      apply.disabled = !count || !confirm.checked;
      this.unavailable(apply, count ? "tip_confirm" : "noEligible");
    };
    confirm.onchange();
    this.el("back").onclick = () => this.call("dismiss", { id: p.id });
    this.el("apply").onclick = () =>
      this.call("apply", {
        id: p.id,
        confirm: this.el("confirm").checked,
        confirm_recorder: both && this.el("confirm").checked,
        recorder_no_wait: this.el("noWait")?.checked === true,
      });
  }
}
if (!customElements.get("history-cleaner-panel"))
  customElements.define("history-cleaner-panel", HistoryCleanerPanel);
