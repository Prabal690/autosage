"""Tests for AutoSense-Data ingestion, unit conversion, provenance, and idempotency."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from src.ingestion.autosense_ingest import (
    f_to_c,
    ingest_autosense,
    lbs_to_gps,
    psi_to_kpa,
)

ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DB = ROOT / "database" / "research" / "autosage_research.db"


def test_autosense_unit_conversions_match_cbf_headers() -> None:
    assert abs((f_to_c(169.0) or 0.0) - 76.1111) < 0.01
    assert abs((f_to_c(212.0) or 0.0) - 100.0) < 0.01
    assert abs((psi_to_kpa(14.5038) or 0.0) - 100.0) < 0.05
    assert abs((lbs_to_gps(0.02) or 0.0) - 9.0718) < 0.01


def test_autosense_ingested_lineage_and_integrity() -> None:
    if not RESEARCH_DB.exists():
        return
    conn = sqlite3.connect(str(RESEARCH_DB))
    try:
        ds = conn.execute("SELECT dataset_id FROM datasets WHERE dataset_id='AutoSense'").fetchone()
        assert ds is not None

        n_tel = conn.execute(
            "SELECT COUNT(*) FROM telemetry t "
            "JOIN recording_sessions r ON r.session_id=t.session_id "
            "WHERE r.dataset_id='AutoSense'"
        ).fetchone()[0]
        assert n_tel == 152315

        n_aux = conn.execute("SELECT COUNT(*) FROM autosense_aux_signals").fetchone()[0]
        n_dtc = conn.execute("SELECT COUNT(*) FROM autosense_dtc_labels").fetchone()[0]
        assert n_aux == 152315
        assert n_dtc == 152315

        # Units must be SI after conversion (never raw degF 241C or raw psi 14 kPa baro)
        row = conn.execute(
            "SELECT MIN(coolant_temp_c), MAX(coolant_temp_c), "
            "MIN(outside_air_temp_c), MAX(outside_air_temp_c), "
            "MIN(maf_gps), MAX(maf_gps), COUNT(timestamp_utc_us) "
            "FROM telemetry t JOIN recording_sessions r ON r.session_id=t.session_id "
            "WHERE r.dataset_id='AutoSense'"
        ).fetchone()
        min_ect, max_ect, min_oat, max_oat, min_maf, max_maf, nonnull_ts = row
        assert 20.0 <= min_ect and max_ect <= 120.0
        assert -5.0 <= min_oat and max_oat <= 55.0
        assert 0.0 <= min_maf and max_maf <= 130.0
        # No timestamps exist in Excel source -> MUST remain NULL
        assert nonnull_ts == 0

        # BARO must be atmospheric (~97-101 kPa), not psi (~14)
        min_baro, max_baro = conn.execute(
            "SELECT MIN(barometric_pressure_kpa), MAX(barometric_pressure_kpa) FROM autosense_aux_signals"
        ).fetchone()
        assert 95.0 <= min_baro and max_baro <= 105.0

        # Zero FK violations across entire research DB
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

        # Confirm VPWR stored separately from obd_adapter_voltage_v
        n_adp = conn.execute(
            "SELECT COUNT(obd_adapter_voltage_v) FROM telemetry t "
            "JOIN recording_sessions r ON r.session_id=t.session_id "
            "WHERE r.dataset_id='AutoSense'"
        ).fetchone()[0]
        assert n_adp == 0

        # Confirm 3 unidentified no-DTC vehicles were NOT fabricated with fake makes
        n_unk = conn.execute(
            "SELECT COUNT(*) FROM vehicles WHERE dataset_id='AutoSense' AND source_vehicle_key LIKE 'autosense_nodtc_run_%'"
        ).fetchone()[0]
        assert n_unk == 3
    finally:
        conn.close()


def test_autosense_idempotency_on_temp_sample(tmp_path: Path) -> None:
    if not (ROOT / "data/raw/autosense/MASTER_TRAIN_X.xlsx").exists():
        return
    dbp = tmp_path / "as_test.db"
    conn = sqlite3.connect(str(dbp))
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.executescript(
        """
        CREATE TABLE datasets (dataset_id TEXT PRIMARY KEY, description TEXT NOT NULL, license_status TEXT NOT NULL);
        CREATE TABLE source_files (source_id INTEGER PRIMARY KEY, dataset_id TEXT NOT NULL, source_path TEXT NOT NULL, file_format TEXT, profiled_rows INTEGER, overlapping_capture INTEGER NOT NULL DEFAULT 0, UNIQUE(dataset_id, source_path));
        CREATE TABLE signal_definitions (signal_name TEXT PRIMARY KEY, canonical_unit TEXT);
        CREATE TABLE signal_mappings (dataset_id TEXT NOT NULL, signal_name TEXT NOT NULL, source_column TEXT, total_source_rows INTEGER, numeric_rows INTEGER, coverage_pct REAL, source_min REAL, source_max REAL, conversion_factor REAL, mapping_status TEXT NOT NULL, PRIMARY KEY(dataset_id, signal_name));
        CREATE TABLE vehicles (vehicle_id INTEGER PRIMARY KEY, dataset_id TEXT NOT NULL, source_vehicle_key TEXT NOT NULL, manufacturer TEXT, model TEXT, model_year INTEGER, fuel_type TEXT, powertrain_type TEXT, UNIQUE(dataset_id, source_vehicle_key));
        CREATE TABLE recording_sessions (session_id INTEGER PRIMARY KEY, dataset_id TEXT NOT NULL, vehicle_id INTEGER, source_session_key TEXT NOT NULL, capture_type TEXT, start_timestamp_us INTEGER, end_timestamp_us INTEGER, UNIQUE(dataset_id, source_session_key));
        CREATE TABLE session_sources (session_id INTEGER NOT NULL, source_id INTEGER NOT NULL, source_role TEXT NOT NULL, PRIMARY KEY(session_id, source_id));
        CREATE TABLE ingestion_progress (source_id INTEGER PRIMARY KEY, dataset_id TEXT NOT NULL, target_table TEXT NOT NULL, policy_version INTEGER NOT NULL, rows_read INTEGER NOT NULL DEFAULT 0, rows_inserted INTEGER NOT NULL DEFAULT 0, issues_logged INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, error_message TEXT, updated_at TEXT NOT NULL);
        CREATE TABLE telemetry (
            source_id INTEGER NOT NULL, source_row INTEGER NOT NULL, session_id INTEGER NOT NULL,
            timestamp_utc_us INTEGER, relative_time_ms REAL, original_timestamp TEXT,
            engine_rpm REAL, vehicle_speed_kmh REAL, coolant_temp_c REAL, intake_air_temp_c REAL,
            outside_air_temp_c REAL, engine_load_pct REAL, maf_gps REAL, manifold_pressure_kpa REAL,
            PRIMARY KEY(source_id, source_row)
        );
        """
    )
    r1 = ingest_autosense(conn, max_rows_per_file=50)
    r2 = ingest_autosense(conn, max_rows_per_file=50)
    assert sum(x["rows_inserted"] for x in r1["results"]) == 100
    assert sum(x["rows_inserted"] for x in r2["results"]) == 0
    conn.close()
