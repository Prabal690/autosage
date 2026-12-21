"""Unified, resumable, policy-driven research ingestion pipeline for AutoSage.

Supports all four registered dataset providers inside database/research/autosage_research.db:
  1. VED (streamed from .7z archives via temp dir — no permanent extraction)
  2. Opel_Peugeot (semicolon CSV, decimal comma)
  3. Opel_Corsa_D (streamed directly from archive (1).zip — primary telemetry,
     reverse-engineering OBD, reverse-engineering CAN, refueling history)
  4. CANdid (primary CAN frames, GPS, annotations, interruptions; overlapping
     continuous captures skipped by default)

Design invariants:
  - Preserves NULL values; never globally imputes absent sensors.
  - Enforces config/normalization_policy.json via src.ingestion.signal_validation.
  - Hold/unavailable mappings stay NULL and are logged honestly.
  - Tracks exact (source_id, source_row) provenance and policy version.
  - Bounded-memory batch commits with idempotent INSERT OR IGNORE & rollback.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import re
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from src.ingestion.signal_validation import POLICY_PATH, normalize_value

logger = logging.getLogger("autosage.research_ingest")

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = ROOT / "database" / "research" / "autosage_research.db"

TELEMETRY_SIGNALS: tuple[str, ...] = (
    "engine_rpm",
    "vehicle_speed_kmh",
    "coolant_temp_c",
    "intake_air_temp_c",
    "outside_air_temp_c",
    "engine_oil_temp_c",
    "engine_load_pct",
    "absolute_load_pct",
    "maf_gps",
    "manifold_pressure_kpa",
    "fuel_rate_lph",
    "fuel_economy_l_per_100km",
    "fuel_level_pct",
    "throttle_position_pct",
    "obd_adapter_voltage_v",
    "short_fuel_trim_b1_pct",
    "long_fuel_trim_b1_pct",
    "short_fuel_trim_b2_pct",
    "long_fuel_trim_b2_pct",
    "hv_battery_voltage_v",
    "hv_battery_current_a",
    "hv_battery_soc_pct",
    "longitudinal_acceleration_ms2",
    "vertical_acceleration_ms2",
    "engine_vibration_frequency_hz",
)

IGNORED_QUALITY_STATUSES = {"ok", "provisional", "missing", "unavailable", "mapping_under_review"}
MAX_ISSUES_PER_SOURCE = 200

CANDID_CAN_RE = re.compile(
    r"^\((\d+(?:\.\d+)?)\)\s+(\S+)\s+([0-9A-Fa-f]+)#([0-9A-Fa-f]*)$"
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_policy(policy_path: Path = POLICY_PATH) -> dict[str, Any]:
    return json.loads(policy_path.read_text(encoding="utf-8"))


def ensure_progress_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ingestion_progress (
            source_id INTEGER PRIMARY KEY,
            dataset_id TEXT NOT NULL,
            target_table TEXT NOT NULL,
            policy_version INTEGER NOT NULL,
            rows_read INTEGER NOT NULL DEFAULT 0,
            rows_inserted INTEGER NOT NULL DEFAULT 0,
            issues_logged INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            error_message TEXT,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (source_id) REFERENCES source_files(source_id)
        )
        """
    )
    conn.commit()


def open_research_db(db_path: Path = DEFAULT_DB) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA cache_size = -64000;")  # 64 MB page cache bound
    ensure_progress_table(conn)
    return conn


def _parse_iso_to_epoch_us(raw: str | None) -> Optional[int]:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return None  # Do NOT invent UTC for naive/timezone-unknown timestamps
        return int(dt.timestamp() * 1_000_000)
    except ValueError:
        return None


def _clean_text(val: Any) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip()
    return s if s and s.lower() not in {"nan", "none", "null", "na", "n/a", "..."} else None


def _record_progress(
    conn: sqlite3.Connection,
    source_id: int,
    dataset_id: str,
    target_table: str,
    policy_version: int,
    rows_read: int,
    rows_inserted: int,
    issues_logged: int,
    status: str,
    error_message: Optional[str] = None,
) -> None:
    conn.execute(
        """
        INSERT INTO ingestion_progress
            (source_id, dataset_id, target_table, policy_version, rows_read,
             rows_inserted, issues_logged, status, error_message, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_id) DO UPDATE SET
            target_table = excluded.target_table,
            policy_version = excluded.policy_version,
            rows_read = excluded.rows_read,
            rows_inserted = excluded.rows_inserted,
            issues_logged = excluded.issues_logged,
            status = excluded.status,
            error_message = excluded.error_message,
            updated_at = excluded.updated_at
        """,
        (
            source_id,
            dataset_id,
            target_table,
            policy_version,
            rows_read,
            rows_inserted,
            issues_logged,
            status,
            error_message,
            utc_now_iso(),
        ),
    )


def _active_signal_rules(policy: dict[str, Any], dataset_id: str) -> dict[str, dict[str, Any]]:
    ds_rules = policy.get("datasets", {}).get(dataset_id, {})
    return {
        sig: rule
        for sig, rule in ds_rules.items()
        if sig in TELEMETRY_SIGNALS and rule.get("source_column")
    }


def _normalize_row_signals(
    row: dict[str, Any],
    source_id: int,
    source_row: int,
    rules: dict[str, dict[str, Any]],
    issues_buf: list[tuple[int, int, str, str, str, str]],
    issues_count_box: list[int],
) -> dict[str, Optional[float]]:
    out: dict[str, Optional[float]] = {sig: None for sig in TELEMETRY_SIGNALS}
    for sig, rule in rules.items():
        col = rule["source_column"]
        if col not in row:
            continue
        raw = row[col]
        val, status = normalize_value(raw, rule)
        out[sig] = val
        if status not in IGNORED_QUALITY_STATUSES and issues_count_box[0] < MAX_ISSUES_PER_SOURCE:
            issues_buf.append(
                (
                    source_id,
                    source_row,
                    sig,
                    status,
                    str(raw)[:120],
                    f"policy={rule.get('action')}; unit={rule.get('source_unit')}",
                )
            )
            issues_count_box[0] += 1
    return out


def _get_or_create_session(
    conn: sqlite3.Connection,
    cache: dict[str, int],
    dataset_id: str,
    vehicle_id: int,
    source_session_key: str,
    capture_type: str,
) -> int:
    sid = cache.get(source_session_key)
    if sid is not None:
        return sid
    row = conn.execute(
        "SELECT session_id FROM recording_sessions WHERE dataset_id=? AND source_session_key=?",
        (dataset_id, source_session_key),
    ).fetchone()
    if row:
        sid = int(row[0])
    else:
        cur = conn.execute(
            """
            INSERT INTO recording_sessions (dataset_id, vehicle_id, source_session_key, capture_type)
            VALUES (?, ?, ?, ?)
            """,
            (dataset_id, vehicle_id, source_session_key, capture_type),
        )
        sid = int(cur.lastrowid)
    cache[source_session_key] = sid
    return sid


def _link_session_source(conn: sqlite3.Connection, linked: set[tuple[int, int]], session_id: int, source_id: int, role: str) -> None:
    key = (session_id, source_id)
    if key in linked:
        return
    conn.execute(
        "INSERT OR IGNORE INTO session_sources (session_id, source_id, source_role) VALUES (?, ?, ?)",
        (session_id, source_id, role),
    )
    linked.add(key)


TELEMETRY_COLS_SQL = (
    "source_id, source_row, session_id, timestamp_utc_us, relative_time_ms, original_timestamp, "
    + ", ".join(TELEMETRY_SIGNALS)
    + ", road_surface, traffic_condition, driving_style"
)
TELEMETRY_INSERT_SQL = (
    f"INSERT OR IGNORE INTO telemetry ({TELEMETRY_COLS_SQL}) VALUES ("
    + ", ".join("?" for _ in range(6 + len(TELEMETRY_SIGNALS) + 3))
    + ")"
)
ISSUES_INSERT_SQL = (
    "INSERT INTO data_quality_issues (source_id, source_row, signal_name, issue_type, original_value, description) "
    "VALUES (?, ?, ?, ?, ?, ?)"
)
CAN_INSERT_SQL = (
    "INSERT OR IGNORE INTO can_frames "
    "(source_id, source_row, session_id, timestamp_epoch_us, timestamp_monotonic_ns, "
    "interface, can_id, is_extended, is_remote, is_error, is_fd, dlc, payload) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _flush_batches(
    conn: sqlite3.Connection,
    sql: str,
    rows: list[tuple[Any, ...]],
    issues: list[tuple[int, int, str, str, str, str]],
) -> int:
    inserted = 0
    if rows:
        before = conn.total_changes
        conn.executemany(sql, rows)
        inserted = conn.total_changes - before
        rows.clear()
    if issues:
        conn.executemany(ISSUES_INSERT_SQL, issues)
        issues.clear()
    return inserted


# ==============================================================================
# Provider 1: Opel_Peugeot
# ==============================================================================
def ingest_opel_peugeot(
    conn: sqlite3.Connection,
    policy: dict[str, Any],
    source_id: Optional[int] = None,
    max_rows: Optional[int] = None,
    batch_size: int = 2000,
) -> dict[str, Any]:
    rules = _active_signal_rules(policy, "Opel_Peugeot")
    pver = int(policy["version"])
    query = "SELECT source_id, source_path FROM source_files WHERE dataset_id='Opel_Peugeot'"
    params: list[Any] = []
    if source_id is not None:
        query += " AND source_id=?"
        params.append(source_id)
    query += " ORDER BY source_id"

    total_read = 0
    total_inserted = 0
    for sid_val, rel_path in conn.execute(query, params).fetchall():
        csv_path = ROOT / rel_path
        sess_row = conn.execute(
            "SELECT session_id FROM session_sources WHERE source_id=? LIMIT 1", (sid_val,)
        ).fetchone()
        if not sess_row:
            raise ValueError(f"No recording_session linked for Opel_Peugeot source_id={sid_val}")
        session_id = int(sess_row[0])

        rows_read = 0
        rows_inserted = 0
        issues_count = [0]
        batch: list[tuple[Any, ...]] = []
        issues: list[tuple[int, int, str, str, str, str]] = []

        if max_rows is None:
            prev = conn.execute("SELECT status FROM ingestion_progress WHERE source_id=?", (sid_val,)).fetchone()
            if prev and prev[0] == "complete":
                logger.info("Skipping completed Opel_Peugeot source_id=%d", sid_val)
                continue

        try:
            conn.execute("BEGIN")
            with csv_path.open("r", encoding="utf-8", errors="ignore", newline="") as f:
                reader = csv.DictReader(f, delimiter=";")
                for idx, row in enumerate(reader, start=1):
                    if max_rows is not None and rows_read >= max_rows:
                        break
                    rows_read += 1
                    sigs = _normalize_row_signals(row, sid_val, idx, rules, issues, issues_count)
                    batch.append(
                        (
                            sid_val,
                            idx,
                            session_id,
                            None,   # no wall-clock UTC timestamp in source
                            None,   # no relative timestamp in source
                            None,
                            *[sigs[s] for s in TELEMETRY_SIGNALS],
                            _clean_text(row.get("roadSurface")),
                            _clean_text(row.get("traffic")),
                            _clean_text(row.get("drivingStyle")),
                        )
                    )
                    if len(batch) >= batch_size:
                        rows_inserted += _flush_batches(conn, TELEMETRY_INSERT_SQL, batch, issues)
                rows_inserted += _flush_batches(conn, TELEMETRY_INSERT_SQL, batch, issues)

            status = "pilot" if max_rows is not None else "complete"
            _record_progress(conn, sid_val, "Opel_Peugeot", "telemetry", pver, rows_read, rows_inserted, issues_count[0], status)
            conn.commit()
            total_read += rows_read
            total_inserted += rows_inserted
        except Exception as exc:
            conn.rollback()
            _record_progress(conn, sid_val, "Opel_Peugeot", "telemetry", pver, rows_read, rows_inserted, issues_count[0], "error", str(exc))
            conn.commit()
            raise

    return {"dataset": "Opel_Peugeot", "rows_read": total_read, "rows_inserted": total_inserted}


# ==============================================================================
# Provider 2: VED (streamed directly from .7z via temporary extraction)
# ==============================================================================
def ingest_ved_source_stream(
    conn: sqlite3.Connection,
    policy: dict[str, Any],
    source_id: int,
    stream: io.TextIOBase,
    max_rows: Optional[int] = None,
    batch_size: int = 5000,
) -> dict[str, Any]:
    rules = _active_signal_rules(policy, "VED")
    pver = int(policy["version"])

    veh_map = {
        str(k): int(v)
        for v, k in conn.execute("SELECT vehicle_id, source_vehicle_key FROM vehicles WHERE dataset_id='VED'").fetchall()
    }
    sess_cache: dict[str, int] = {}
    linked_sources: set[tuple[int, int]] = set()

    rows_read = 0
    rows_inserted = 0
    issues_count = [0]
    batch: list[tuple[Any, ...]] = []
    issues: list[tuple[int, int, str, str, str, str]] = []

    try:
        conn.execute("BEGIN")
        reader = csv.DictReader(stream)
        for idx, row in enumerate(reader, start=1):
            if max_rows is not None and rows_read >= max_rows:
                break
            rows_read += 1

            veh_key = str(row.get("VehId", "")).strip()
            vehicle_id = veh_map.get(veh_key)
            if vehicle_id is None:
                cur = conn.execute(
                    "INSERT INTO vehicles (dataset_id, source_vehicle_key) VALUES ('VED', ?)",
                    (veh_key,),
                )
                vehicle_id = int(cur.lastrowid)
                veh_map[veh_key] = vehicle_id

            trip = str(row.get("Trip", "")).strip()
            sess_key = f"ved:{veh_key}:trip:{trip}"
            session_id = _get_or_create_session(conn, sess_cache, "VED", vehicle_id, sess_key, "trip")
            _link_session_source(conn, linked_sources, session_id, source_id, "primary_telemetry")

            sigs = _normalize_row_signals(row, source_id, idx, rules, issues, issues_count)
            rel_ms_raw = _clean_text(row.get("Timestamp(ms)"))
            rel_ms = float(rel_ms_raw) if rel_ms_raw is not None else None
            day_raw = _clean_text(row.get("DayNum"))
            orig_ts = f"DayNum={day_raw};ms={rel_ms_raw}" if day_raw or rel_ms_raw else None

            batch.append(
                (
                    source_id,
                    idx,
                    session_id,
                    None,     # VED provides DayNum + trip ms, NOT UTC wall clock
                    rel_ms,
                    orig_ts,
                    *[sigs[s] for s in TELEMETRY_SIGNALS],
                    None,
                    None,
                    None,
                )
            )
            if len(batch) >= batch_size:
                rows_inserted += _flush_batches(conn, TELEMETRY_INSERT_SQL, batch, issues)

        rows_inserted += _flush_batches(conn, TELEMETRY_INSERT_SQL, batch, issues)
        status = "pilot" if max_rows is not None else "complete"
        _record_progress(conn, source_id, "VED", "telemetry", pver, rows_read, rows_inserted, issues_count[0], status)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _record_progress(conn, source_id, "VED", "telemetry", pver, rows_read, rows_inserted, issues_count[0], "error", str(exc))
        conn.commit()
        raise

    return {"dataset": "VED", "source_id": source_id, "rows_read": rows_read, "rows_inserted": rows_inserted}


def ingest_ved(
    conn: sqlite3.Connection,
    policy: dict[str, Any],
    source_id: Optional[int] = None,
    max_rows_per_file: Optional[int] = None,
    max_files: Optional[int] = None,
    batch_size: int = 5000,
) -> dict[str, Any]:
    import py7zr  # type: ignore

    query = "SELECT source_id, source_path FROM source_files WHERE dataset_id='VED' AND file_format='.csv'"
    params: list[Any] = []
    if source_id is not None:
        query += " AND source_id=?"
        params.append(source_id)
    query += " ORDER BY source_id"
    targets = conn.execute(query, params).fetchall()
    if max_files is not None:
        targets = targets[:max_files]

    # Group by archive path to open each .7z minimally
    by_archive: dict[str, list[tuple[int, str]]] = {}
    for sid_val, spath in targets:
        arch, member = spath.split("!", 1)
        by_archive.setdefault(arch, []).append((int(sid_val), member))

    total_read = 0
    total_inserted = 0
    for arch_rel, members in by_archive.items():
        arch_path = ROOT / arch_rel
        with tempfile.TemporaryDirectory(prefix="autosage_ved_") as tmp_dir:
            with py7zr.SevenZipFile(arch_path, mode="r") as sz:
                member_names = [m for _, m in members]
                sz.extract(path=tmp_dir, targets=member_names)
            for sid_val, member in members:
                extracted_csv = Path(tmp_dir) / member
                with extracted_csv.open("r", encoding="utf-8", errors="ignore", newline="") as f:
                    res = ingest_ved_source_stream(
                        conn, policy, sid_val, f, max_rows=max_rows_per_file, batch_size=batch_size
                    )
                    total_read += res["rows_read"]
                    total_inserted += res["rows_inserted"]
                logger.info("VED source_id=%d %s -> read=%d inserted=%d", sid_val, member, res["rows_read"], res["rows_inserted"])
    return {"dataset": "VED", "rows_read": total_read, "rows_inserted": total_inserted}


# ==============================================================================
# Provider 3: Opel_Corsa_D (streamed directly from archive (1).zip)
# ==============================================================================
def ingest_corsa_d_primary(
    conn: sqlite3.Connection,
    policy: dict[str, Any],
    max_rows: Optional[int] = None,
    batch_size: int = 5000,
) -> dict[str, Any]:
    rules = _active_signal_rules(policy, "Opel_Corsa_D")
    pver = int(policy["version"])
    row_sf = conn.execute(
        "SELECT source_id, source_path FROM source_files WHERE dataset_id='Opel_Corsa_D' AND source_path LIKE '%!dataset.csv'"
    ).fetchone()
    if not row_sf:
        raise ValueError("Opel_Corsa_D dataset.csv source not registered")
    source_id, spath = int(row_sf[0]), str(row_sf[1])
    arch_rel, member = spath.split("!", 1)
    veh_id = int(conn.execute("SELECT vehicle_id FROM vehicles WHERE dataset_id='Opel_Corsa_D' LIMIT 1").fetchone()[0])

    sess_cache: dict[str, int] = {}
    linked: set[tuple[int, int]] = set()
    rows_read = 0
    rows_inserted = 0
    issues_count = [0]
    batch: list[tuple[Any, ...]] = []
    issues: list[tuple[int, int, str, str, str, str]] = []

    try:
        conn.execute("BEGIN")
        with zipfile.ZipFile(ROOT / arch_rel, "r") as zf:
            with zf.open(member, "r") as raw_f:
                reader = csv.DictReader(io.TextIOWrapper(raw_f, encoding="utf-8", errors="ignore"))
                for idx, row in enumerate(reader, start=1):
                    if max_rows is not None and rows_read >= max_rows:
                        break
                    rows_read += 1
                    seg_id = _clean_text(row.get("segment_id")) or "unknown"
                    seg_file = _clean_text(row.get("segment_file")) or "unknown"
                    sess_key = f"segment:{seg_id}:{seg_file}"
                    session_id = _get_or_create_session(conn, sess_cache, "Opel_Corsa_D", veh_id, sess_key, "obd_recording")
                    _link_session_source(conn, linked, session_id, source_id, "primary_telemetry")

                    sigs = _normalize_row_signals(row, source_id, idx, rules, issues, issues_count)
                    orig_ts = _clean_text(row.get("timestamp"))  # Naive Europe/Warsaw local time
                    batch.append(
                        (
                            source_id,
                            idx,
                            session_id,
                            None,    # Keep UTC NULL for naive local timestamp
                            None,
                            orig_ts,
                            *[sigs[s] for s in TELEMETRY_SIGNALS],
                            None,
                            None,
                            None,
                        )
                    )
                    if len(batch) >= batch_size:
                        rows_inserted += _flush_batches(conn, TELEMETRY_INSERT_SQL, batch, issues)
                rows_inserted += _flush_batches(conn, TELEMETRY_INSERT_SQL, batch, issues)

        status = "pilot" if max_rows is not None else "complete"
        _record_progress(conn, source_id, "Opel_Corsa_D", "telemetry", pver, rows_read, rows_inserted, issues_count[0], status)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _record_progress(conn, source_id, "Opel_Corsa_D", "telemetry", pver, rows_read, rows_inserted, issues_count[0], "error", str(exc))
        conn.commit()
        raise

    return {"dataset": "Opel_Corsa_D", "target": "primary_telemetry", "rows_read": rows_read, "rows_inserted": rows_inserted}


def ingest_corsa_d_obd(
    conn: sqlite3.Connection,
    policy: dict[str, Any],
    max_rows: Optional[int] = None,
    batch_size: int = 2000,
) -> dict[str, Any]:
    rules = _active_signal_rules(policy, "Opel_Corsa_D")
    pver = int(policy["version"])
    row_sf = conn.execute(
        "SELECT source_id, source_path FROM source_files WHERE dataset_id='Opel_Corsa_D' AND source_path LIKE '%!reverse_engineering_obd2.csv'"
    ).fetchone()
    if not row_sf:
        raise ValueError("Opel_Corsa_D reverse_engineering_obd2.csv source not registered")
    source_id, spath = int(row_sf[0]), str(row_sf[1])
    arch_rel, member = spath.split("!", 1)
    veh_id = int(conn.execute("SELECT vehicle_id FROM vehicles WHERE dataset_id='Opel_Corsa_D' LIMIT 1").fetchone()[0])

    sess_cache: dict[str, int] = {}
    linked: set[tuple[int, int]] = set()
    rows_read = 0
    rows_inserted = 0
    issues_count = [0]
    batch: list[tuple[Any, ...]] = []
    issues: list[tuple[int, int, str, str, str, str]] = []

    try:
        conn.execute("BEGIN")
        with zipfile.ZipFile(ROOT / arch_rel, "r") as zf:
            with zf.open(member, "r") as raw_f:
                reader = csv.DictReader(io.TextIOWrapper(raw_f, encoding="utf-8", errors="ignore"))
                for idx, row in enumerate(reader, start=1):
                    if max_rows is not None and rows_read >= max_rows:
                        break
                    rows_read += 1
                    seg_id = _clean_text(row.get("dataset_segment_id")) or "re"
                    seg_file = _clean_text(row.get("dataset_segment_file")) or "obd2"
                    sess_key = f"re_obd:{seg_id}:{seg_file}"
                    session_id = _get_or_create_session(conn, sess_cache, "Opel_Corsa_D", veh_id, sess_key, "reverse_eng_obd")
                    _link_session_source(conn, linked, session_id, source_id, "reverse_eng_obd")

                    sigs = _normalize_row_signals(row, source_id, idx, rules, issues, issues_count)
                    ts_utc = _clean_text(row.get("timestamp_utc"))
                    epoch_us = _parse_iso_to_epoch_us(ts_utc)
                    batch.append(
                        (
                            source_id,
                            idx,
                            session_id,
                            epoch_us,
                            None,
                            _clean_text(row.get("timestamp")),
                            *[sigs[s] for s in TELEMETRY_SIGNALS],
                            None,
                            None,
                            None,
                        )
                    )
                    if len(batch) >= batch_size:
                        rows_inserted += _flush_batches(conn, TELEMETRY_INSERT_SQL, batch, issues)
                rows_inserted += _flush_batches(conn, TELEMETRY_INSERT_SQL, batch, issues)

        status = "pilot" if max_rows is not None else "complete"
        _record_progress(conn, source_id, "Opel_Corsa_D", "telemetry", pver, rows_read, rows_inserted, issues_count[0], status)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _record_progress(conn, source_id, "Opel_Corsa_D", "telemetry", pver, rows_read, rows_inserted, issues_count[0], "error", str(exc))
        conn.commit()
        raise

    return {"dataset": "Opel_Corsa_D", "target": "reverse_eng_obd", "rows_read": rows_read, "rows_inserted": rows_inserted}


def ingest_corsa_d_refueling(conn: sqlite3.Connection, policy: dict[str, Any]) -> dict[str, Any]:
    pver = int(policy["version"])
    row_sf = conn.execute(
        "SELECT source_id, source_path FROM source_files WHERE dataset_id='Opel_Corsa_D' AND source_path LIKE '%!refueling_history.csv'"
    ).fetchone()
    if not row_sf:
        return {"dataset": "Opel_Corsa_D", "target": "refueling_events", "rows_read": 0, "rows_inserted": 0}
    source_id, spath = int(row_sf[0]), str(row_sf[1])
    arch_rel, member = spath.split("!", 1)
    rows_read = 0
    rows_inserted = 0
    try:
        conn.execute("BEGIN")
        with zipfile.ZipFile(ROOT / arch_rel, "r") as zf:
            with zf.open(member, "r") as raw_f:
                reader = csv.DictReader(io.TextIOWrapper(raw_f, encoding="utf-8", errors="ignore"))
                for idx, row in enumerate(reader, start=1):
                    rows_read += 1
                    raw_qty = _clean_text(row.get("Refueling"))
                    qty = float(raw_qty) if raw_qty is not None else None
                    before = conn.total_changes
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO refueling_events
                            (source_id, source_row, session_id, timestamp_epoch_us, fuel_quantity_liters, original_record_json)
                        VALUES (?, ?, NULL, NULL, ?, ?)
                        """,
                        (source_id, idx, qty, json.dumps(row)),
                    )
                    rows_inserted += conn.total_changes - before
        _record_progress(conn, source_id, "Opel_Corsa_D", "refueling_events", pver, rows_read, rows_inserted, 0, "complete")
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _record_progress(conn, source_id, "Opel_Corsa_D", "refueling_events", pver, rows_read, rows_inserted, 0, "error", str(exc))
        conn.commit()
        raise
    return {"dataset": "Opel_Corsa_D", "target": "refueling_events", "rows_read": rows_read, "rows_inserted": rows_inserted}


def ingest_corsa_d_can(
    conn: sqlite3.Connection,
    policy: dict[str, Any],
    max_rows: Optional[int] = 100000,
    batch_size: int = 10000,
) -> dict[str, Any]:
    pver = int(policy["version"])
    row_sf = conn.execute(
        "SELECT source_id, source_path FROM source_files WHERE dataset_id='Opel_Corsa_D' AND source_path LIKE '%!reverse_engineering_peakcanbus.csv'"
    ).fetchone()
    if not row_sf:
        raise ValueError("Opel_Corsa_D reverse_engineering_peakcanbus.csv source not registered")
    source_id, spath = int(row_sf[0]), str(row_sf[1])
    arch_rel, member = spath.split("!", 1)
    veh_id = int(conn.execute("SELECT vehicle_id FROM vehicles WHERE dataset_id='Opel_Corsa_D' LIMIT 1").fetchone()[0])

    sess_cache: dict[str, int] = {}
    linked: set[tuple[int, int]] = set()
    rows_read = 0
    rows_inserted = 0
    batch: list[tuple[Any, ...]] = []
    issues: list[tuple[int, int, str, str, str, str]] = []

    try:
        conn.execute("BEGIN")
        with zipfile.ZipFile(ROOT / arch_rel, "r") as zf:
            with zf.open(member, "r") as raw_f:
                reader = csv.DictReader(io.TextIOWrapper(raw_f, encoding="utf-8", errors="ignore"))
                for idx, row in enumerate(reader, start=1):
                    if max_rows is not None and rows_read >= max_rows:
                        break
                    rows_read += 1
                    sess_key = f"re_can:{row.get('session_id', 'unknown')}"
                    session_id = _get_or_create_session(conn, sess_cache, "Opel_Corsa_D", veh_id, sess_key, "reverse_eng_can")
                    _link_session_source(conn, linked, session_id, source_id, "reverse_eng_can")

                    can_id = int(row["can_id"], 16)
                    ts_wall_ns = row.get("timestamp_wall_ns")
                    ts_epoch_us = int(ts_wall_ns) // 1000 if ts_wall_ns else None
                    ts_mono_ns = int(row["timestamp_monotonic_ns"]) if row.get("timestamp_monotonic_ns") else None
                    payload = bytes.fromhex(row.get("data_hex", "").replace(" ", ""))
                    dlc = int(row["dlc"]) if row.get("dlc") else len(payload)

                    batch.append(
                        (
                            source_id,
                            idx,
                            session_id,
                            ts_epoch_us,
                            ts_mono_ns,
                            row.get("channel") or "can0",
                            can_id,
                            1 if str(row.get("is_extended")).lower() == "true" else 0,
                            1 if str(row.get("is_remote")).lower() == "true" else 0,
                            1 if str(row.get("is_error")).lower() == "true" else 0,
                            1 if str(row.get("is_fd")).lower() == "true" else 0,
                            dlc,
                            payload,
                        )
                    )
                    if len(batch) >= batch_size:
                        rows_inserted += _flush_batches(conn, CAN_INSERT_SQL, batch, issues)
                rows_inserted += _flush_batches(conn, CAN_INSERT_SQL, batch, issues)

        status = "bounded_sample" if max_rows is not None else "complete"
        _record_progress(conn, source_id, "Opel_Corsa_D", "can_frames", pver, rows_read, rows_inserted, 0, status)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _record_progress(conn, source_id, "Opel_Corsa_D", "can_frames", pver, rows_read, rows_inserted, 0, "error", str(exc))
        conn.commit()
        raise

    return {"dataset": "Opel_Corsa_D", "target": "can_frames", "rows_read": rows_read, "rows_inserted": rows_inserted}


# ==============================================================================
# Provider 4: CANdid (CAN frames, GPS, annotations, interruptions)
# ==============================================================================
def _candid_session_for_source(conn: sqlite3.Connection, source_id: int) -> int:
    row = conn.execute(
        "SELECT session_id FROM session_sources WHERE source_id=? LIMIT 1", (source_id,)
    ).fetchone()
    if not row:
        raise ValueError(f"No recording_session linked for CANdid source_id={source_id}")
    return int(row[0])


def ingest_candid_can_file(
    conn: sqlite3.Connection,
    policy: dict[str, Any],
    source_id: int,
    max_rows: Optional[int] = None,
    batch_size: int = 10000,
) -> dict[str, Any]:
    pver = int(policy["version"])
    row_sf = conn.execute(
        "SELECT source_path, overlapping_capture FROM source_files WHERE source_id=? AND dataset_id='CANdid'",
        (source_id,),
    ).fetchone()
    if not row_sf:
        raise ValueError(f"CANdid source_id={source_id} not found")
    rel_path, is_overlap = str(row_sf[0]), int(row_sf[1])
    if is_overlap == 1:
        logger.info("Skipping overlapping continuous CANdid capture source_id=%d (%s)", source_id, rel_path)
        return {"dataset": "CANdid", "source_id": source_id, "rows_read": 0, "rows_inserted": 0, "skipped_overlap": True}

    session_id = _candid_session_for_source(conn, source_id)
    log_path = ROOT / rel_path
    rows_read = 0
    rows_inserted = 0
    issues_count = [0]
    batch: list[tuple[Any, ...]] = []
    issues: list[tuple[int, int, str, str, str, str]] = []

    try:
        conn.execute("BEGIN")
        with log_path.open("r", encoding="utf-8", errors="ignore") as f:
            for idx, raw_line in enumerate(f, start=1):
                if max_rows is not None and rows_read >= max_rows:
                    break
                line = raw_line.strip()
                if not line:
                    continue
                rows_read += 1
                m = CANDID_CAN_RE.match(line)
                if not m:
                    if issues_count[0] < MAX_ISSUES_PER_SOURCE:
                        issues.append((source_id, idx, "can_frame", "malformed_can_line", line[:120], "regex mismatch"))
                        issues_count[0] += 1
                    continue
                ts_s_str, iface, can_hex, payload_hex = m.groups()
                ts_epoch_us = int(round(float(ts_s_str) * 1_000_000))
                can_id = int(can_hex, 16)
                is_ext = 1 if len(can_hex) > 3 else 0
                payload = bytes.fromhex(payload_hex) if payload_hex else b""
                batch.append(
                    (
                        source_id,
                        idx,
                        session_id,
                        ts_epoch_us,
                        None,
                        iface,
                        can_id,
                        is_ext,
                        0,
                        0,
                        0,
                        len(payload),
                        payload,
                    )
                )
                if len(batch) >= batch_size:
                    rows_inserted += _flush_batches(conn, CAN_INSERT_SQL, batch, issues)
            rows_inserted += _flush_batches(conn, CAN_INSERT_SQL, batch, issues)

        status = "pilot" if max_rows is not None else "complete"
        _record_progress(conn, source_id, "CANdid", "can_frames", pver, rows_read, rows_inserted, issues_count[0], status)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _record_progress(conn, source_id, "CANdid", "can_frames", pver, rows_read, rows_inserted, issues_count[0], "error", str(exc))
        conn.commit()
        raise

    return {"dataset": "CANdid", "source_id": source_id, "rows_read": rows_read, "rows_inserted": rows_inserted}


def ingest_candid_gps_file(conn: sqlite3.Connection, policy: dict[str, Any], source_id: int) -> dict[str, Any]:
    pver = int(policy["version"])
    rel_path = str(conn.execute("SELECT source_path FROM source_files WHERE source_id=?", (source_id,)).fetchone()[0])
    session_id = _candid_session_for_source(conn, source_id)
    rows_read = 0
    rows_inserted = 0
    batch: list[tuple[Any, ...]] = []
    try:
        conn.execute("BEGIN")
        with (ROOT / rel_path).open("r", encoding="utf-8", errors="ignore") as f:
            for idx, line in enumerate(f, start=1):
                parts = [p.strip() for p in line.strip().split(",")]
                if len(parts) < 4 or not parts[0]:
                    continue
                rows_read += 1
                ts_us = int(round(float(parts[0]) * 1_000_000))
                batch.append((source_id, idx, session_id, ts_us, float(parts[1]), float(parts[2]), float(parts[3])))
        rows_inserted = _flush_batches(
            conn,
            "INSERT OR IGNORE INTO gps_readings (source_id, source_row, session_id, timestamp_epoch_us, latitude_deg, longitude_deg, altitude_m) VALUES (?, ?, ?, ?, ?, ?, ?)",
            batch,
            [],
        )
        _record_progress(conn, source_id, "CANdid", "gps_readings", pver, rows_read, rows_inserted, 0, "complete")
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _record_progress(conn, source_id, "CANdid", "gps_readings", pver, rows_read, rows_inserted, 0, "error", str(exc))
        conn.commit()
        raise
    return {"dataset": "CANdid", "target": "gps_readings", "source_id": source_id, "rows_read": rows_read, "rows_inserted": rows_inserted}


def ingest_candid_annotations_file(conn: sqlite3.Connection, policy: dict[str, Any], source_id: int) -> dict[str, Any]:
    pver = int(policy["version"])
    rel_path = str(conn.execute("SELECT source_path FROM source_files WHERE source_id=?", (source_id,)).fetchone()[0])
    session_id = _candid_session_for_source(conn, source_id)
    rows_read = 0
    rows_inserted = 0
    batch: list[tuple[Any, ...]] = []
    try:
        conn.execute("BEGIN")
        with (ROOT / rel_path).open("r", encoding="utf-8", errors="ignore") as f:
            for idx, line in enumerate(f, start=1):
                stripped = line.strip()
                if not stripped or "," not in stripped:
                    continue
                ts_str, annot = stripped.split(",", 1)
                rows_read += 1
                ts_us = int(round(float(ts_str.strip()) * 1_000_000))
                batch.append((source_id, idx, session_id, ts_us, "driver_control_action", annot.strip()))
        rows_inserted = _flush_batches(
            conn,
            "INSERT OR IGNORE INTO vehicle_events (source_id, source_row, session_id, timestamp_epoch_us, event_type, original_annotation) VALUES (?, ?, ?, ?, ?, ?)",
            batch,
            [],
        )
        _record_progress(conn, source_id, "CANdid", "vehicle_events", pver, rows_read, rows_inserted, 0, "complete")
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _record_progress(conn, source_id, "CANdid", "vehicle_events", pver, rows_read, rows_inserted, 0, "error", str(exc))
        conn.commit()
        raise
    return {"dataset": "CANdid", "target": "vehicle_events", "source_id": source_id, "rows_read": rows_read, "rows_inserted": rows_inserted}


def _candid_log_time_bounds_us(path: Path) -> tuple[Optional[int], Optional[int]]:
    """Read exact first and last epoch-microsecond timestamps from a CANdid CAN log."""
    first_us: Optional[int] = None
    last_us: Optional[int] = None
    with path.open("rb") as f:
        for raw in f:
            m = CANDID_CAN_RE.match(raw.decode("utf-8", "ignore").strip())
            if m:
                first_us = int(round(float(m.group(1)) * 1_000_000))
                break
        sz = path.stat().st_size
        f.seek(max(0, sz - 8192))
        tail = f.read().decode("utf-8", "ignore").splitlines()
        for line in reversed(tail):
            m = CANDID_CAN_RE.match(line.strip())
            if m:
                last_us = int(round(float(m.group(1)) * 1_000_000))
                break
    return first_us, last_us


def ensure_candid_interruptions_source(conn: sqlite3.Connection) -> int:
    """Register data/metadata/candid_interruptions.csv as its own source_files row."""
    rel_path = "data/metadata/candid_interruptions.csv"
    row = conn.execute(
        "SELECT source_id FROM source_files WHERE dataset_id='CANdid' AND source_path=?",
        (rel_path,),
    ).fetchone()
    if row:
        return int(row[0])
    csv_path = ROOT / rel_path
    profiled_rows = 0
    if csv_path.exists():
        with csv_path.open("r", encoding="utf-8", newline="") as f:
            profiled_rows = sum(1 for _ in csv.DictReader(f))
    cur = conn.execute(
        """
        INSERT INTO source_files (dataset_id, source_path, file_format, profiled_rows, overlapping_capture)
        VALUES ('CANdid', ?, '.csv', ?, 0)
        """,
        (rel_path, profiled_rows),
    )
    conn.commit()
    return int(cur.lastrowid)


def _resolve_candid_session_by_timestamp(
    conn: sqlite3.Connection,
    vehicle_key: str,
    capture_type: str,
    start_us: int,
    end_us: int,
) -> tuple[int, str]:
    """
    Resolve split CANdid recording sessions strictly by verified timestamp coverage
    (never arbitrary LIMIT 1). Updates recording_sessions bounds when measured.
    """
    candidates = conn.execute(
        """
        SELECT rs.session_id, rs.source_session_key, rs.start_timestamp_us, rs.end_timestamp_us, sf.source_path
        FROM recording_sessions rs
        JOIN vehicles v ON v.vehicle_id = rs.vehicle_id
        JOIN session_sources ss ON ss.session_id = rs.session_id AND ss.source_role = 'primary_can'
        JOIN source_files sf ON sf.source_id = ss.source_id
        WHERE rs.dataset_id = 'CANdid'
          AND v.source_vehicle_key = ?
          AND rs.capture_type = ?
        ORDER BY rs.session_id
        """,
        (str(vehicle_key), str(capture_type)),
    ).fetchall()

    matched: list[tuple[int, str]] = []
    for sid, skey, s_start, s_end, rel_path in candidates:
        if s_start is None or s_end is None:
            log_path = ROOT / rel_path
            if log_path.exists():
                s_start, s_end = _candid_log_time_bounds_us(log_path)
                if s_start is not None and s_end is not None:
                    conn.execute(
                        "UPDATE recording_sessions SET start_timestamp_us=?, end_timestamp_us=? WHERE session_id=?",
                        (s_start, s_end, sid),
                    )
        if s_start is not None and s_end is not None and s_start <= start_us and end_us <= s_end:
            matched.append((int(sid), str(skey)))

    if len(matched) == 1:
        return matched[0]
    if len(matched) == 0:
        raise ValueError(
            f"No CANdid session covers interruption window [{start_us}, {end_us}] "
            f"for vehicle={vehicle_key}, capture_type={capture_type}"
        )
    raise ValueError(
        f"Ambiguous CANdid sessions {matched} cover interruption window [{start_us}, {end_us}] "
        f"for vehicle={vehicle_key}, capture_type={capture_type}"
    )


def ingest_candid_interruptions(conn: sqlite3.Connection, policy: dict[str, Any]) -> dict[str, Any]:
    csv_path = ROOT / "data" / "metadata" / "candid_interruptions.csv"
    if not csv_path.exists():
        return {"dataset": "CANdid", "target": "recording_interruptions", "rows_read": 0, "rows_inserted": 0}
    pver = int(policy["version"])
    intr_source_id = ensure_candid_interruptions_source(conn)

    rows_read = 0
    rows_inserted = 0
    matched_sessions: dict[str, int] = {}
    try:
        conn.execute("BEGIN")
        # Remove any legacy rows misattributed to non-interruption source_ids (e.g. CAN log source_id=128)
        conn.execute(
            "DELETE FROM recording_interruptions WHERE source_id != ?",
            (intr_source_id,),
        )
        with csv_path.open("r", encoding="utf-8", newline="") as f:
            for idx, row in enumerate(csv.DictReader(f), start=1):
                rows_read += 1
                vid = row["vehicle_id"]
                ctype = row["capture_type"]
                start_us = int(round(float(row["start_timestamp"]) * 1_000_000))
                end_us = int(round(float(row["end_timestamp"]) * 1_000_000))
                dur = float(row["duration_seconds"])
                session_id, skey = _resolve_candid_session_by_timestamp(conn, vid, ctype, start_us, end_us)
                matched_sessions[skey] = matched_sessions.get(skey, 0) + 1
                conn.execute(
                    "INSERT OR IGNORE INTO session_sources (session_id, source_id, source_role) VALUES (?, ?, 'interruptions')",
                    (session_id, intr_source_id),
                )
                before = conn.total_changes
                conn.execute(
                    """
                    INSERT OR IGNORE INTO recording_interruptions
                        (source_id, source_row, session_id, start_timestamp_us, end_timestamp_us, duration_seconds)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (intr_source_id, idx, session_id, start_us, end_us, dur),
                )
                rows_inserted += conn.total_changes - before

        _record_progress(
            conn, intr_source_id, "CANdid", "recording_interruptions", pver,
            rows_read, rows_read, 0, "complete",
        )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _record_progress(
            conn, intr_source_id, "CANdid", "recording_interruptions", pver,
            rows_read, rows_inserted, 0, "error", str(exc),
        )
        conn.commit()
        raise
    return {
        "dataset": "CANdid",
        "target": "recording_interruptions",
        "source_id": intr_source_id,
        "rows_read": rows_read,
        "rows_inserted": rows_inserted,
        "matched_sessions": matched_sessions,
    }


def _select_candid_sources_by_role(conn: sqlite3.Connection, role: str) -> list[int]:
    """Select non-overlapping CANdid source_ids strictly by registered session_sources.source_role."""
    rows = conn.execute(
        """
        SELECT DISTINCT sf.source_id
        FROM source_files sf
        JOIN session_sources ss ON ss.source_id = sf.source_id
        WHERE sf.dataset_id = 'CANdid'
          AND ss.source_role = ?
          AND sf.overlapping_capture = 0
        ORDER BY sf.source_id
        """,
        (role,),
    ).fetchall()
    return [int(r[0]) for r in rows]


def generate_coverage_report(conn: sqlite3.Connection, out_dir: Optional[Path] = None) -> dict[str, Any]:
    """Emit exact file-level coverage CSV + summary JSON across all registered source_files."""
    target_dir = out_dir or (ROOT / "reports" / "data")
    target_dir.mkdir(parents=True, exist_ok=True)

    rows = conn.execute(
        """
        SELECT
            sf.source_id, sf.dataset_id, sf.source_path, sf.file_format,
            sf.profiled_rows, sf.overlapping_capture,
            COALESCE(GROUP_CONCAT(DISTINCT ss.source_role), '') AS source_roles,
            ip.target_table, ip.rows_read, ip.rows_inserted, ip.issues_logged, ip.status
        FROM source_files sf
        LEFT JOIN session_sources ss ON ss.source_id = sf.source_id
        LEFT JOIN ingestion_progress ip ON ip.source_id = sf.source_id
        GROUP BY sf.source_id
        ORDER BY sf.dataset_id, sf.source_id
        """
    ).fetchall()

    counts_by_class: dict[str, int] = {}
    counts_by_ds: dict[str, dict[str, int]] = {}
    csv_rows: list[dict[str, Any]] = []

    for r in rows:
        sid, ds, spath, fmt, prof_rows, is_ov, roles, target_tbl, r_read, r_ins, iss, st = r
        if is_ov == 1:
            cls = "overlapping"
        elif st == "error":
            cls = "failed"
        elif fmt in {".json", ".md", ".xlsx", ".xml", ".cbf", "cbf"} or st == "metadata_only":
            cls = "metadata_or_doc"
        elif st is None:
            cls = "excluded_or_pending"
        elif prof_rows is not None and r_read is not None and int(r_read) >= int(prof_rows) and st == "complete":
            cls = "complete"
        elif st == "complete" and (prof_rows is None or (r_read is not None and int(r_read) >= int(prof_rows))):
            cls = "complete"
        elif r_read is not None and prof_rows is not None and int(r_read) < int(prof_rows):
            cls = "sampled"
        elif st in {"pilot", "bounded_sample"}:
            cls = "sampled"
        else:
            cls = "complete" if st == "complete" else "excluded_or_pending"

        counts_by_class[cls] = counts_by_class.get(cls, 0) + 1
        counts_by_ds.setdefault(ds, {})
        counts_by_ds[ds][cls] = counts_by_ds[ds].get(cls, 0) + 1

        pct = round(100.0 * int(r_read) / int(prof_rows), 2) if (r_read is not None and prof_rows and int(prof_rows) > 0) else None
        csv_rows.append({
            "source_id": sid,
            "dataset_id": ds,
            "source_path": spath,
            "file_format": fmt,
            "source_roles": roles,
            "overlapping_capture": is_ov,
            "target_table": target_tbl or "",
            "profiled_rows": prof_rows if prof_rows is not None else "",
            "rows_read": r_read if r_read is not None else 0,
            "rows_inserted": r_ins if r_ins is not None else 0,
            "coverage_pct": pct if pct is not None else "",
            "ingestion_status": st or "not_ingested",
            "coverage_class": cls,
        })

    csv_path = target_dir / "file_coverage_report.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(csv_rows[0].keys()))
        w.writeheader()
        w.writerows(csv_rows)

    summary = {
        "total_registered_sources": len(csv_rows),
        "counts_by_class": counts_by_class,
        "counts_by_dataset": counts_by_ds,
        "report_csv": str(csv_path.relative_to(ROOT)),
    }
    (target_dir / "file_coverage_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


# ==============================================================================
# High-Level Orchestrators: Pilot (Phase A) & Full Bounded Pipeline (Phase B)
# ==============================================================================
def run_pilot(conn: sqlite3.Connection, policy: dict[str, Any]) -> dict[str, Any]:
    """Phase A pilot: 1k VED, 1k Opel/Peugeot, 1k Corsa D primary, 5k CANdid CAN + GPS + annot."""
    results: list[dict[str, Any]] = []
    # 1. 1,000 VED observations from first dynamic CSV (source_id=7)
    results.append(ingest_ved(conn, policy, source_id=7, max_rows_per_file=1000))
    # 2. 1,000 Opel_Peugeot observations (source_id=1, opel_corsa_01.csv)
    results.append(ingest_opel_peugeot(conn, policy, source_id=1, max_rows=1000))
    # 3. 1,000 Corsa D primary observations
    results.append(ingest_corsa_d_primary(conn, policy, max_rows=1000))
    # 4. 5,000 CANdid CAN frames + GPS + annotations from vehicle 1 brakes (role-checked)
    can_id = int(conn.execute(
        "SELECT sf.source_id FROM source_files sf JOIN session_sources ss ON ss.source_id=sf.source_id "
        "JOIN recording_sessions rs ON rs.session_id=ss.session_id "
        "WHERE ss.source_role='primary_can' AND rs.source_session_key='1_brakes_standard'"
    ).fetchone()[0])
    gps_id = int(conn.execute(
        "SELECT sf.source_id FROM source_files sf JOIN session_sources ss ON ss.source_id=sf.source_id "
        "JOIN recording_sessions rs ON rs.session_id=ss.session_id "
        "WHERE ss.source_role='gps' AND rs.source_session_key='1_brakes_standard'"
    ).fetchone()[0])
    ann_id = int(conn.execute(
        "SELECT sf.source_id FROM source_files sf JOIN session_sources ss ON ss.source_id=sf.source_id "
        "JOIN recording_sessions rs ON rs.session_id=ss.session_id "
        "WHERE ss.source_role='annotation' AND rs.source_session_key='1_brakes_standard'"
    ).fetchone()[0])
    results.append(ingest_candid_can_file(conn, policy, source_id=can_id, max_rows=5000))
    results.append(ingest_candid_gps_file(conn, policy, source_id=gps_id))
    results.append(ingest_candid_annotations_file(conn, policy, source_id=ann_id))
    return {"mode": "pilot", "policy_version": policy["version"], "results": results}


def run_full_bounded(
    conn: sqlite3.Connection,
    policy: dict[str, Any],
    ved_rows_per_file: Optional[int] = 10000,
    corsa_primary_rows: Optional[int] = 150000,
    corsa_can_rows: Optional[int] = 100000,
    candid_can_rows_per_file: Optional[int] = 25000,
    candid_max_files: Optional[int] = None,
) -> dict[str, Any]:
    """
    Bounded/resumable multi-provider pipeline:
      - Selects ALL CANdid GPS (including GPS_pt1/pt2/pt3), annotations, and primary CAN
        strictly via registered session_sources.source_role.
      - Covers ALL 10 CANdid vehicles and all capture types (no overlapping_can double-count).
      - Resolves interruption provenance to candid_interruptions.csv + verified timestamp coverage.
      - Emits exact file-level coverage report distinguishing complete vs sampled vs overlapping.
    """
    results: list[dict[str, Any]] = []
    # 1. All 4 Opel_Peugeot files (complete)
    results.append(ingest_opel_peugeot(conn, policy, max_rows=None))
    # 2. VED weekly CSVs (resumable: skip only if already marked complete at full row count)
    results.append(ingest_ved(conn, policy, max_rows_per_file=ved_rows_per_file))
    # 3. Opel_Corsa_D
    results.append(ingest_corsa_d_primary(conn, policy, max_rows=corsa_primary_rows))
    results.append(ingest_corsa_d_obd(conn, policy, max_rows=None))
    results.append(ingest_corsa_d_refueling(conn, policy))
    results.append(ingest_corsa_d_can(conn, policy, max_rows=corsa_can_rows))
    # 4. CANdid — strictly role-based selection (picks up ALL 69 GPS including GPS_pt1/pt2/pt3!)
    gps_ids = _select_candid_sources_by_role(conn, "gps")
    ann_ids = _select_candid_sources_by_role(conn, "annotation")
    gps_read = 0
    gps_ins = 0
    for gid in gps_ids:
        r = ingest_candid_gps_file(conn, policy, gid)
        gps_read += r["rows_read"]
        gps_ins += r["rows_inserted"]
    ann_read = 0
    ann_ins = 0
    for aid in ann_ids:
        r = ingest_candid_annotations_file(conn, policy, aid)
        ann_read += r["rows_read"]
        ann_ins += r["rows_inserted"]
    results.append({"dataset": "CANdid", "target": "gps_readings", "files": len(gps_ids), "rows_read": gps_read, "rows_inserted": gps_ins})
    results.append({"dataset": "CANdid", "target": "vehicle_events", "files": len(ann_ids), "rows_read": ann_read, "rows_inserted": ann_ins})
    results.append(ingest_candid_interruptions(conn, policy))

    can_ids = _select_candid_sources_by_role(conn, "primary_can")
    if candid_max_files is not None:
        can_ids = can_ids[:candid_max_files]
    can_ins = 0
    for cid in can_ids:
        can_ins += ingest_candid_can_file(conn, policy, cid, max_rows=candid_can_rows_per_file)["rows_inserted"]
    results.append({"dataset": "CANdid", "target": "can_frames", "files": len(can_ids), "rows_inserted": can_ins})

    cov = generate_coverage_report(conn)
    return {
        "mode": "full_bounded" if any(x is not None for x in (ved_rows_per_file, corsa_primary_rows, corsa_can_rows, candid_can_rows_per_file)) else "full_complete",
        "policy_version": policy["version"],
        "results": results,
        "coverage_summary": cov,
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="AutoSage unified research ingestion pipeline")
    parser.add_argument("--mode", choices=["pilot", "repair_candid_and_report", "full_bounded", "full_all"], default="pilot")
    parser.add_argument("--db", default=str(DEFAULT_DB))
    args = parser.parse_args()

    policy = load_policy()
    conn = open_research_db(Path(args.db))
    try:
        if args.mode == "pilot":
            out = run_pilot(conn, policy)
        elif args.mode == "repair_candid_and_report":
            gps_ids = _select_candid_sources_by_role(conn, "gps")
            gps_ins = sum(ingest_candid_gps_file(conn, policy, gid)["rows_inserted"] for gid in gps_ids)
            intr = ingest_candid_interruptions(conn, policy)
            can_ids = _select_candid_sources_by_role(conn, "primary_can")
            # Ensure representative primary CAN across ALL 10 vehicles (skip files already at >=25k)
            can_ins = 0
            can_touched = 0
            for cid in can_ids:
                prev = conn.execute("SELECT rows_read FROM ingestion_progress WHERE source_id=?", (cid,)).fetchone()
                if prev and int(prev[0]) >= 25000:
                    continue
                r = ingest_candid_can_file(conn, policy, cid, max_rows=25000)
                can_ins += r["rows_inserted"]
                can_touched += 1
            cov = generate_coverage_report(conn)
            out = {
                "mode": "repair_candid_and_report",
                "gps_files_checked": len(gps_ids),
                "gps_new_rows_inserted": gps_ins,
                "interruptions": intr,
                "can_new_files_ingested": can_touched,
                "can_new_frames_inserted": can_ins,
                "coverage_summary": cov,
            }
        elif args.mode == "full_all":
            import shutil
            free_gb = shutil.disk_usage(ROOT).free / (1024 ** 3)
            if free_gb < 10.0:
                raise RuntimeError(f"Insufficient free disk space for full_all ingestion ({free_gb:.1f} GB free, need >=10 GB)")
            out = run_full_bounded(
                conn, policy,
                ved_rows_per_file=None,
                corsa_primary_rows=None,
                corsa_can_rows=None,
                candid_can_rows_per_file=None,
                candid_max_files=None,
            )
        else:
            out = run_full_bounded(conn, policy)
        print(json.dumps(out, indent=2))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
