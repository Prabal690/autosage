"""Whole-application workload benchmark (FastAPI + SQLite + Replay + Diagnostics + FTS5 + SLM + Guard + WS).

Invoked identically by:
  - Linux Docker cgroup benchmark (`docker/bench_matrix.sh`)
  - Windows Job Object benchmark (`benchmarks/bench_matrix.py`)

Measures the FULL process tree (Python FastAPI backend + child llama-server.exe if spawned).
Does NOT silently substitute template responses when SLM mode is requested — records exact
actual backend (`llama_server` vs `offline_template` fallback reason) on every query.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import psutil
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.ai.model_manager import detect_effective_resources
from src.main import create_app


def _process_tree_rss_mb(root_pid: int) -> float:
    total = 0
    try:
        parent = psutil.Process(root_pid)
        total += parent.memory_info().rss
        for ch in parent.children(recursive=True):
            try:
                total += ch.memory_info().rss
            except psutil.Error:
                pass
    except psutil.Error:
        pass
    return round(total / (1024.0 * 1024.0), 2)


def run_workload(
    case: str,
    profile: str,
    mem_label: str,
    cpu_label: str,
    port: int,
    repeats: int = 3,
    allow_slm: bool = True,
) -> dict[str, Any]:
    eff = detect_effective_resources()
    t_start0 = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="autosage_wbench_") as tmp:
        db_path = Path(tmp) / "wbench.db"
        app = create_app(
            mode="replay",
            profile_override=profile,
            db_path=db_path,
            enable_background_loop=False,
        )
        state = app.state.vgpt
        # Force deterministic port isolation for child llama-server
        state.model_manager._llama_server_port = port + 500
        if not allow_slm:
            state.model_manager.profile.slm_enabled = False
            state.model_manager.profile.memory_strategy = "template_only"

        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
        server = uvicorn.Server(config)
        t_srv = threading.Thread(target=server.run, daemon=True)
        t_srv.start()

        deadline = time.perf_counter() + 20.0
        ready = False
        while time.perf_counter() < deadline:
            try:
                if httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1.0).status_code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.15)
        startup_ms = round((time.perf_counter() - t_start0) * 1000.0, 2)
        if not ready:
            server.should_exit = True
            return {"case": case, "status": "STARTUP_TIMEOUT", "startup_ms": startup_ms}

        my_pid = os.getpid()
        idle_tree_rss_mb = _process_tree_rss_mb(my_pid)
        peak_tree_rss_mb = idle_tree_rss_mb
        stop_mon = threading.Event()

        def _monitor() -> None:
            nonlocal peak_tree_rss_mb
            while not stop_mon.is_set():
                r = _process_tree_rss_mb(my_pid)
                if r > peak_tree_rss_mb:
                    peak_tree_rss_mb = r
                stop_mon.wait(0.05)

        mt = threading.Thread(target=_monitor, daemon=True)
        mt.start()

        try:
            # 1. Telemetry replay + diagnostics + SQLite trend + FTS5 + UI fetch
            t_tick0 = time.perf_counter()
            n_ticks = 60
            for _ in range(n_ticks):
                state.process_one_tick()
            tick_elapsed_s = max(1e-4, time.perf_counter() - t_tick0)
            telemetry_rate = round(n_ticks / tick_elapsed_s, 1)

            sql_latencies = []
            for _ in range(20):
                tq = time.perf_counter()
                httpx.get(f"http://127.0.0.1:{port}/api/trends?pid=RPM&days=14", timeout=5.0).raise_for_status()
                sql_latencies.append((time.perf_counter() - tq) * 1000.0)

            ui_ok = httpx.get(f"http://127.0.0.1:{port}/", timeout=5.0).status_code == 200
            metrics_resp = httpx.get(f"http://127.0.0.1:{port}/api/system/metrics", timeout=5.0).json()

            # 2. Real end-to-end /api/chat diagnostic query (repeats times)
            queries = [
                "What is the current health status of the vehicle?",
                "Check RPM and airflow readings.",
                "What does DTC P0171 mean?",
            ]
            chat_latencies = []
            backends = []
            fallback_reasons = []
            guard_hits = 0
            success_count = 0
            c0 = psutil.Process(my_pid).cpu_times()
            t_chat_all0 = time.perf_counter()

            for i in range(repeats):
                q = queries[i % len(queries)]
                t0 = time.perf_counter()
                try:
                    resp = httpx.post(
                        f"http://127.0.0.1:{port}/api/chat",
                        json={"query": q},
                        timeout=120.0,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    chat_latencies.append((time.perf_counter() - t0) * 1000.0)
                    meta = data.get("llm_meta") or {}
                    backends.append(str(meta.get("backend") or data.get("mode") or "unknown"))
                    if meta.get("fallback_reason"):
                        fallback_reasons.append(str(meta.get("fallback_reason")))
                    if data.get("number_guard_fallback"):
                        guard_hits += 1
                    success_count += 1
                except Exception as exc:
                    fallback_reasons.append(f"HTTP_ERR:{exc}")

            wall_chat_s = max(1e-4, time.perf_counter() - t_chat_all0)
            c1 = psutil.Process(my_pid).cpu_times()
            py_cpu_pct = round(100.0 * ((c1.user - c0.user) + (c1.system - c0.system)) / wall_chat_s, 1)

            lat_sorted = sorted(chat_latencies) if chat_latencies else [0.0]
            p95 = lat_sorted[min(len(lat_sorted) - 1, int(round(0.95 * (len(lat_sorted) - 1))))]

            return {
                "case": case,
                "status": "OK" if success_count == repeats else "PARTIAL",
                "enforced_mem_label": mem_label,
                "enforced_cpu_label": cpu_label,
                "detected_limit_gb": eff.effective_ram_limit_gb,
                "detected_limit_source": eff.limit_source,
                "is_env_override": eff.is_env_override,
                "detected_cpu_quota": eff.effective_cpu_quota,
                "selected_profile": metrics_resp.get("profile"),
                "model": f"{metrics_resp.get('model_name')} ({metrics_resp.get('quant')})",
                "context_length": metrics_resp.get("context_length"),
                "threads": metrics_resp.get("threads"),
                "cpu_only_enforced": metrics_resp.get("cpu_only_enforced", True),
                "startup_ms": startup_ms,
                "ui_served_ok": ui_ok,
                "idle_tree_rss_mb": idle_tree_rss_mb,
                "peak_tree_rss_mb": peak_tree_rss_mb,
                "telemetry_rate_rows_s": telemetry_rate,
                "avg_sql_trend_api_ms": round(statistics.mean(sql_latencies), 2),
                "repeats": repeats,
                "queries_succeeded": success_count,
                "cold_query_ms": round(chat_latencies[0], 2) if chat_latencies else None,
                "avg_query_ms": round(statistics.mean(chat_latencies), 2) if chat_latencies else None,
                "median_query_ms": round(statistics.median(chat_latencies), 2) if chat_latencies else None,
                "p95_query_ms": round(p95, 2) if chat_latencies else None,
                "py_cpu_pct": py_cpu_pct,
                "actual_backends": backends,
                "fallback_reasons": list(dict.fromkeys(fallback_reasons)),
                "guard_fallback_hits": guard_hits,
            }
        finally:
            stop_mon.set()
            mt.join(timeout=1.0)
            state.model_manager.release_stage("slm")
            server.should_exit = True
            t_srv.join(timeout=4.0)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--case", default="native_whole_app")
    p.add_argument("--profile", default="eco")
    p.add_argument("--mem-label", default="unconstrained")
    p.add_argument("--cpu-label", default="unconstrained")
    p.add_argument("--port", type=int, default=18200)
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--out", default="")
    args = p.parse_args()

    res = run_workload(
        case=args.case,
        profile=args.profile,
        mem_label=args.mem_label,
        cpu_label=args.cpu_label,
        port=args.port,
        repeats=args.repeats,
    )
    txt = json.dumps(res, indent=2)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(txt, encoding="utf-8")
    print(txt)


if __name__ == "__main__":
    main()
