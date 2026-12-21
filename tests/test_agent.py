"""Unit tests for ModelManager profiles, Eco sequential discipline, rule-engine agent, and mock separation."""

from __future__ import annotations

from pathlib import Path

import pytest

from benchmarks.run_bench import run_benchmarks
from src.ai.agent import ABSTENTION_MESSAGE, VehicleGPTAgent
from src.ai.model_manager import ModelManager
from src.ai.tools import DiagnosticToolkit
from src.storage.db import Database
from src.storage.rag_indexer import RAGIndexer


def test_model_manager_ram_profiles_and_quant_guardrail() -> None:
    eco = ModelManager(ram_gb_override=2.0)
    assert eco.profile.name == "eco"
    assert eco.profile.model_name == "Qwen3-0.6B"
    assert eco.profile.quant == "Q4_K_M"
    assert eco.profile.memory_strategy == "sequential"

    balanced = ModelManager(ram_gb_override=4.0)
    assert balanced.profile.name == "balanced"
    assert balanced.profile.model_name == "Qwen3-0.6B"
    assert balanced.profile.quant == "Q4_K_M"
    assert balanced.profile.memory_strategy == "warm_slm"

    perf = ModelManager(ram_gb_override=16.0)
    assert perf.profile.name == "performance"
    assert perf.profile.context_length == 4096
    assert perf.profile.memory_strategy == "concurrent"

    with pytest.raises(ValueError, match="Forbidden sub-4-bit"):
        ModelManager._validate_quantization("Q3_K_S")


def test_eco_sequential_memory_discipline() -> None:
    mm = ModelManager(profile_override="eco")
    mm.acquire_stage("whisper")
    assert mm.active_residents == {"whisper"}
    mm.acquire_stage("slm")
    assert mm.active_residents == {"slm"}
    mm.acquire_stage("piper")
    assert mm.active_residents == {"piper"}
    assert "release:whisper" in mm.lifecycle_log
    assert "release:slm" in mm.lifecycle_log


def test_rule_engine_agent_abstention_clarification_warning_and_fts5(tmp_path: Path) -> None:
    db = Database(tmp_path / "agent.db")
    indexer = RAGIndexer(db)
    indexer.build_index()

    def mock_slm(_sys: str, _usr: str, _think: bool, _params: dict) -> str:
        return "Verdict: Elevated lean fuel trim.\nEvidence: SHRTFT1 is 17.2%.\nNext Step: Inspect intake hoses."

    mm = ModelManager(profile_override="eco", custom_llm_fn=mock_slm)
    agent = VehicleGPTAgent(db=db, indexer=indexer, model_manager=mm)

    # 1. Nominal telemetry + unrelated rattle -> Abstention
    db.insert_telemetry({"RPM": 800.0, "SPEED": 0.0, "ECT": 89.0, "VPWR": 14.1, "SHRTFT1": 0.5, "LONGFT1": 0.5})
    abstain_res = agent.diagnose("Why is my glovebox latch rattling?", skip_clarification=True)
    assert abstain_res["abstained"] is True
    assert abstain_res["answer"] == ABSTENTION_MESSAGE

    # 2. Sensor-first clarification for non-sensor complaint with normal readings
    clar_res = agent.diagnose("My brake pedal feels weird today")
    assert clar_res["mode"] == "CLARIFICATION"
    assert clar_res["needs_clarification"] is True

    # 3. Severe P0217 overheat -> Fixed non-model warning
    db.insert_telemetry({"RPM": 2100.0, "SPEED": 65.0, "ECT": 118.4, "VPWR": 14.0, "SHRTFT1": 1.0})
    db.record_dtc("P0217", status="ACTIVE", meaning="Engine Coolant Overtemperature Condition", domain="Engine", severity="MAJOR")
    sev_res = agent.diagnose("My engine is overheating, should I stop?")
    assert sev_res["mode"] == "FIXED_SAFETY_WARNING"
    assert sev_res["severity"] == "MAJOR"
    assert sev_res["thinking_mode"] is False

    # 4. Minor unmatched anomaly -> FTS5 + narration with number guard passing
    db.clear_active_dtcs()
    db.insert_telemetry({"RPM": 850.0, "SPEED": 0.0, "ECT": 89.0, "VPWR": 14.0, "SHRTFT1": 17.2, "LONGFT1": 14.0})
    db.insert_anomaly(
        engine_state="ENGINE_ON",
        detector="RollingEWMA+ZScore",
        anomaly_score=0.72,
        severity="MINOR",
        top_pids=[{"pid": "SHRTFT1", "value": 17.2}],
        snapshot={"SHRTFT1": 17.2, "ECT": 89.0},
        summary="Fuel trim anomaly",
    )
    rag_res = agent.diagnose("Car hesitates slightly when accelerating from a stop")
    assert rag_res["mode"] == "AI_RETRIEVAL"
    assert rag_res["number_guard_fallback"] is False
    assert "17.2" in rag_res["answer"]

    tk = DiagnosticToolkit(db)
    assert tk.get_sensor_trend("ECT", days=14)["count"] == 3
    db.close()


def test_benchmark_runner_mock_never_reports_scores() -> None:
    results = run_benchmarks(dry_run=True)
    assert len(results) == 2
    assert all(r.mode == "MOCK_NOT_A_BENCHMARK" for r in results)
    assert all(r.accuracy_pct is None for r in results)
    assert all(r.pp512_tok_s is None and r.tg128_tok_s is None for r in results)
