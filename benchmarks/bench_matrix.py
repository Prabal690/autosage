"""Whole-application OS-level Windows Job Object + CPU affinity benchmark matrix.

NOTE: Docker is not installed and WSL2 has no installed Linux distro on this host.
This script wraps the COMPLETE AutoSage application (FastAPI + SQLite + Replay +
RollingAnomalyDetector + FTS5 + Qwen3-0.6B via llama-server -ngl 0 + Guard + UI)
inside real Windows Kernel Job Object hard memory limits (JOB_OBJECT_LIMIT_JOB_MEMORY)
and OS process CPU affinity masks. Results are honestly labeled as Windows Kernel Job
Object results — NOT virtual machines, NOT Linux Docker cgroups, NOT ARM64 Pi.
"""

from __future__ import annotations

import csv
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

import psutil

ROOT = Path(__file__).resolve().parents[1]
PY_EXE = sys.executable

JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JobObjectExtendedLimitInformation = 9
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _create_memory_job(limit_mb: int) -> Any:
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_JOB_MEMORY
    info.JobMemoryLimit = int(limit_mb) * 1024 * 1024
    if not kernel32.SetInformationJobObject(
        job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)
    ):
        kernel32.CloseHandle(job)
        return None
    return job


def _assign_process_to_job(job: Any, pid: int) -> bool:
    if not job:
        return False
    hproc = kernel32.OpenProcess(0x0100 | 0x0001, False, pid)
    if not hproc:
        return False
    try:
        return bool(kernel32.AssignProcessToJobObject(job, hproc))
    finally:
        kernel32.CloseHandle(hproc)


def _query_job_peak_mb(job: Any) -> float | None:
    if not job:
        return None
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    ret = wintypes.DWORD(0)
    ok = kernel32.QueryInformationJobObject(
        job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(ret)
    )
    if not ok:
        return None
    return round(info.PeakJobMemoryUsed / (1024.0 * 1024.0), 2)


def _tree_rss_mb(pid: int) -> float:
    tot = 0
    try:
        p = psutil.Process(pid)
        tot += p.memory_info().rss
        for ch in p.children(recursive=True):
            try:
                tot += ch.memory_info().rss
            except psutil.Error:
                pass
    except psutil.Error:
        pass
    return round(tot / (1024.0 * 1024.0), 2)


def run_case(
    name: str,
    mem_gb: float | None,
    cpu_count: int | None,
    profile: str,
    port: int,
    repeats: int = 3,
) -> dict[str, Any]:
    mem_label = f"{mem_gb}GB" if mem_gb is not None else "unconstrained"
    cpu_label = f"{cpu_count}c" if cpu_count is not None else "unconstrained"
    with tempfile.TemporaryDirectory(prefix="autosage_bm_") as tmp:
        out_json = Path(tmp) / f"{name}.json"
        job = _create_memory_job(int(mem_gb * 1024)) if mem_gb is not None else None
        env = dict(os.environ)
        env.pop("AUTOSAGE_MEM_LIMIT_GB", None)
        env.pop("AUTOSAGE_CPU_LIMIT", None)
        if cpu_count is not None:
            env["AUTOSAGE_CPU_LIMIT"] = str(cpu_count)

        cmd = [
            PY_EXE, str(ROOT / "benchmarks" / "whole_app_workload.py"),
            "--case", name,
            "--profile", profile,
            "--mem-label", mem_label,
            "--cpu-label", cpu_label,
            "--port", str(port),
            "--repeats", str(repeats),
            "--out", str(out_json),
        ]
        proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assigned = _assign_process_to_job(job, proc.pid) if job else False
        if cpu_count is not None:
            try:
                psutil.Process(proc.pid).cpu_affinity(list(range(min(cpu_count, os.cpu_count() or cpu_count))))
            except Exception:
                pass

        peak_obs_mb = 0.0
        stop_ev = threading.Event()
        def _mon() -> None:
            nonlocal peak_obs_mb
            while not stop_ev.is_set():
                r = _tree_rss_mb(proc.pid)
                if r > peak_obs_mb:
                    peak_obs_mb = r
                stop_ev.wait(0.05)
        mt = threading.Thread(target=_mon, daemon=True)
        mt.start()
        try:
            _, stderr = proc.communicate(timeout=180)
        except subprocess.TimeoutExpired:
            proc.kill()
            _, stderr = proc.communicate()
            return {"case": name, "status": "TIMEOUT", "mem_label": mem_label, "cpu_label": cpu_label, "job_assigned": assigned}
        finally:
            stop_ev.set()
            mt.join(timeout=1.0)
            job_peak_mb = _query_job_peak_mb(job)
            if job:
                kernel32.CloseHandle(job)

        if out_json.exists():
            data = json.loads(out_json.read_text(encoding="utf-8"))
            data["job_object_assigned"] = assigned
            data["job_peak_commit_mb"] = job_peak_mb
            data["observed_peak_tree_rss_mb"] = peak_obs_mb
            data["exit_code"] = proc.returncode
            return data
        return {
            "case": name,
            "status": "FAILED_OR_OOM",
            "enforced_mem_label": mem_label,
            "enforced_cpu_label": cpu_label,
            "selected_profile": profile,
            "job_object_assigned": assigned,
            "job_peak_commit_mb": job_peak_mb,
            "observed_peak_tree_rss_mb": peak_obs_mb,
            "exit_code": proc.returncode,
            "stderr_tail": (stderr or "")[-400:],
        }


def _save_plots(rows: list[dict[str, Any]], out_dir: Path) -> None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return
    ok_rows = [r for r in rows if r.get("status") in ("OK", "PARTIAL") and r.get("avg_query_ms")]
    if not ok_rows:
        return
    labels = [r["case"] for r in ok_rows]
    peaks = [r.get("observed_peak_tree_rss_mb") or r.get("peak_tree_rss_mb") or 0 for r in ok_rows]
    lats = [r.get("avg_query_ms") or 0 for r in ok_rows]

    fig, axes = plt.subplots(1, 2, figsize=(12, 4.8))
    fig.patch.set_facecolor("#0f141d")
    for ax in axes:
        ax.set_facecolor("#151c27")
        ax.tick_params(colors="#cbd5e1", labelsize=8)
        for sp in ax.spines.values():
            sp.set_color("#334155")
    axes[0].barh(labels, peaks, color="#4ea8de")
    axes[0].set_title("Whole-App Peak Process-Tree RSS (MB)", color="#f1f5f9", fontsize=10)
    axes[0].set_xlabel("MB", color="#cbd5e1")
    axes[1].barh(labels, lats, color="#10b981")
    axes[1].set_title("Avg End-to-End /api/chat Latency (ms)", color="#f1f5f9", fontsize=10)
    axes[1].set_xlabel("ms", color="#cbd5e1")
    plt.tight_layout()
    plt.savefig(out_dir / "whole_app_resource_matrix.png", dpi=140)
    plt.close(fig)


def main() -> None:
    out_dir = ROOT / "reports" / "benchmarks"
    out_dir.mkdir(parents=True, exist_ok=True)

    # Focused memory-scaling (fixed 2c) + CPU-scaling (fixed 4GB) + unconstrained native baseline
    cases = [
        ("min_1gb_2c_minimal",   1.0,  2,    "minimal",     18301),
        ("eco_2gb_2c_eco",       2.0,  2,    "eco",         18302),
        ("bal_4gb_2c_balanced",  4.0,  2,    "balanced",    18303),
        ("perf_8gb_2c_perf",     8.0,  2,    "performance", 18304),
        ("cpu_4gb_1c_balanced",  4.0,  1,    "balanced",    18305),
        ("cpu_4gb_4c_balanced",  4.0,  4,    "balanced",    18306),
        ("cpu_4gb_8c_balanced",  4.0,  8,    "balanced",    18307),
        ("native_unconstrained", None, None, "auto",        18308),
    ]
    results = []
    for name, mem_gb, cpus, profile, port in cases:
        print(f"Running WHOLE-APP {name} (mem={mem_gb}, cpus={cpus}, profile={profile})...", flush=True)
        res = run_case(name, mem_gb, cpus, profile, port, repeats=3)
        results.append(res)
        print(
            f"  -> {res.get('status')} detected={res.get('detected_limit_gb')}GB ({res.get('detected_limit_source')}) "
            f"peak_rss={res.get('observed_peak_tree_rss_mb')}MB avg_chat={res.get('avg_query_ms')}ms "
            f"backends={res.get('actual_backends')}",
            flush=True,
        )

    payload = {
        "benchmark_type": "WHOLE_APPLICATION_WINDOWS_JOB_OBJECT",
        "disclaimer": (
            "Measured on native Windows 11 x86-64 (Ryzen 7 4800H, 8C/16T, 15.42 GB RAM) using OS-level "
            "Windows Kernel Job Objects + CPU affinity masks. NOT a virtual machine, NOT Linux Docker cgroups, "
            "NOT physical ARM64 Raspberry Pi."
        ),
        "cpu_only_enforced": True,
        "swap_note": "Host Windows pagefile active; Job Object limits virtual commit (JOB_OBJECT_LIMIT_JOB_MEMORY).",
        "matrix": results,
    }
    json_path = out_dir / "whole_app_matrix_windows.json"
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    csv_fields = [
        "case", "status", "enforced_mem_label", "enforced_cpu_label",
        "detected_limit_gb", "detected_limit_source", "is_env_override",
        "selected_profile", "context_length", "threads", "startup_ms",
        "observed_peak_tree_rss_mb", "job_peak_commit_mb", "telemetry_rate_rows_s",
        "avg_sql_trend_api_ms", "cold_query_ms", "avg_query_ms", "p95_query_ms",
        "queries_succeeded", "actual_backends", "fallback_reasons",
    ]
    with (out_dir / "whole_app_matrix_windows.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=csv_fields)
        w.writeheader()
        for r in results:
            row = {k: r.get(k) for k in csv_fields}
            row["actual_backends"] = ",".join(r.get("actual_backends") or [])
            row["fallback_reasons"] = "; ".join(r.get("fallback_reasons") or [])
            w.writerow(row)

    _save_plots(results, out_dir)
    print("SAVED:", json_path)


if __name__ == "__main__":
    main()
