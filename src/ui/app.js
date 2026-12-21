(() => {
  const VIEWS = {
    live: "Live Dashboard",
    assistant: "Diagnostic Assistant",
    analytics: "Historical Analytics",
    anomalies: "Anomaly Log",
    settings: "Settings & System Status",
  };

  const navItems = Array.from(document.querySelectorAll(".nav-item"));
  const viewEls = Array.from(document.querySelectorAll(".view"));
  const pageTitle = document.getElementById("page-title");

  function switchView(name) {
    if (!VIEWS[name]) return;
    pageTitle.textContent = VIEWS[name];
    navItems.forEach((b) => b.classList.toggle("active", b.dataset.view === name));
    viewEls.forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
    if (name === "analytics") loadTrend();
    if (name === "anomalies") loadHistory();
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

  function applyTelemetry(data) {
    if (!data || !data.snapshot) return;
    const s = data.snapshot;
    const tri = data.triage || { severity: "NORMAL", pill_color: "green", summary: "Nominal" };
    const sys = data.system || {};

    document.getElementById("sb-mode").textContent = (sys.mode || "replay").toUpperCase();
    document.getElementById("sb-profile").textContent = (sys.profile || "eco").toUpperCase();
    const banner = document.getElementById("source-banner");
    if (sys.mode === "replay") {
      banner.textContent = sys.active_fault
        ? `SIMULATED FAULT ACTIVE (${String(sys.active_fault.fault_type).toUpperCase()}) — REPLAY ONLY`
        : "DEMONSTRATION REPLAY — NO REAL VEHICLE CONNECTED";
    } else {
      banner.textContent = `${String(sys.mode).toUpperCase()} MONITORING — READ-ONLY`;
    }

    const pill = document.getElementById("global-health-pill");
    const color = tri.pill_color || "slate";
    pill.className = `health-pill pill-${color}`;
    document.getElementById("global-health-text").textContent = tri.severity || "INSUFFICIENT";
    document.getElementById("live-health-summary").textContent = tri.summary || tri.display_status || "Diagnostic evidence unavailable";
    const covEl = document.getElementById("live-coverage");
    if (covEl && tri.sensors_expected) {
      covEl.textContent = `${tri.sensors_present ?? 0} / ${tri.sensors_expected} core`;
    }
    document.getElementById("live-op-state").textContent = s.operating_state || s.engine_state || "UNKNOWN";
    document.getElementById("live-warmup").textContent = s.suppress_anomalies
      ? `ACTIVE (${Math.ceil(s.warmup_remaining_s || 0)}s left)`
      : "COMPLETE";
    document.getElementById("live-freshness").textContent = sys.data_stale ? "STALE" : "FRESH";

    Object.keys(PID_MAX).forEach((pid) => setPid(pid, s[pid]));

    const cardEct = document.getElementById("card-ect");
    cardEct.classList.toggle("crit", s.ECT != null && Number(s.ECT) > 110);
    cardEct.classList.toggle("warn", s.ECT != null && Number(s.ECT) > 105 && Number(s.ECT) <= 110);

    const cardVpwr = document.getElementById("card-vpwr");
    cardVpwr.classList.toggle("crit", s.VPWR != null && (Number(s.VPWR) < 11.2 || Number(s.VPWR) > 15.6));
    cardVpwr.classList.toggle("warn", s.VPWR != null && Number(s.VPWR) >= 11.2 && Number(s.VPWR) < 11.8);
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
  pauseBtn.addEventListener("click", async () => {
    isPaused = !isPaused;
    const res = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paused: isPaused }),
    });
    const out = await res.json();
    isPaused = Boolean(out.paused);
    pauseBtn.textContent = isPaused ? "Resume Stream" : "Pause Stream";
  });

  // Diagnostic Assistant
  const chatForm = document.getElementById("chat-form");
  const chatInput = document.getElementById("chat-input");
  const histBox = document.getElementById("assistant-history");

  function esc(str) {
    return String(str).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));
  }

  async function askAssistant(query) {
    if (!query.trim()) return;
    const badge = document.getElementById("assist-backend-badge");
    badge.textContent = "ANALYZING...";
    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query }),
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
    const epistemicTag = data.mode === "FIXED_SAFETY_WARNING"
      ? "FIXED SAFETY RULE"
      : data.mode === "ABSTENTION"
        ? "INSUFFICIENT EVIDENCE"
        : "OBSERVATIONS + POSSIBLE EXPLANATION (NOT CONFIRMED FAULT)";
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
          <span class="badge badge-muted">${esc(epistemicTag)}</span>
          ${data.dtc_code ? `<span class="badge badge-muted">${esc(data.dtc_code)}</span>` : ""}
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
  document.querySelectorAll(".chip-btn").forEach((b) => b.addEventListener("click", () => askAssistant(b.dataset.q)));

  // Historical Analytics
  async function loadTrend() {
    const pid = document.getElementById("trend-pid").value;
    const days = document.getElementById("trend-days").value;
    const res = await fetch(`/api/trends?pid=${encodeURIComponent(pid)}&days=${encodeURIComponent(days)}`);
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

  // Anomaly & DTC Log
  async function loadHistory() {
    const res = await fetch("/api/history");
    const data = await res.json();
    const atb = document.getElementById("anomaly-tbody");
    const anoms = data.anomalies || [];
    atb.innerHTML = anoms.length
      ? anoms.map((a) => {
          const sev = String(a.severity || "MINOR").toUpperCase();
          const sevCls = sev === "MAJOR" ? "badge-crit" : "badge-warn";
          const isInj = Boolean(a.snapshot?.is_injected);
          const srcTag = isInj ? `<span class="badge badge-warn">INJECTED SIM</span>` : `<span class="badge badge-info">REPLAY</span>`;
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
      : `<tr><td colspan="6" class="muted center">No anomalies logged yet.</td></tr>`;

    const dtb = document.getElementById("dtc-tbody");
    const dtcs = data.dtc_history || [];
    dtb.innerHTML = dtcs.length
      ? dtcs.map((d) => `<tr>
          <td class="mono"><strong>${esc(d.code)}</strong></td>
          <td><span class="badge badge-muted">${esc(d.status)}</span></td>
          <td><span class="badge ${d.severity === "MAJOR" ? "badge-crit" : "badge-warn"}">${esc(d.severity)}</span></td>
          <td>${esc(d.meaning || "")}</td>
          <td class="mono">${esc(String(d.detected_at || "").slice(0, 19).replace("T", " "))}</td>
        </tr>`).join("")
      : `<tr><td colspan="5" class="muted center">No DTCs recorded.</td></tr>`;
  }
  document.getElementById("btn-refresh-history").addEventListener("click", loadHistory);

  // Settings & System Status
  async function loadSystemMetrics() {
    const res = await fetch("/api/system/metrics");
    const m = await res.json();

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
      ["Effective RAM Limit", `${m.system_ram_gb} GB (${m.limit_source}${m.is_env_override ? ", OVERRIDE" : ""})`],
      ["Available RAM", `${m.available_ram_gb} GB / ${m.host_total_ram_gb} GB`],
      ["CPU Allocation", `${m.effective_cpu_quota} / ${m.host_cpu_count} cores (${m.cpu_only_enforced ? "CPU-only -ngl 0" : "accel"})`],
      ["Model / Quant", `${m.model_name} (${m.quant})`],
      ["Inference Mode", m.slm_enabled ? `${m.memory_strategy} (${m.context_length} ctx / ${m.threads}t)` : "template_only (no SLM)"],
      ["GGUF / llama-server", `${m.gguf_found ? "GGUF OK" : "No GGUF"} · ${m.llama_server_found ? "Server OK" : "No Server"}`],
      ["SLM Fits Budget", m.slm_fits ? "Yes" : `No (${m.slm_fit_reason})`],
      ["Offline Voice", voiceLabel],
      ["Telemetry Source", m.current_replay_source || m.mode],
    ];
    document.getElementById("sys-kv-grid").innerHTML = kvs
      .map(([k, v]) => `<div class="kv-item"><div class="kv-k">${esc(k)}</div><div class="kv-v mono">${esc(v)}</div></div>`)
      .join("");

    const selReplay = document.getElementById("sel-replay");
    selReplay.innerHTML = (m.replay_options || [])
      .map((opt) => `<option value="${esc(opt)}" ${String(m.current_replay_source || "").endsWith(opt) ? "selected" : ""}>${esc(opt)}</option>`)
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
    loadSystemMetrics();
  });

  document.querySelectorAll(".btn-fault").forEach((btn) => {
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
