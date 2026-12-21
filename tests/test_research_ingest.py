"""Phase A pilot ingestion validation tests (provenance, NULLs, FKs, rollback, idempotency)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from src.ingestion.research_ingest import (
    DEFAULT_DB,
    ingest_opel_peugeot,
    load_policy,
    open_research_db,
    run_pilot,
)


def _clone_research_db(tmp_path: Path) -> Path:
    dst = tmp_path / "pilot_test.db"
    shutil.copy2(DEFAULT_DB, dst)
    con = sqlite3.connect(str(dst))
    for tbl in ("telemetry", "can_frames", "gps_readings", "vehicle_events", "recording_interruptions", "refueling_events", "data_quality_issues", "ingestion_progress"):
        try:
            con.execute(f"DELETE FROM {tbl}")
        except sqlite3.OperationalError:
            pass
    con.commit()
    con.close()
    return dst


def test_pilot_ingestion_counts_provenance_nulls_and_idempotency(tmp_path: Path) -> None:
    if not DEFAULT_DB.exists():
        pytest.skip("autosage_research.db not present")

    db_path = _clone_research_db(tmp_path)
    policy = load_policy()
    conn = open_research_db(db_path)
    try:
        # 1. First pilot run
        res1 = run_pilot(conn, policy)
        assert res1["policy_version"] == 1

        ved_cnt = conn.execute(
            "SELECT COUNT(*) FROM telemetry t JOIN source_files sf ON sf.source_id=t.source_id WHERE sf.dataset_id='VED'"
        ).fetchone()[0]
        opel_cnt = conn.execute(
            "SELECT COUNT(*) FROM telemetry t JOIN source_files sf ON sf.source_id=t.source_id WHERE sf.dataset_id='Opel_Peugeot'"
        ).fetchone()[0]
        corsa_cnt = conn.execute(
            "SELECT COUNT(*) FROM telemetry t JOIN source_files sf ON sf.source_id=t.source_id WHERE sf.dataset_id='Opel_Corsa_D'"
        ).fetchone()[0]
        can_cnt = conn.execute("SELECT COUNT(*) FROM can_frames").fetchone()[0]
        gps_cnt = conn.execute("SELECT COUNT(*) FROM gps_readings").fetchone()[0]
        evt_cnt = conn.execute("SELECT COUNT(*) FROM vehicle_events").fetchone()[0]

        assert ved_cnt == 1000
        assert opel_cnt == 1000
        assert corsa_cnt == 1000
        assert can_cnt == 5000
        assert gps_cnt == 79
        assert evt_cnt == 6

        # 2. NULL preservation & semantic separation checks
        # VED must NOT fabricate ECT, MAP, IAT, or UTC wall-clock timestamp
        ved_ect_non_null = conn.execute(
            "SELECT COUNT(*) FROM telemetry t JOIN source_files sf ON sf.source_id=t.source_id "
            "WHERE sf.dataset_id='VED' AND (t.coolant_temp_c IS NOT NULL OR t.manifold_pressure_kpa IS NOT NULL OR t.intake_air_temp_c IS NOT NULL OR t.timestamp_utc_us IS NOT NULL)"
        ).fetchone()[0]
        assert ved_ect_non_null == 0

        # Corsa D fuel_rate_lph is on HOLD -> must be NULL
        corsa_fuel_non_null = conn.execute(
            "SELECT COUNT(*) FROM telemetry t JOIN source_files sf ON sf.source_id=t.source_id "
            "WHERE sf.dataset_id='Opel_Corsa_D' AND t.fuel_rate_lph IS NOT NULL"
        ).fetchone()[0]
        assert corsa_fuel_non_null == 0

        # Opel_Peugeot manifold_pressure_kpa is on HOLD -> must be NULL; no fabricated timestamp
        opel_hold_non_null = conn.execute(
            "SELECT COUNT(*) FROM telemetry t JOIN source_files sf ON sf.source_id=t.source_id "
            "WHERE sf.dataset_id='Opel_Peugeot' AND (t.manifold_pressure_kpa IS NOT NULL OR t.longitudinal_acceleration_ms2 IS NOT NULL OR t.timestamp_utc_us IS NOT NULL)"
        ).fetchone()[0]
        assert opel_hold_non_null == 0

        # CAN binary payload integrity
        bad_payload = conn.execute("SELECT COUNT(*) FROM can_frames WHERE length(payload) != dlc").fetchone()[0]
        assert bad_payload == 0

        # Foreign-key integrity check
        fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        assert fk_violations == []

        # 3. Repeated-run idempotency (zero duplicate rows added)
        res2 = run_pilot(conn, policy)
        assert all(item["rows_inserted"] == 0 for item in res2["results"])

        # Policy version recorded in progress table
        vers = {r[0] for r in conn.execute("SELECT policy_version FROM ingestion_progress").fetchall()}
        assert vers == {1}
    finally:
        conn.close()


def test_transaction_rollback_on_error(tmp_path: Path) -> None:
    if not DEFAULT_DB.exists():
        pytest.skip("autosage_research.db not present")

    db_path = _clone_research_db(tmp_path)
    policy = load_policy()
    conn = open_research_db(db_path)
    try:
        # Force a missing source file error inside a copy by pointing source_id=1 to nonexistent file
        conn.execute("UPDATE source_files SET source_path='data/nonexistent_missing.csv' WHERE source_id=1")
        conn.commit()
        with pytest.raises(FileNotFoundError):
            ingest_opel_peugeot(conn, policy, source_id=1, max_rows=100)
        assert conn.execute("SELECT COUNT(*) FROM telemetry WHERE source_id=1").fetchone()[0] == 0
        status = conn.execute("SELECT status FROM ingestion_progress WHERE source_id=1").fetchone()[0]
        assert status == "error"
    finally:
        conn.close()
