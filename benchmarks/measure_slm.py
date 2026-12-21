"""Real local GGUF SLM benchmark via official llama-server binary (or llama-cpp-python).

Measures honestly on the host CPU:
  - model load time (ms)
  - llama-server idle RSS after load (MB)
  - peak RSS during generation (MB)
  - Time To First Token (TTFT, ms)
  - tokens/sec (decode throughput)
  - end-to-end latency (ms)
  - numeric consistency check vs Facts Payload
  - thinking_mode OFF vs ON comparison
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import psutil

ROOT = Path(__file__).resolve().parents[1]

QUERIES: list[dict[str, Any]] = [
    {
        "name": "coolant_p0217_narration",
        "prompt": (
            "User question: Why is the coolant warning on?\n"
            "Verified Facts Payload:\n"
            "- Active DTC: P0217 (Engine Coolant Overtemperature Condition, MAJOR)\n"
            "- Live PIDs: ECT=116.5, RPM=2100, SPEED=60, VPWR=14.0\n"
            "Write 3 short bullets (Verdict, Evidence, Next Step) using ONLY the verified numbers above."
        ),
        "allowed_nums": [217, 116.5, 2100, 60, 14.0, 110, 3],
    },
    {
        "name": "lean_p0171_narration",
        "prompt": (
            "User question: Why is my idle rough?\n"
            "Verified Facts Payload:\n"
            "- Active DTC: P0171 (System Too Lean Bank 1, MINOR)\n"
            "- Live PIDs: SHRTFT1=18.5, LONGFT1=16.0, MAF=2.0, ECT=89.0, RPM=800\n"
            "Write 3 short bullets (Verdict, Evidence, Next Step) using ONLY the verified numbers above."
        ),
        "allowed_nums": [171, 1, 18.5, 16.0, 2.0, 89.0, 800, 3, 15],
    },
    {
        "name": "voltage_p0562_narration",
        "prompt": (
            "User question: Why are my dashboard lights dim?\n"
            "Verified Facts Payload:\n"
            "- Active DTC: P0562 (System Voltage Low, MAJOR)\n"
            "- Live PIDs: VPWR=10.8, RPM=900, SPEED=20, ECT=87.0\n"
            "Write 3 short bullets (Verdict, Evidence, Next Step) using ONLY the verified numbers above."
        ),
        "allowed_nums": [562, 10.8, 900, 20, 87.0, 11.2, 3],
    },
]

NUM_RE = re.compile(r"(?<![A-Za-z_])[-+]?\d+(?:\.\d+)?(?![A-Za-z_])")


def _check_numbers(text: str, allowed: list[float]) -> list[str]:
    bad = []
    for tok in NUM_RE.findall(text):
        try:
            v = float(tok)
        except ValueError:
            continue
        if any(abs(v - a) <= 0.15 or abs(abs(v) - abs(a)) <= 0.15 for a in allowed):
            continue
        bad.append(tok)
    return bad


class ProcPeakRSS:
    def __init__(self, pid: int, interval_s: float = 0.02) -> None:
        self._proc = psutil.Process(pid)
        self._interval = interval_s
        self._stop = threading.Event()
        self.peak_mb = 0.0
        self._t: threading.Thread | None = None

    def _sample(self) -> float:
        try:
            return self._proc.memory_info().rss / (1024 * 1024)
        except psutil.Error:
            return self.peak_mb

    def start(self) -> None:
        self.peak_mb = self._sample()
        self._stop.clear()
        def _loop() -> None:
            while not self._stop.is_set():
                cur = self._sample()
                if cur > self.peak_mb:
                    self.peak_mb = cur
                self._stop.wait(self._interval)
        self._t = threading.Thread(target=_loop, daemon=True)
        self._t.start()

    def stop(self) -> float:
        self._stop.set()
        if self._t:
            self._t.join(timeout=1.0)
        return round(max(self.peak_mb, self._sample()), 2)


def run_benchmark(gguf_path: Path, server_bin: Path, port: int = 18085, n_ctx: int = 2048, max_tokens: int = 180) -> dict[str, Any]:
    threads = max(2, min(8, os.cpu_count() or 2))
    t_load0 = time.perf_counter()
    proc = subprocess.Popen(
        [
            str(server_bin),
            "-m", str(gguf_path),
            "-c", str(n_ctx),
            "-t", str(threads),
            "--port", str(port),
            "--host", "127.0.0.1",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        health_url = f"http://127.0.0.1:{port}/health"
        ready = False
        while time.perf_counter() - t_load0 < 30.0:
            if proc.poll() is not None:
                raise RuntimeError(f"llama-server exited prematurely with code {proc.returncode}")
            try:
                if httpx.get(health_url, timeout=1.0).status_code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.2)
        if not ready:
            raise TimeoutError("llama-server did not become ready within 30s")

        load_ms = round((time.perf_counter() - t_load0) * 1000.0, 2)
        server_ps = psutil.Process(proc.pid)
        idle_after_load_mb = round(server_ps.memory_info().rss / (1024 * 1024), 2)
        overall_peak_mb = idle_after_load_mb

        results: dict[str, list[dict[str, Any]]] = {"thinking_off": [], "thinking_on": []}
        chat_url = f"http://127.0.0.1:{port}/v1/chat/completions"

        for mode_key, think_on in (("thinking_off", False), ("thinking_on", True)):
            for q in QUERIES:
                prefix = "" if think_on else "/no_think\n"
                payload = {
                    "messages": [
                        {"role": "system", "content": "You are AutoSage, a concise offline vehicle diagnostic narrator. Quote ONLY numbers from the Facts Payload."},
                        {"role": "user", "content": f"{prefix}{q['prompt']}"},
                    ],
                    "temperature": 0.2,
                    "max_tokens": max_tokens,
                    "stream": True,
                }
                mon = ProcPeakRSS(proc.pid)
                mon.start()
                t0 = time.perf_counter()
                first_tok_t: float | None = None
                chunks: list[str] = []
                n_chunks = 0
                cpu_before = server_ps.cpu_times()

                with httpx.stream("POST", chat_url, json=payload, timeout=120.0) as resp:
                    resp.raise_for_status()
                    for line in resp.iter_lines():
                        if not line.startswith("data: "):
                            continue
                        data_str = line[6:].strip()
                        if data_str == "[DONE]":
                            break
                        obj = json.loads(data_str)
                        delta = obj["choices"][0].get("delta", {})
                        piece = delta.get("content") or delta.get("reasoning_content") or ""
                        if piece:
                            if first_tok_t is None:
                                first_tok_t = time.perf_counter()
                            chunks.append(piece)
                            n_chunks += 1

                t_end = time.perf_counter()
                cpu_after = server_ps.cpu_times()
                peak_mb = mon.stop()
                overall_peak_mb = max(overall_peak_mb, peak_mb)

                e2e_ms = round((t_end - t0) * 1000.0, 2)
                ttft_ms = round(((first_tok_t or t_end) - t0) * 1000.0, 2)
                decode_s = max(1e-6, t_end - (first_tok_t or t0))
                tok_s = round((max(1, n_chunks - 1) / decode_s) if n_chunks > 1 else 0.0, 2)
                cpu_s = (cpu_after.user - cpu_before.user) + (cpu_after.system - cpu_before.system)
                avg_cpu_pct = round(100.0 * cpu_s / max(1e-6, t_end - t0), 1)
                full_text = "".join(chunks).strip()
                cleaned = re.sub(r"<think>.*?</think>", "", full_text, flags=re.DOTALL).strip()
                bad_nums = _check_numbers(cleaned, q["allowed_nums"])

                results[mode_key].append({
                    "query": q["name"],
                    "ttft_ms": ttft_ms,
                    "e2e_latency_ms": e2e_ms,
                    "streamed_tokens": n_chunks,
                    "gen_tok_s": tok_s,
                    "peak_rss_mb": peak_mb,
                    "cpu_pct_approx": avg_cpu_pct,
                    "number_guard_ok": len(bad_nums) == 0,
                    "ungrounded_numbers": bad_nums,
                    "output_preview": cleaned[:260],
                })

        def _avg(lst: list[dict[str, Any]], k: str) -> float:
            return round(sum(float(x[k]) for x in lst) / max(1, len(lst)), 2)

        return {
            "mode": "LIVE_GGUF_LLAMA_SERVER",
            "host_note": "Measured on Windows 11 x86-64 laptop (Ryzen 7 4800H) — NOT ARM64 Raspberry Pi",
            "model_file": gguf_path.name,
            "model_size_mb": round(gguf_path.stat().st_size / (1024 * 1024), 2),
            "server_binary": server_bin.name,
            "n_ctx": n_ctx,
            "threads": threads,
            "max_tokens": max_tokens,
            "model_load_ms": load_ms,
            "server_idle_rss_after_load_mb": idle_after_load_mb,
            "server_peak_rss_during_gen_mb": overall_peak_mb,
            "voice_stt_tts_measurement": "UNMEASURED (whisper-cli and piper binaries not installed on host)",
            "averages": {
                k: {
                    "avg_ttft_ms": _avg(v, "ttft_ms"),
                    "avg_e2e_latency_ms": _avg(v, "e2e_latency_ms"),
                    "avg_gen_tok_s": _avg(v, "gen_tok_s"),
                    "avg_streamed_tokens": _avg(v, "streamed_tokens"),
                    "number_guard_pass_rate_pct": round(100.0 * sum(1 for x in v if x["number_guard_ok"]) / len(v), 1),
                }
                for k, v in results.items()
            },
            "queries": results,
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="models/Qwen3-0.6B-Q4_K_M.gguf")
    parser.add_argument("--server", default="tools/llama.cpp/llama-server.exe")
    parser.add_argument("--out", default="benchmarks/live_qwen3_0_6b_results.json")
    args = parser.parse_args()

    res = run_benchmark(ROOT / args.model, ROOT / args.server)
    out_path = ROOT / args.out
    out_path.write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
