(() => {
  const VIEWS = {
    live: "Live Dashboard",
    timeline: "Session Timeline",
    assistant: "Diagnostic Assistant",
    analytics: "Historical Analytics",
    anomalies: "Anomaly Log",
    settings: "Settings & System Status",
  };

  let activeSessionId = null;
  let currentMode = "replay";
  let sessionsCache = [];
  let tlSelectedSessionId = null;
  let tlEventType = "ALL";
  let tlOffset = 0;
  let tlSummary = null;
  const TL_PAGE_SIZE = 40;

  const navItems = Array.from(document.querySelectorAll(".nav-item"));
  const viewEls = Array.from(document.querySelectorAll(".view"));
  const pageTitle = document.getElementById("page-title");

  function esc(str) {
    return String(str ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));
  }

  function switchView(name) {
    if (!VIEWS[name]) return;
    pageTitle.textContent = VIEWS[name];
    navItems.forEach((b) => b.classList.toggle("active", b.dataset.view === name));
    viewEls.forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
    if (name === "timeline") refreshSessionsAndTimeline();
    if (name === "analytics") refreshSessionSelectors().then(loadTrend);
    if (name === "anomalies") refreshSessionSelectors().then(loadHistory);
    if (name === "settings") loadSystemMetrics();
  }

  navItems.forEach((b) => b.addEventListener("click", () => switchView(b.dataset.view)));

  // Format numeric measurement strictly: null/undefined => explicit "N/A" (NEVER fabricated 0)
  const PID_MAX = {
    RPM: 6500, SPEED: 180, ECT: 130, IAT: 90, OAT: 60,
    LOAD_PCT: 100, MAF: 120, FUEL_RATE: 30, VPWR: 16,
    SHRTFT1: 30, LONGFT1: 30, MAP: 150,
  };
  const PID_DEC = {
    RPM: 0, SPEED: 1, ECT: 1, IAT: 1, OAT: 1,
    LOAD_PCT: 1, MAF: 2, FUEL_RATE: 2, VPWR: 2,
    SHRTFT1: 1, LONGFT1: 1, MAP: 1,
  };

  function setPid(pid, value) {
    const valEl = document.getElementById(`val-${pid}`);
    const barEl = document.getElementById(`bar-${pid}`);
    if (!valEl) return;
    if (value === null || value === undefined || Number.isNaN(Number(value))) {
      valEl.textContent = "N/A";
      valEl.classList.add("na");
      if (barEl) barEl.style.width = "0%";
      return;
    }
    const n = Number(value);
    valEl.textContent = n.toFixed(PID_DEC[pid] ?? 1);
    valEl.classList.remove("na");
    if (barEl && PID_MAX[pid]) {
      const pct = Math.max(0, Math.min(100, (Math.abs(n) / PID_MAX[pid]) * 100));
      barEl.style.width = `${pct.toFixed(1)}%`;
    }
  }

  function formatFreshnessLabel(sys, tri) {
    const cs = sys.connection_state || (sys.connected === false ? "DISCONNECTED" : sys.data_stale ? "CONNECTED_STALE" : "CONNECTED_FRESH");
    if (cs === "DISCONNECTED") return "DISCONNECTED";
    if (cs === "CONNECTED_STALE") {
      const nStale = (sys.stale_pids || []).length;
      return nStale ? `CONNECTED · STALE (${nStale} expired)` : "CONNECTED · STALE";
    }
    if (tri.severity === "LIMITED" || tri.severity === "INSUFFICIENT") {
      return "CONNECTED · LIMITED";
    }
    return "CONNECTED · FRESH";
  }

  function applyTelemetry(data) {
    if (!data || !data.snapshot) return;
    const s = data.snapshot;
    const tri = data.triage || { severity: "INSUFFICIENT", pill_color: "slate", summary: "Unavailable" };
    const sys = data.system || {};

    currentMode = String(sys.mode || "replay").toLowerCase();
    if (sys.session_id || data.session_id) {
      activeSessionId = sys.session_id || data.session_id;
    }

    document.getElementById("sb-mode").textContent = currentMode.toUpperCase();
    document.getElementById("sb-profile").textContent = (sys.profile || "eco").toUpperCase();
    const banner = document.getElementById("source-banner");
    if (sys.connection_state === "DISCONNECTED") {
      banner.textContent = `${currentMode.toUpperCase()} DISCONNECTED — NO LIVE VEHICLE TELEMETRY`;
    } else if (currentMode === "replay") {
      banner.textContent = sys.active_fault
        ? `SIMULATED FAULT ACTIVE (${String(sys.active_fault.fault_type).toUpperCase()}) — REPLAY ONLY`
        : "DEMONSTRATION REPLAY — NO REAL VEHICLE CONNECTED";
    } else {
      banner.textContent = sys.data_stale
        ? `${currentMode.toUpperCase()} CONNECTED — STALE TELEMETRY (READ-ONLY)`
        : `${currentMode.toUpperCase()} MONITORING — READ-ONLY`;
    }

    const pill = document.getElementById("global-health-pill");
    pill.className = `health-pill pill-${tri.pill_color || "slate"}`;
    document.getElementById("global-health-text").textContent = tri.severity || "INSUFFICIENT";
    document.getElementById("live-health-summary").textContent = tri.summary || tri.display_status || "Diagnostic evidence unavailable";
    const covEl = document.getElementById("live-coverage");
    if (covEl && tri.sensors_expected) {
      covEl.textContent = `${tri.sensors_present ?? 0} / ${tri.sensors_expected} core`;
    }
    document.getElementById("live-op-state").textContent = s.operating_state || s.engine_state || "UNKNOWN";
    document.getElementById("live-warmup").textContent = s.suppress_anomalies
      ? `ACTIVE (${Math.ceil(s.warmup_remaining_s || 0)}s left)`
      : (sys.connection_state === "DISCONNECTED" ? "N/A" : "COMPLETE");
    document.getElementById("live-freshness").textContent = formatFreshnessLabel(sys, tri);
    const liveSessEl = document.getElementById("live-session-label");
    if (liveSessEl) liveSessEl.textContent = activeSessionId || "--";
    const dtcStatusEl = document.getElementById("live-dtc-read-status");
    if (dtcStatusEl) dtcStatusEl.textContent = String(sys.dtc_read_status || "unknown").toUpperCase();

    Object.keys(PID_MAX).forEach((pid) => setPid(pid, s[pid]));

    const cardEct = document.getElementById("card-ect");
    cardEct.classList.toggle("crit", !sys.data_stale && s.ECT != null && Number(s.ECT) > 110);
    cardEct.classList.toggle("warn", !sys.data_stale && s.ECT != null && Number(s.ECT) > 105 && Number(s.ECT) <= 110);

    const cardVpwr = document.getElementById("card-vpwr");
    cardVpwr.classList.toggle("crit", !sys.data_stale && s.VPWR != null && (Number(s.VPWR) < 11.2 || Number(s.VPWR) > 15.6));
    cardVpwr.classList.toggle("warn", !sys.data_stale && s.VPWR != null && Number(s.VPWR) >= 11.2 && Number(s.VPWR) < 11.8);

    const wtBar = document.getElementById("tl-walkthrough-bar");
    if (wtBar) wtBar.classList.toggle("hidden", currentMode !== "replay");
  }

  // WebSocket Stream
  function connectWS() {
    const connBadge = document.getElementById("sb-conn");
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    ws.onopen = () => { connBadge.textContent = "LIVE"; connBadge.className = "badge badge-ok"; };
    ws.onmessage = (ev) => {
      try { applyTelemetry(JSON.parse(ev.data)); } catch (_) {}
    };
    ws.onclose = () => {
      connBadge.textContent = "RETRYING";
      connBadge.className = "badge badge-warn";
      setTimeout(connectWS, 1500);
    };
  }
  connectWS();

  // Initial health fetch
  fetch("/api/health").then((r) => r.json()).then(applyTelemetry).catch(() => {});

  // Pause / Resume Stream
  const pauseBtn = document.getElementById("btn-pause-toggle");
  let isPaused = false;
  async function togglePause() {
    isPaused = !isPaused;
    const res = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paused: isPaused }),
    });
    const out = await res.json();
    isPaused = Boolean(out.paused);
    pauseBtn.textContent = isPaused ? "Resume Stream" : "Pause Stream";
    const tlPause = document.getElementById("btn-tl-pause");
    if (tlPause) tlPause.textContent = isPaused ? "Resume Replay" : "Pause Replay";
  }
  pauseBtn.addEventListener("click", togglePause);
  document.getElementById("btn-tl-pause").addEventListener("click", togglePause);

  // Session selectors helper (shared by Timeline, Analytics, Anomaly Log)
  async function refreshSessionSelectors() {
    const res = await fetch("/api/sessions?limit=50");
    if (!res.ok) return [];
    const data = await res.json();
    sessionsCache = data.sessions || [];
    if (data.active_session_id) activeSessionId = data.active_session_id;
    if (!tlSelectedSessionId || !sessionsCache.some((s) => s.session_id === tlSelectedSessionId)) {
      tlSelectedSessionId = activeSessionId || (sessionsCache[0] && sessionsCache[0].session_id) || null;
    }

    const optsHtml = sessionsCache.map((s) => {
      const tag = s.status === "ACTIVE" ? "ACTIVE" : (s.source_kind === "legacy" ? "LEGACY" : s.status);
      return `<option value="${esc(s.session_id)}">[${esc(tag)}] ${esc(s.display_label)} (${s.telemetry_count} rows)</option>`;
    }).join("");

    ["tl-session-select", "trend-session-select", "hist-session-select"].forEach((id) => {
      const el = document.getElementById(id);
      if (!el) return;
      const prev = el.value;
      el.innerHTML = optsHtml || `<option value="">No sessions</option>`;
      if (id === "tl-session-select" && tlSelectedSessionId) {
        el.value = tlSelectedSessionId;
      } else if (prev && sessionsCache.some((s) => s.session_id === prev)) {
        el.value = prev;
      } else if (activeSessionId) {
        el.value = activeSessionId;
      }
    });
    return sessionsCache;
  }

  // Diagnostic Session Timeline
  function snapshotLabel(origin) {
    if (origin === "ECU_FREEZE_FRAME") return "ECU Freeze Frame (Mode 02)";
    if (origin === "LEGACY_RECORDED_CONTEXT") return "Legacy Recorded Context (pre-v2)";
    if (origin === "AUTOSAGE_OBSERVATION") return "AutoSage Observation Snapshot";
    return "No snapshot recorded";
  }

  async function refreshSessionsAndTimeline() {
    await refreshSessionSelectors();
    if (!tlSelectedSessionId) {
      document.getElementById("tl-summary-grid").innerHTML = `<div class="kv-item"><div class="kv-k">Status</div><div class="kv-v">No sessions recorded</div></div>`;
      return;
    }
    tlOffset = 0;
    await loadTimelineSummaryAndChart();
    await loadTimelineEvents(false);
    updateReportDownloadLink();
  }

  function updateReportDownloadLink() {
    const dl = document.getElementById("btn-tl-download-report");
    if (tlSelectedSessionId) {
      dl.href = `/api/sessions/${encodeURIComponent(tlSelectedSessionId)}/report?format=md`;
      dl.classList.remove("hidden");
    } else {
      dl.classList.add("hidden");
    }
  }

  function selectedRangeEpochs() {
    if (!tlSummary || tlSummary.first_telemetry_epoch == null || tlSummary.last_telemetry_epoch == null) {
      return { start: null, end: null };
    }
    const minEp = Number(tlSummary.first_telemetry_epoch);
    const maxEp = Number(tlSummary.last_telemetry_epoch);
    const span = Math.max(0, maxEp - minEp);
    const p0 = Number(document.getElementById("tl-range-start").value) / 100;
    const p1 = Math.max(p0 + 0.01, Number(document.getElementById("tl-range-end").value) / 100);
    return {
      start: minEp + span * p0,
      end: minEp + span * Math.min(1, p1),
    };
  }

  async function loadTimelineSummaryAndChart() {
    if (!tlSelectedSessionId) return;
    const sumRes = await fetch(`/api/sessions/${encodeURIComponent(tlSelectedSessionId)}`);
    if (!sumRes.ok) return;
    tlSummary = await sumRes.json();

    const startAt = (tlSummary.first_telemetry_at || tlSummary.started_at || "N/A").slice(0, 19).replace("T", " ");
    const endAt = (tlSummary.last_telemetry_at || tlSummary.ended_at || "Active").slice(0, 19).replace("T", " ");
    const kvs = [
      ["Source Kind", String(tlSummary.source_kind || "unknown").toUpperCase()],
      ["Status", tlSummary.status || "UNKNOWN"],
      ["Label", tlSummary.display_label || "--"],
      ["Simulated", tlSummary.is_simulated ? "YES (Replay)" : "NO"],
      ["Time Range (UTC)", `${startAt} → ${endAt}`],
      ["Telemetry Samples", `${tlSummary.telemetry_count} (stale: ${tlSummary.stale_sample_count}, sim: ${tlSummary.simulated_sample_count})`],
      ["Core Coverage", `${tlSummary.core_sensors_present} / ${tlSummary.core_sensors_expected} PIDs`],
      ["Stale / Gap Periods", `${tlSummary.stale_period_count}`],
      ["DTC Events", `${tlSummary.dtc_total}`],
      ["Anomalies", `${tlSummary.anomaly_total}`],
    ];
    document.getElementById("tl-summary-grid").innerHTML = kvs
      .map(([k, v]) => `<div class="kv-item"><div class="kv-k">${esc(k)}</div><div class="kv-v mono">${esc(v)}</div></div>`)
      .join("");

    await loadTimelineChart();
  }

  async function loadTimelineChart() {
    if (!tlSelectedSessionId) return;
    const pid = document.getElementById("tl-chart-pid").value;
    const { start, end } = selectedRangeEpochs();
    const qs = new URLSearchParams({ max_points: "200" });
    if (start != null) qs.set("start_epoch", start.toFixed(3));
    if (end != null) qs.set("end_epoch", end.toFixed(3));

    const res = await fetch(`/api/sessions/${encodeURIComponent(tlSelectedSessionId)}/telemetry?${qs}`);
    const data = await res.json();
    const pts = (data.points || []).filter((p) => p[pid] !== null && p[pid] !== undefined);
    document.getElementById("tl-range-label").textContent =
      `Showing ${data.returned} of ${data.total_in_range} samples (downsample step ${data.downsample_step}x) for ${pid}.`;

    const svg = document.getElementById("tl-svg");
    const empty = document.getElementById("tl-chart-empty");
    if (!pts.length) {
      svg.innerHTML = "";
      empty.classList.remove("hidden");
      return;
    }
    empty.classList.add("hidden");
    const W = 800, H = 180, PAD = 26;
    const vals = pts.map((p) => Number(p[pid]));
    const min = Math.min(...vals), max = Math.max(...vals);
    const span = Math.max(1e-4, max - min);
    const poly = pts.map((p, i) => {
      const x = pts.length === 1 ? W / 2 : PAD + (i / (pts.length - 1)) * (W - PAD * 2);
      const y = H - PAD - ((Number(p[pid]) - min) / span) * (H - PAD * 2);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    }).join(" ");
    const dots = pts.map((p, i) => {
      if (!p.is_injected && !p.data_stale) return "";
      const x = pts.length === 1 ? W / 2 : PAD + (i / (pts.length - 1)) * (W - PAD * 2);
      const y = H - PAD - ((Number(p[pid]) - min) / span) * (H - PAD * 2);
      const color = p.data_stale ? "#94a3b8" : "#e5a00d";
      return `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.2" fill="${color}" />`;
    }).join("");
    svg.innerHTML = `
      <line x1="${PAD}" y1="${PAD}" x2="${W - PAD}" y2="${PAD}" stroke="#232c3b" stroke-dasharray="4 4"/>
      <line x1="${PAD}" y1="${H - PAD}" x2="${W - PAD}" y2="${H - PAD}" stroke="#232c3b"/>
      <text x="6" y="${PAD + 4}" fill="#8b98aa" font-size="11" font-family="ui-monospace, monospace">${max.toFixed(1)}</text>
      <text x="6" y="${H - PAD + 4}" fill="#8b98aa" font-size="11" font-family="ui-monospace, monospace">${min.toFixed(1)}</text>
      <polyline fill="none" stroke="#4ea8de" stroke-width="2.0" points="${poly}" />
      ${dots}`;
  }

  function renderTimelineEventDetails(ev) {
    const d = ev.details || {};
    const parts = [];
    if (d.dtc_source || d.verification_status) {
      parts.push(`<div><strong>DTC Source:</strong> <span class="mono">${esc(d.dtc_source || "unspecified")}</span> · <strong>Verification:</strong> <span class="badge badge-muted">${esc(d.verification_status || "UNVERIFIED")}</span></div>`);
    }
    if (d.snapshot_origin) {
      const obs = d.observation_snapshot || {};
      const chips = Object.entries(obs)
        .filter(([, v]) => v !== null && v !== undefined)
        .map(([k, v]) => `<span class="sensor-chip">${esc(k)}: ${esc(v)}</span>`)
        .join("");
      parts.push(`<div><strong>${esc(snapshotLabel(d.snapshot_origin))}:</strong> ${chips || "<span class=\"muted\">No sensor readings captured</span>"}</div>`);
    }
    if (Array.isArray(d.top_pids) && d.top_pids.length) {
      const drivers = d.top_pids.map((p) => `${p.pid}=${p.value} (z=${p.z_score})`).join(", ");
      parts.push(`<div><strong>Detector Drivers:</strong> <span class="mono">${esc(drivers)}</span></div>`);
    }
    if (d.event_note) {
      parts.push(`<div class="muted"><strong>Note:</strong> ${esc(d.event_note)}</div>`);
    }
    return parts.join("") || `<div class="muted">${esc(ev.summary || "No additional details.")}</div>`;
  }

  async function loadTimelineEvents(append = false) {
    if (!tlSelectedSessionId) return;
    const { start, end } = selectedRangeEpochs();
    const qs = new URLSearchParams({ limit: String(TL_PAGE_SIZE), offset: String(tlOffset) });
    if (tlEventType !== "ALL") qs.set("event_types", tlEventType);
    if (start != null) qs.set("start_epoch", start.toFixed(3));
    if (end != null) qs.set("end_epoch", end.toFixed(3));

    const res = await fetch(`/api/sessions/${encodeURIComponent(tlSelectedSessionId)}/timeline?${qs}`);
    const data = await res.json();
    const listEl = document.getElementById("tl-events-list");
    const events = data.events || [];

    if (!append && !events.length) {
      listEl.innerHTML = `<div class="muted center">No timeline events match the current session and filter.</div>`;
    } else {
      const html = events.map((ev) => {
        const sev = String(ev.severity || "INFO").toUpperCase();
        const sevCls = sev === "MAJOR" ? "badge-crit" : sev === "MINOR" ? "badge-warn" : sev === "LIMITED" ? "badge-muted" : "badge-info";
        const simBadge = ev.is_simulated ? `<span class="badge badge-warn">SIMULATED</span>` : "";
        const tsShort = String(ev.timestamp || "").slice(0, 19).replace("T", " ");
        return `<article class="tl-event">
          <button type="button" class="tl-event-head" data-evid="${esc(ev.event_id)}">
            <div class="tl-event-left">
              <span class="badge badge-muted">${esc(ev.event_type)}</span>
              <span class="badge ${sevCls}">${esc(sev)}</span>
              ${simBadge}
              <span class="tl-event-title">${esc(ev.title)}</span>
            </div>
            <span class="muted mono">${esc(tsShort)}</span>
          </button>
          <div class="tl-event-detail hidden">
            <div>${esc(ev.summary)}</div>
            ${renderTimelineEventDetails(ev)}
          </div>
        </article>`;
      }).join("");
      if (append) {
        listEl.insertAdjacentHTML("beforeend", html);
      } else {
        listEl.innerHTML = html;
      }
      listEl.querySelectorAll(".tl-event-head").forEach((btn) => {
        if (btn.dataset.bound) return;
        btn.dataset.bound = "1";
        btn.addEventListener("click", () => {
          btn.nextElementSibling.classList.toggle("hidden");
        });
      });
    }

    const shown = append ? tlOffset + events.length : events.length;
    document.getElementById("tl-events-count").textContent = `Showing ${shown} of ${data.total} event(s)`;
    const moreBtn = document.getElementById("btn-tl-load-more");
    moreBtn.classList.toggle("hidden", !data.has_more);
  }

  document.getElementById("tl-session-select").addEventListener("change", (e) => {
    tlSelectedSessionId = e.target.value;
    document.getElementById("tl-report-preview").classList.add("hidden");
    document.getElementById("tl-report-meta").textContent = "";
    tlOffset = 0;
    loadTimelineSummaryAndChart();
    loadTimelineEvents(false);
    updateReportDownloadLink();
  });
  document.getElementById("btn-tl-refresh").addEventListener("click", refreshSessionsAndTimeline);
  document.getElementById("tl-chart-pid").addEventListener("change", loadTimelineChart);
  document.getElementById("btn-tl-apply-range").addEventListener("click", () => {
    tlOffset = 0;
    loadTimelineChart();
    loadTimelineEvents(false);
  });
  document.getElementById("btn-tl-load-more").addEventListener("click", () => {
    tlOffset += TL_PAGE_SIZE;
    loadTimelineEvents(true);
  });
  document.querySelectorAll("#tl-filter-row .chip-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#tl-filter-row .chip-btn").forEach((b) => b.classList.remove("active-chip"));
      btn.classList.add("active-chip");
      tlEventType = btn.dataset.evtype;
      tlOffset = 0;
      loadTimelineEvents(false);
    });
  });

  document.getElementById("btn-tl-preview-report").addEventListener("click", async () => {
    if (!tlSelectedSessionId) return;
    const res = await fetch(`/api/sessions/${encodeURIComponent(tlSelectedSessionId)}/report?format=json`);
    if (!res.ok) return;
    const data = await res.json();
    document.getElementById("tl-report-meta").textContent =
      `Included: ${(data.fields_included || []).join(", ")} · Excluded: ${(data.fields_excluded || []).join(", ")}`;
    const pre = document.getElementById("tl-report-preview");
    pre.textContent = data.markdown || "";
    pre.classList.remove("hidden");
  });

  document.getElementById("btn-tl-demo-coolant").addEventListener("click", async () => {
    const res = await fetch("/api/fault/inject", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fault_type: "coolant", intensity: 1.5, duration_ticks: 15 }),
    });
    const out = await res.json();
    if (out.latest) applyTelemetry(out.latest);
    await refreshSessionsAndTimeline();
  });

  document.getElementById("btn-tl-demo-reset").addEventListener("click", async () => {
    const res = await fetch("/api/fault/inject", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fault_type: "clear", intensity: 1.5, duration_ticks: 1 }),
    });
    const out = await res.json();
    if (out.latest) applyTelemetry(out.latest);
    await refreshSessionsAndTimeline();
  });

  // Diagnostic Assistant
  const chatForm = document.getElementById("chat-form");
  const chatInput = document.getElementById("chat-input");
  const histBox = document.getElementById("assistant-history");

  async function askAssistant(query) {
    if (!query.trim()) return;
    const badge = document.getElementById("assist-backend-badge");
    badge.textContent = "ANALYZING...";
    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query, session_id: activeSessionId }),
      });
      const data = await res.json();
      renderDiagCard(query, data);
      const bk = data.llm_meta?.backend || (data.mode === "FIXED_SAFETY_WARNING" ? "FIXED_RULE" : "TEMPLATE");
      badge.textContent = String(bk).toUpperCase();
    } catch (err) {
      badge.textContent = "ERROR";
    }
  }

  function renderDiagCard(query, data) {
    const rawSev = String(data.severity || "NORMAL").toUpperCase();
    const isInsuffAns = /insufficient sensor data/i.test(String(data.answer || ""));
    const sev = (rawSev === "NORMAL" && isInsuffAns) ? "LIMITED" : rawSev;
    const sevCls = sev === "MAJOR" ? "badge-crit" : sev === "MINOR" ? "badge-warn" : (sev === "LIMITED" || sev === "INSUFFICIENT") ? "badge-muted" : "badge-ok";
    const backend = data.llm_meta?.backend
      ? (data.number_guard_fallback ? "TEMPLATE FALLBACK (GUARD)" : String(data.llm_meta.backend).toUpperCase())
      : (data.mode === "FIXED_SAFETY_WARNING" ? "FIXED SAFETY RULE" : "DETERMINISTIC");
    const verBadge = data.verification_status ? `<span class="badge badge-muted">${esc(data.verification_status)}</span>` : "";
    const sensorChips = (data.backing_sensors || [])
      .map((s) => `<span class="sensor-chip">${esc(s.pid)}: ${esc(s.value)}</span>`)
      .join("");
    const card = document.createElement("article");
    card.className = "diag-card";
    card.innerHTML = `
      <div class="dc-head">
        <div class="dc-tags">
          <span class="badge badge-info">${esc(data.mode || "DIAGNOSIS")}</span>
          <span class="badge ${sevCls}">${esc(sev)}</span>
          <span class="badge badge-muted">${esc(backend)}</span>
          ${data.dtc_code ? `<span class="badge badge-muted">${esc(data.dtc_code)}</span>` : ""}
          ${verBadge}
        </div>
        <span class="dc-query">Q: ${esc(query)}</span>
      </div>
      <p class="dc-body">${esc(data.answer || "")}</p>
      ${sensorChips ? `<div class="dc-sensors">${sensorChips}</div>` : ""}`;
    histBox.prepend(card);
  }

  chatForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const q = chatInput.value;
    chatInput.value = "";
    askAssistant(q);
  });
  document.querySelectorAll("#view-assistant .chip-btn").forEach((b) => b.addEventListener("click", () => askAssistant(b.dataset.q)));

  // Historical Analytics
  async function loadTrend() {
    const pid = document.getElementById("trend-pid").value;
    const days = document.getElementById("trend-days").value;
    const sid = document.getElementById("trend-session-select").value || activeSessionId || "";
    const qs = new URLSearchParams({ pid, days });
    if (sid) qs.set("session_id", sid);
    const res = await fetch(`/api/trends?${qs}`);
    const data = await res.json();

    document.getElementById("st-count").textContent = data.count ?? 0;
    document.getElementById("st-min").textContent = data.min != null ? Number(data.min).toFixed(2) : "N/A";
    document.getElementById("st-max").textContent = data.max != null ? Number(data.max).toFixed(2) : "N/A";
    document.getElementById("st-avg").textContent = data.avg != null ? Number(data.avg).toFixed(2) : "N/A";
    document.getElementById("st-delta").textContent = data.delta != null ? Number(data.delta).toFixed(2) : "N/A";

    const svg = document.getElementById("trend-svg");
    const empty = document.getElementById("trend-empty");
    const pts = (data.series || []).map((p) => Number(p.value));
    if (!pts.length) {
      svg.innerHTML = "";
      empty.classList.remove("hidden");
      return;
    }
    empty.classList.add("hidden");
    const W = 800, H = 220, PAD = 28;
    const min = Math.min(...pts), max = Math.max(...pts);
    const span = Math.max(1e-4, max - min);
    const poly = pts.map((v, i) => {
      const x = pts.length === 1 ? W / 2 : PAD + (i / (pts.length - 1)) * (W - PAD * 2);
      const y = H - PAD - ((v - min) / span) * (H - PAD * 2);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    }).join(" ");
    svg.innerHTML = `
      <line x1="${PAD}" y1="${PAD}" x2="${W - PAD}" y2="${PAD}" stroke="#232c3b" stroke-dasharray="4 4"/>
      <line x1="${PAD}" y1="${H - PAD}" x2="${W - PAD}" y2="${H - PAD}" stroke="#232c3b"/>
      <text x="6" y="${PAD + 4}" fill="#8b98aa" font-size="11" font-family="ui-monospace, monospace">${max.toFixed(1)}</text>
      <text x="6" y="${H - PAD + 4}" fill="#8b98aa" font-size="11" font-family="ui-monospace, monospace">${min.toFixed(1)}</text>
      <polyline fill="none" stroke="#4ea8de" stroke-width="2.2" points="${poly}" />`;
  }
  document.getElementById("btn-refresh-trend").addEventListener("click", loadTrend);
  document.getElementById("trend-pid").addEventListener("change", loadTrend);
  document.getElementById("trend-days").addEventListener("change", loadTrend);
  document.getElementById("trend-session-select").addEventListener("change", loadTrend);

  // Anomaly & DTC Log
  async function loadHistory() {
    const sid = document.getElementById("hist-session-select").value || activeSessionId || "";
    const qs = sid ? `?session_id=${encodeURIComponent(sid)}` : "";
    const res = await fetch(`/api/history${qs}`);
    const data = await res.json();
    const atb = document.getElementById("anomaly-tbody");
    const anoms = data.anomalies || [];
    atb.innerHTML = anoms.length
      ? anoms.map((a) => {
          const sev = String(a.severity || "MINOR").toUpperCase();
          const sevCls = sev === "MAJOR" ? "badge-crit" : "badge-warn";
          const isInj = Boolean(a.is_simulated || a.snapshot?.is_injected);
          const srcTag = isInj
            ? `<span class="badge badge-warn">SIMULATED</span>`
            : `<span class="badge badge-info">${esc(String(a.source_kind || "UNKNOWN").toUpperCase())}</span>`;
          const ev = (a.top_pids || []).slice(0, 3).map((p) => `${p.pid}=${p.value}`).join(", ");
          return `<tr>
            <td class="mono">${esc(String(a.timestamp || "").slice(11, 19))}</td>
            <td><span class="badge ${sevCls}">${esc(sev)}</span></td>
            <td>${srcTag}</td>
            <td class="mono">${esc(a.engine_state || "N/A")}</td>
            <td class="mono">${esc(ev || "N/A")}</td>
            <td>${esc(a.summary || "")}</td>
          </tr>`;
        }).join("")
      : `<tr><td colspan="6" class="muted center">No anomalies logged for this session.</td></tr>`;

    const dtb = document.getElementById("dtc-tbody");
    const dtcs = data.dtc_history || [];
    dtb.innerHTML = dtcs.length
      ? dtcs.map((d) => `<tr>
          <td class="mono"><strong>${esc(d.code)}</strong>${d.is_simulated ? ` <span class="badge badge-warn">SIM</span>` : ""}</td>
          <td><span class="badge badge-muted">${esc(d.status)}</span></td>
          <td><span class="badge ${d.severity === "MAJOR" ? "badge-crit" : "badge-warn"}">${esc(d.severity)}</span></td>
          <td>${esc(d.meaning || "")}<div class="muted">${esc(d.dtc_source || "unspecified")} · ${esc(d.verification_status || "UNVERIFIED")}</div></td>
          <td class="mono">${esc(snapshotLabel(d.snapshot_origin))}</td>
          <td class="mono">${esc(String(d.detected_at || "").slice(0, 19).replace("T", " "))}</td>
        </tr>`).join("")
      : `<tr><td colspan="6" class="muted center">No DTCs recorded for this session.</td></tr>`;
  }
  document.getElementById("btn-refresh-history").addEventListener("click", loadHistory);
  document.getElementById("hist-session-select").addEventListener("change", loadHistory);

  // Settings & System Status
  async function loadSystemMetrics() {
    const res = await fetch("/api/system/metrics");
    const m = await res.json();
    if (m.session_id) activeSessionId = m.session_id;

    document.getElementById("sel-profile").value = m.auto_selected ? "auto" : (m.profile || "eco");
    document.getElementById("sys-app-rss").textContent = `${m.app_rss_mb} MB`;
    document.getElementById("sys-slm-rss").textContent = `${m.slm_rss_mb} MB`;
    document.getElementById("sys-tot-rss").textContent = `${m.total_rss_mb} MB`;
    document.getElementById("sys-pressure").textContent = `${m.memory_pressure_pct}%`;
    document.getElementById("sys-kb-docs").textContent = m.kb_documents ?? 0;

    const v = m.voice || {};
    const voiceLabel = v.whisper_ready && v.piper_ready
      ? "Whisper + Piper READY (offline)"
      : v.whisper_ready ? "Whisper only"
      : v.piper_ready ? "Piper only"
      : "Unavailable (text-only)";
    const kvs = [
      ["Active Profile", `${String(m.profile).toUpperCase()}${m.auto_selected ? " (auto)" : " (manual)"}`],
      ["Active Session", m.session_id || "--"],
      ["Connection State", m.connection_state || "UNKNOWN"],
      ["DTC Read Status", String(m.dtc_read_status || "unknown").toUpperCase()],
      ["Effective RAM Limit", `${m.system_ram_gb} GB (${m.limit_source}${m.is_env_override ? ", OVERRIDE" : ""})`],
      ["Available RAM", `${m.available_ram_gb} GB / ${m.host_total_ram_gb} GB`],
      ["CPU Allocation", `${m.effective_cpu_quota} / ${m.host_cpu_count} cores (${m.cpu_only_enforced ? "CPU-only -ngl 0" : "accel"})`],
      ["Model / Quant", `${m.model_name} (${m.quant})`],
      ["Inference Mode", m.slm_enabled ? `${m.memory_strategy} (${m.context_length} ctx / ${m.threads}t)` : "template_only (no SLM)"],
      ["GGUF / llama-server", `${m.gguf_found ? "GGUF OK" : "No GGUF"} · ${m.llama_server_found ? "Server OK" : "No Server"}`],
      ["Offline Voice", voiceLabel],
      ["Telemetry Source", m.current_replay_source || m.mode],
    ];
    document.getElementById("sys-kv-grid").innerHTML = kvs
      .map(([k, val]) => `<div class="kv-item"><div class="kv-k">${esc(k)}</div><div class="kv-v mono">${esc(val)}</div></div>`)
      .join("");

    const selReplay = document.getElementById("sel-replay");
    selReplay.innerHTML = (m.replay_options || [])
      .map((opt) => `<option value="${esc(opt)}" ${opt.endsWith(m.current_replay_source || "") ? "selected" : ""}>${esc(opt)}</option>`)
      .join("");
  }

  document.getElementById("btn-apply-profile").addEventListener("click", async () => {
    const profile = document.getElementById("sel-profile").value;
    await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile }),
    });
    loadSystemMetrics();
  });

  document.getElementById("btn-apply-replay").addEventListener("click", async () => {
    const replay_source = document.getElementById("sel-replay").value;
    await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ replay_source }),
    });
    await refreshSessionSelectors();
    tlSelectedSessionId = activeSessionId;
    loadSystemMetrics();
  });

  document.querySelectorAll("#view-settings .btn-fault").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const res = await fetch("/api/fault/inject", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fault_type: btn.dataset.fault, intensity: 1.5, duration_ticks: 25 }),
      });
      const out = await res.json();
      if (out.latest) applyTelemetry(out.latest);
      loadHistory();
    });
  });
})();
