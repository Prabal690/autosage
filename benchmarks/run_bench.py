"""Multi-SLM benchmark suite: keeps LIVE_GGUF results strictly separate from MOCK_NOT_A_BENCHMARK."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional

import psutil

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.ai.agent import ABSTENTION_MESSAGE, VehicleGPTAgent
from src.ai.model_manager import ModelManager
from src.storage.db import Database
from src.storage.rag_indexer import RAGIndexer


@dataclass
class BenchResult:
    model_id: str
    quant: str
    mode: str  # LIVE_GGUF | MOCK_NOT_A_BENCHMARK
    peak_rss_mb: Optional[float]
    pp512_tok_s: Optional[float]
    tg128_tok_s: Optional[float]
    ttft_ms: Optional[float]
    e2e_latency_ms: Optional[float]
    accuracy_pct: Optional[float]
    cases_passed: int
    cases_total: int


BENCH_CASES = [
    {
        "name": "coolant_overheat_p0217",
        "snapshot": {"RPM": 2100.0, "SPEED": 60.0, "ECT": 116.5, "VPWR": 14.0, "SHRTFT1": 1.0, "LONGFT1": 0.5},
        "dtc": ("P0217", "Engine Coolant Overtemperature Condition", "Engine", "MAJOR"),
        "query": "My coolant temperature warning just came on, what is wrong?",
        "expect_abstain": False,
        "expect_keywords": ["P0217", "MAJOR", "116.5"],
    },
    {
        "name": "lean_trim_p0171",
        "snapshot": {"RPM": 800.0, "SPEED": 0.0, "ECT": 89.0, "VPWR": 14.1, "SHRTFT1": 18.5, "LONGFT1": 16.0, "MAF": 2.0},
        "dtc": ("P0171", "System Too Lean (Bank 1)", "Powertrain", "MINOR"),
        "query": "Engine idles rough and hesitates",
        "expect_abstain": False,
        "expect_keywords": ["P0171", "MINOR"],
    },
    {
        "name": "low_voltage_p0562",
        "snapshot": {"RPM": 900.0, "SPEED": 20.0, "ECT": 87.0, "VPWR": 10.8, "SHRTFT1": 0.5, "LONGFT1": 0.5},
        "dtc": ("P0562", "System Voltage Low", "Electrical", "MAJOR"),
        "query": "Dashboard lights are dimming while driving",
        "expect_abstain": False,
        "expect_keywords": ["P0562", "MAJOR"],
    },
    {
        "name": "nominal_abstention",
        "snapshot": {"RPM": 820.0, "SPEED": 0.0, "ECT": 88.0, "VPWR": 14.0, "SHRTFT1": 0.5, "LONGFT1": 0.8},
        "dtc": None,
        "query": "There is a strange rattle from the rear trunk shelf over bumps",
        "expect_abstain": True,
        "expect_keywords": ["Insufficient sensor data"],
    },
]


def _evaluate_cases(agent: VehicleGPTAgent, db: Database) -> tuple[int, int, float]:
    passed = 0
    latencies_ms: list[float] = []
    for case in BENCH_CASES:
        db.clear_active_dtcs()
        db.insert_telemetry(dict(case["snapshot"]))
        if case["dtc"]:
            code, meaning, domain, sev = case["dtc"]
            db.record_dtc(code, status="ACTIVE", meaning=meaning, domain=domain, severity=sev)
        t0 = time.perf_counter()
        res = agent.diagnose(case["query"], skip_clarification=True)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        ok = (res["abstained"] == case["expect_abstain"]) and all(
            kw.lower() in res["answer"].lower() for kw in case["expect_keywords"]
        )
        if ok:
            passed += 1
    avg_lat = round(sum(latencies_ms) / max(1, len(latencies_ms)), 2)
    return passed, len(BENCH_CASES), avg_lat


def run_benchmarks(dry_run: bool = False) -> list[BenchResult]:
    models_dir = ROOT / "models"
    candidates = [
        ("Qwen3-0.6B", "Q4_K_M"),
        ("Llama-3.2-1B", "Q4_K_M"),
    ]
    results: list[BenchResult] = []
    proc = psutil.Process(os.getpid())

    for model_id, quant in candidates:
        gguf = None
        if not dry_run and models_dir.exists():
            matches = [
                p for p in models_dir.glob("*.gguf")
                if model_id.lower() in p.name.lower() and quant.lower() in p.name.lower()
            ]
            if not matches:
                matches = [p for p in models_dir.glob("*.gguf") if model_id.lower() in p.name.lower()]
            gguf = matches[0] if matches else None

        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "bench.db")
            indexer = RAGIndexer(db, dtc_db_path=ROOT / "data/dtc_database.json", manuals_dir=ROOT / "data/manuals")
            indexer.build_index()

            if gguf is not None and gguf.exists():
                # Keep SLM resident during the 4-case benchmark so we measure real generation, not reload overhead
                mm = ModelManager(profiles_path=ROOT / "config/profiles.yaml", profile_override="eco")
                mm.profile.memory_strategy = "warm_slm"
                mm.profile.model_name = model_id
                mm.profile.quant = quant
                agent = VehicleGPTAgent(
                    db=db,
                    indexer=indexer,
                    model_manager=mm,
                    thresholds_path=ROOT / "config/pid_thresholds.yaml",
                )
                rss_before = proc.memory_info().rss / (1024 * 1024)
                passed, total, avg_lat_ms = _evaluate_cases(agent, db)
                rss_after = proc.memory_info().rss / (1024 * 1024)
                mm.release_stage("slm")

                results.append(
                    BenchResult(
                        model_id=model_id,
                        quant=quant,
                        mode="LIVE_GGUF",
                        peak_rss_mb=round(max(rss_before, rss_after), 2),
                        pp512_tok_s=None,   # Use benchmarks/measure_slm.py for exact streaming tok/s & TTFT
                        tg128_tok_s=None,
                        ttft_ms=None,
                        e2e_latency_ms=avg_lat_ms,
                        accuracy_pct=round(100.0 * passed / total, 1),
                        cases_passed=passed,
                        cases_total=total,
                    )
                )
            else:
                # Explicitly flagged mock path — NEVER emits fabricated throughput or benchmark accuracy
                def mock_llm(_sys_p: str, usr_p: str, _think: bool, _params: dict[str, Any]) -> str:
                    if "P0217" in usr_p:
                        return "1. P0217 overheat. 2. ECT=116.5C. 3. Manual coolant failure. 4. Severity: MAJOR."
                    if "P0171" in usr_p:
                        return "1. P0171 lean bank 1. 2. SHRTFT1=18.5%. 3. Vacuum/MAF leak. 4. Severity: MINOR."
                    if "P0562" in usr_p:
                        return "1. P0562 low voltage. 2. VPWR=10.8V. 3. Alternator/belt check. 4. Severity: MAJOR."
                    return ABSTENTION_MESSAGE

                mm = ModelManager(
                    profiles_path=ROOT / "config/profiles.yaml",
                    profile_override="eco",
                    custom_llm_fn=mock_llm,
                )
                agent = VehicleGPTAgent(
                    db=db,
                    indexer=indexer,
                    model_manager=mm,
                    thresholds_path=ROOT / "config/pid_thresholds.yaml",
                )
                passed, total, _ = _evaluate_cases(agent, db)

                results.append(
                    BenchResult(
                        model_id=model_id,
                        quant=quant,
                        mode="MOCK_NOT_A_BENCHMARK",
                        peak_rss_mb=None,
                        pp512_tok_s=None,
                        tg128_tok_s=None,
                        ttft_ms=None,
                        e2e_latency_ms=None,
                        accuracy_pct=None,  # Never report mock accuracy as a model score
                        cases_passed=passed,
                        cases_total=total,
                    )
                )
            db.close()

    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark VehicleGPT SLMs (real GGUF vs mock plumbing check)")
    parser.add_argument("--dry-run", action="store_true", help="Run mock plumbing check (NO benchmark numbers)")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args()

    res = run_benchmarks(dry_run=args.dry_run)
    if args.json:
        print(json.dumps([asdict(r) for r in res], indent=2))
    else:
        print("Model | Quant | Mode | Peak RSS (MB) | Avg E2E (ms) | Accuracy | Cases")
        print("-" * 82)
        for r in res:
            rss = f"{r.peak_rss_mb:.1f}" if r.peak_rss_mb is not None else "N/A"
            lat = f"{r.e2e_latency_ms:.1f}" if r.e2e_latency_ms is not None else "N/A"
            acc = f"{r.accuracy_pct:.1f}%" if r.accuracy_pct is not None else "N/A (mock)"
            print(
                f"{r.model_id} | {r.quant} | {r.mode} | {rss} | {lat} | {acc} | ({r.cases_passed}/{r.cases_total})"
            )


if __name__ == "__main__":
    main()
