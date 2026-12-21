"""Live integration test against real Qwen3-0.6B-Q4_K_M.gguf via official llama-server binary."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.ai.agent import ABSTENTION_MESSAGE, VehicleGPTAgent
from src.ai.model_manager import ModelManager
from src.storage.db import Database
from src.storage.rag_indexer import RAGIndexer

GGUF_PATH = Path("models/Qwen3-0.6B-Q4_K_M.gguf")
SERVER_BIN = Path("tools/llama.cpp/llama-server.exe")


@pytest.mark.skipif(
    not (GGUF_PATH.exists() and SERVER_BIN.exists()),
    reason="Real Qwen3-0.6B GGUF or llama-server.exe not installed",
)
def test_live_qwen3_0_6b_narration_via_llama_server(tmp_path: Path) -> None:
    db = Database(tmp_path / "live_agent.db")
    indexer = RAGIndexer(db)
    indexer.build_index()

    mm = ModelManager(profile_override="eco")
    mm.profile.memory_strategy = "warm_slm"
    agent = VehicleGPTAgent(db=db, indexer=indexer, model_manager=mm)

    try:
        # 1. Abstention guardrail with nominal data (no SLM hallucination)
        db.insert_telemetry({"RPM": 820.0, "SPEED": 0.0, "ECT": 88.0, "VPWR": 14.0, "SHRTFT1": 0.5, "LONGFT1": 0.5})
        abstain_res = agent.diagnose("There is a rattle from the glovebox latch", skip_clarification=True)
        assert abstain_res["abstained"] is True
        assert abstain_res["answer"] == ABSTENTION_MESSAGE

        # 2. Minor lean trim P0171 -> Real Qwen3-0.6B narration via llama-server (thinking=False)
        db.insert_telemetry({"RPM": 820.0, "SPEED": 0.0, "ECT": 89.0, "VPWR": 14.0, "SHRTFT1": 18.5, "LONGFT1": 16.0})
        db.record_dtc(
            "P0171",
            status="ACTIVE",
            meaning="System Too Lean (Bank 1)",
            domain="Powertrain",
            severity="MINOR",
        )
        res = agent.diagnose("Why is my idle rough?")
        assert res["mode"] == "KNOWLEDGE_BASE"
        assert res["thinking_mode"] is False
        assert res["llm_meta"]["backend"] == "llama_server"
        assert len(res["answer"].strip()) > 15
    finally:
        mm.release_stage("slm")
        db.close()
