"""Combined Eco-tier runtime + llama-server benchmark (aligned with config/profiles.yaml).

Measures actual app (FastAPI + SQLite FTS5 + RollingAnomalyDetector) AND llama-server
(Qwen3-0.6B-Q4_K_M.gguf) running TOGETHER using the exact Eco context_length from
config/profiles.yaml. Strictly separates measured laptop numbers from ARM64 Pi estimates.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import psutil
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.main import create_app


def main() -> None:
    cfg = yaml.safe_load((ROOT / "config/profiles.yaml").read_text(encoding="utf-8"))
    eco_ctx = int(cfg["profiles"]["eco"]["slm"]["context_length"])
    eco_think = bool(cfg["profiles"]["eco"]["slm"]["thinking_mode_default"])

    tmp = tempfile.mkdtemp(prefix="autosage_comb_")
    app = create_app(
        mode="replay",
        profile_override="eco",
        db_path=Path(tmp) / "combined.db",
        csv_path=ROOT / "data/runtime/replay_ved_apache2.csv",
        enable_background_loop=False,
    )
    mm = app.state.vgpt.model_manager
    # Keep llama-server warm during the 3-query measurement so we observe true combined peak RSS
    mm.profile.memory_strategy = "warm_slm"

    from fastapi.testclient import TestClient

    app_proc = psutil.Process(os.getpid())
    with TestClient(app) as client:
        # 1. Idle app RSS BEFORE loading SLM
        app_idle_mb = round(app_proc.memory_info().rss / (1024 * 1024), 2)

        # 2. Record minor P0171 so real SLM narration path runs (not fixed warning)
        app.state.vgpt.db.insert_telemetry({"RPM": 820.0, "SPEED": 0.0, "ECT": 89.0, "VPWR": 14.0, "SHRTFT1": 18.5, "LONGFT1": 16.0})
        app.state.vgpt.db.record_dtc("P0171", status="ACTIVE", meaning="System Too Lean (Bank 1)", domain="Powertrain", severity="MINOR")

        peak_combined_mb = app_idle_mb
        slm_pid = None
        stop_ev = threading.Event()

        def _monitor() -> None:
            nonlocal peak_combined_mb, slm_pid
            while not stop_ev.is_set():
                total = app_proc.memory_info().rss
                proc_s = mm._llama_server_proc
                if proc_s is not None and proc_s.poll() is None:
                    slm_pid = proc_s.pid
                    try:
                        total += psutil.Process(proc_s.pid).memory_info().rss
                    except psutil.Error:
                        pass
                mb = total / (1024 * 1024)
                if mb > peak_combined_mb:
                    peak_combined_mb = mb
                stop_ev.wait(0.03)

        t = threading.Thread(target=_monitor, daemon=True)
        t.start()
        try:
            queries = [
                "Why is my idle rough?",
                "What does P0171 mean for my current fuel trims?",
                "What should I inspect first for this lean condition?",
            ]
            runs: list[dict[str, Any]] = []
            for q in queries:
                t0 = time.perf_counter()
                resp = client.post("/api/chat", json={"query": q})
                dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                data = resp.json()
                runs.append({
                    "query": q,
                    "mode": data.get("mode"),
                    "backend": data.get("llm_meta", {}).get("backend"),
                    "thinking_mode": data.get("thinking_mode"),
                    "number_guard_fallback": data.get("number_guard_fallback"),
                    "rejected_reasons": data.get("llm_meta", {}).get("number_guard_rejected", []),
                    "e2e_ms": dt_ms,
                })
        finally:
            stop_ev.set()
            t.join(timeout=1.0)
            slm_rss_mb = 0.0
            if mm._llama_server_proc is not None and mm._llama_server_proc.poll() is None:
                try:
                    slm_rss_mb = round(psutil.Process(mm._llama_server_proc.pid).memory_info().rss / (1024 * 1024), 2)
                except psutil.Error:
                    pass
            mm.release_stage("slm")

    app_post_mb = round(app_proc.memory_info().rss / (1024 * 1024), 2)
    out = {
        "mode": "COMBINED_APP_PLUS_LLAMA_SERVER_MEASURED",
        "host": "Windows 11 x86-64 laptop (Ryzen 7 4800H) — NOT ARM64 Raspberry Pi",
        "eco_config_context_length": eco_ctx,
        "eco_config_thinking_mode_default": eco_think,
        "app_idle_rss_before_slm_mb": app_idle_mb,
        "app_rss_with_testclient_mb": app_post_mb,
        "llama_server_rss_mb": slm_rss_mb,
        "peak_combined_app_plus_slm_rss_mb": round(peak_combined_mb, 2),
        "raspberry_pi_2gb_estimate_note": (
            "ESTIMATED ONLY (not measured on ARM64 hardware): ~1,000-1,150 MB combined RSS at n_ctx=2048 "
            "leaves ~850-1,000 MB for Linux OS + Chromium kiosk (<150 MB) + page cache on a 2 GB Pi; "
            "recommend testing n_ctx=512-1024 and quantized KV cache (-ctk q8_0) on physical Pi."
        ),
        "queries": runs,
    }
    out_path = ROOT / "benchmarks/combined_eco_measurement.json"
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
