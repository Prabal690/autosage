"""Phase 1/B tests: Replay ingestion with real Apache-2.0 VED slice, 30s warm-up guard, fault injection, FTS5 KB."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.ingestion.replay_source import ReplaySource
from src.storage.db import UNIFIED_PIDS, Database
from src.storage.rag_indexer import RAGIndexer

VED_REPLAY = Path("data/runtime/replay_ved_apache2.csv")


def test_replay_ved_apache2_schema_and_null_preservation(tmp_path: Path) -> None:
    if not VED_REPLAY.exists():
        pytest.skip("data/runtime/replay_ved_apache2.csv not generated")

    db = Database(tmp_path / "test.db")
    src = ReplaySource(csv_path=VED_REPLAY, seed=123, simulated_clock=True)
    assert src.connect() is True

    snapshots = []
    for _ in range(45):
        snap = src.read_snapshot()
        assert snap is not None
        for pid in UNIFIED_PIDS:
            assert pid in snap
        # VED does not have ECT or MAP — must remain NULL, never fabricated!
        assert snap["ECT"] is None
        assert snap["MAP"] is None
        db.insert_telemetry(snap)
        snapshots.append(snap)

    # First 30s after RPM > 0 are suppressed by SAE J1699 warm-up guard
    engine_on = [s for s in snapshots if s["engine_state"] == "ENGINE_ON"]
    assert engine_on[0]["suppress_anomalies"] is True
    assert engine_on[-1]["suppress_anomalies"] is False

    trend = db.get_sensor_trend("MAF", days=14)
    assert trend["count"] == 45
    db.close()


def test_fault_injection_persists_to_sqlite(tmp_path: Path) -> None:
    if not VED_REPLAY.exists():
        pytest.skip("data/runtime/replay_ved_apache2.csv not generated")

    db = Database(tmp_path / "faults.db")
    src = ReplaySource(csv_path=VED_REPLAY, seed=7, simulated_clock=True)
    src.connect()

    info = src.inject_fault("fuel", intensity=1.5, duration_ticks=10)
    assert info["status"] == "injected"
    for _ in range(10):
        snap = src.read_snapshot()
        assert snap is not None
        assert snap["is_injected"] is True
        assert snap["fault_tag"] == "fuel"
        db.insert_telemetry(snap)

    after = src.read_snapshot()
    assert after is not None and after["is_injected"] is False
    db.close()


def test_starter_dtc_and_fts5_search(tmp_path: Path) -> None:
    db = Database(tmp_path / "kb.db")
    indexer = RAGIndexer(db=db)
    count = indexer.build_index()
    assert count >= 12

    p0217 = indexer.lookup_dtc("P0217")
    assert p0217 is not None
    assert p0217["severity"] == "MAJOR"

    hits = indexer.search("engine coolant overtemperature 110", top_k=3)
    assert len(hits) >= 1
    assert hits[0]["retrieval_backend"] == "sqlite_fts5"
    assert any("coolant" in h["content"].lower() or "ect" in h["content"].lower() for h in hits)

    db.record_dtc("P0217", status="ACTIVE", meaning=p0217["meaning"], domain="Engine", severity="MAJOR")
    assert len(db.get_active_dtcs()) == 1
    db.clear_active_dtcs("P0217")
    assert db.get_active_dtcs() == []
    db.close()
