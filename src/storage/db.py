"""Lean SQLite storage layer with durable session isolation, v1->v2 migration, and FTS5 KB search."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import numpy as np

RUNTIME_SCHEMA_VERSION = 2
LEGACY_SESSION_ID = "legacy-v1"
LEGACY_SOURCE_KIND = "legacy"
VALID_SOURCE_KINDS: frozenset[str] = frozenset({"replay", "obd", "can", "legacy"})

UNIFIED_PIDS: tuple[str, ...] = (
    "RPM",
    "SPEED",
    "ECT",
    "MAF",
    "MAP",
    "IAT",
    "SHRTFT1",
    "LONGFT1",
    "O2_B1S1",
    "TP",
    "LOAD_PCT",
    "VPWR",
    "FUEL_RATE",
    "FRP",
)

CORE_DIAGNOSTIC_PIDS: tuple[str, ...] = (
    "RPM",
    "SPEED",
    "ECT",
    "IAT",
    "MAP",
    "MAF",
    "LOAD_PCT",
    "VPWR",
    "SHRTFT1",
    "LONGFT1",
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_epoch(ts: Optional[str]) -> Optional[float]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return float(dt.timestamp())
    except ValueError:
        return None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(r[1]) for r in rows}


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


class Database:
    """Thread-safe local SQLite database with session-scoped history and built-in FTS5."""

    def __init__(
        self,
        db_path: str | Path = "vehicle_gpt.db",
        embedding_dim: int = 128,
        enable_vec: bool = False,
        _fail_migration_step: Optional[str] = None,
    ) -> None:
        self.db_path = str(db_path)
        self.embedding_dim = embedding_dim
        self.enable_vec = enable_vec
        self.vec_loaded = False
        self.active_session_id: Optional[str] = None
        self.migration_report: dict[str, Any] = {}
        self._fail_migration_step = _fail_migration_step
        self._lock = threading.RLock()
        self._conn = self._connect()
        try:
            self._init_and_migrate_schema()
        except Exception:
            self._conn.close()
            raise

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        if self.enable_vec:
            try:
                import sqlite_vec  # type: ignore

                conn.enable_load_extension(True)
                sqlite_vec.load(conn)
                conn.enable_load_extension(False)
                self.vec_loaded = True
            except Exception:
                self.vec_loaded = False
        return conn

    def _maybe_fail(self, step: str) -> None:
        if self._fail_migration_step and self._fail_migration_step == step:
            raise RuntimeError(f"Simulated migration failure at step '{step}'")

    def _add_column_if_missing(self, conn: sqlite3.Connection, table: str, col: str, ddl: str) -> bool:
        cols = _table_columns(conn, table)
        if col in cols:
            return False
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        return True

    def _init_and_migrate_schema(self) -> None:
        """Idempotent transactional creation & v1->v2 upgrade preserving all existing rows."""
        with self._lock:
            conn = self._conn
            from_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            added_columns: list[str] = []
            legacy_rows_tagged = {"telemetry_logs": 0, "dtc_events": 0, "anomaly_events": 0}
            legacy_session_created = False

            conn.execute("BEGIN IMMEDIATE")
            try:
                # 1. Core tables (existing v1 tables are preserved untouched if present)
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS diagnostic_sessions (
                        session_id TEXT PRIMARY KEY,
                        source_kind TEXT NOT NULL,
                        display_label TEXT NOT NULL,
                        source_ref TEXT,
                        status TEXT NOT NULL DEFAULT 'ACTIVE',
                        is_simulated INTEGER NOT NULL DEFAULT 0,
                        started_at TEXT NOT NULL,
                        started_epoch REAL NOT NULL,
                        ended_at TEXT,
                        ended_epoch REAL,
                        notes TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS telemetry_logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp TEXT NOT NULL,
                        epoch REAL NOT NULL,
                        RPM REAL,
                        SPEED REAL,
                        ECT REAL,
                        MAF REAL,
                        MAP REAL,
                        IAT REAL,
                        SHRTFT1 REAL,
                        LONGFT1 REAL,
                        O2_B1S1 REAL,
                        TP REAL,
                        LOAD_PCT REAL,
                        VPWR REAL,
                        FUEL_RATE REAL,
                        FRP REAL,
                        is_injected INTEGER NOT NULL DEFAULT 0,
                        fault_tag TEXT,
                        session_id TEXT,
                        source_kind TEXT,
                        data_stale INTEGER NOT NULL DEFAULT 0,
                        connection_state TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS dtc_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        code TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'ACTIVE',
                        meaning TEXT,
                        domain TEXT,
                        severity TEXT DEFAULT 'MINOR',
                        freeze_frame TEXT,
                        detected_at TEXT NOT NULL,
                        cleared_at TEXT,
                        session_id TEXT,
                        source_kind TEXT,
                        is_simulated INTEGER NOT NULL DEFAULT 0,
                        dtc_source TEXT,
                        verification_status TEXT,
                        observation_snapshot TEXT,
                        snapshot_origin TEXT,
                        event_note TEXT,
                        detected_epoch REAL,
                        cleared_epoch REAL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS anomaly_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp TEXT NOT NULL,
                        epoch REAL NOT NULL,
                        engine_state TEXT NOT NULL,
                        detector TEXT NOT NULL,
                        anomaly_score REAL NOT NULL,
                        severity TEXT NOT NULL,
                        top_pids_json TEXT NOT NULL,
                        snapshot_json TEXT NOT NULL,
                        summary TEXT,
                        session_id TEXT,
                        source_kind TEXT,
                        is_simulated INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS kb_documents (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        source TEXT NOT NULL,
                        title TEXT,
                        domain TEXT,
                        code TEXT,
                        content TEXT NOT NULL,
                        metadata_json TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS kb_fts USING fts5(
                        title,
                        code,
                        domain,
                        content,
                        content='kb_documents',
                        content_rowid='id'
                    )
                    """
                )
                if self.vec_loaded:
                    conn.execute(
                        f"""
                        CREATE VIRTUAL TABLE IF NOT EXISTS kb_vectors USING vec0(
                            doc_id INTEGER PRIMARY KEY,
                            embedding FLOAT[{self.embedding_dim}]
                        )
                        """
                    )

                self._maybe_fail("after_create_tables")

                # 2. Additive column upgrades for existing v1 tables
                migrations: list[tuple[str, str, str]] = [
                    ("telemetry_logs", "session_id", "TEXT"),
                    ("telemetry_logs", "source_kind", "TEXT"),
                    ("telemetry_logs", "data_stale", "INTEGER NOT NULL DEFAULT 0"),
                    ("telemetry_logs", "connection_state", "TEXT"),
                    ("dtc_events", "session_id", "TEXT"),
                    ("dtc_events", "source_kind", "TEXT"),
                    ("dtc_events", "is_simulated", "INTEGER NOT NULL DEFAULT 0"),
                    ("dtc_events", "dtc_source", "TEXT"),
                    ("dtc_events", "verification_status", "TEXT"),
                    ("dtc_events", "observation_snapshot", "TEXT"),
                    ("dtc_events", "snapshot_origin", "TEXT"),
                    ("dtc_events", "event_note", "TEXT"),
                    ("dtc_events", "detected_epoch", "REAL"),
                    ("dtc_events", "cleared_epoch", "REAL"),
                    ("anomaly_events", "session_id", "TEXT"),
                    ("anomaly_events", "source_kind", "TEXT"),
                    ("anomaly_events", "is_simulated", "INTEGER NOT NULL DEFAULT 0"),
                ]
                for table, col, ddl in migrations:
                    if self._add_column_if_missing(conn, table, col, ddl):
                        added_columns.append(f"{table}.{col}")

                self._maybe_fail("after_alter_columns")

                # 3. Tag unattributed legacy rows without inventing vehicle or source
                cur_t = conn.execute(
                    "UPDATE telemetry_logs SET session_id = ?, source_kind = ? WHERE session_id IS NULL",
                    (LEGACY_SESSION_ID, LEGACY_SOURCE_KIND),
                )
                legacy_rows_tagged["telemetry_logs"] = int(cur_t.rowcount or 0)

                cur_a = conn.execute(
                    "UPDATE anomaly_events SET session_id = ?, source_kind = ? WHERE session_id IS NULL",
                    (LEGACY_SESSION_ID, LEGACY_SOURCE_KIND),
                )
                legacy_rows_tagged["anomaly_events"] = int(cur_a.rowcount or 0)

                # Backfill dtc_events legacy attribution honestly
                legacy_dtc_rows = conn.execute(
                    "SELECT id, detected_at, cleared_at, detected_epoch, cleared_epoch, "
                    "freeze_frame, observation_snapshot, snapshot_origin, verification_status "
                    "FROM dtc_events WHERE session_id IS NULL OR detected_epoch IS NULL"
                ).fetchall()
                for row in legacy_dtc_rows:
                    updates: dict[str, Any] = {}
                    row_id = int(row["id"])
                    if row["detected_epoch"] is None:
                        det_ep = _parse_iso_epoch(row["detected_at"])
                        if det_ep is not None:
                            updates["detected_epoch"] = det_ep
                    if row["cleared_at"]:
                        clr_ep = _parse_iso_epoch(row["cleared_at"])
                        if clr_ep is not None:
                            updates["cleared_epoch"] = clr_ep
                    # Only tag session_id/source_kind for rows lacking them
                    is_unattributed = conn.execute(
                        "SELECT session_id FROM dtc_events WHERE id = ?", (row_id,)
                    ).fetchone()["session_id"] is None
                    if is_unattributed:
                        updates["session_id"] = LEGACY_SESSION_ID
                        updates["source_kind"] = LEGACY_SOURCE_KIND
                        legacy_rows_tagged["dtc_events"] += 1
                        if not row["verification_status"]:
                            updates["verification_status"] = "UNVERIFIED_LEGACY"
                        ff = row["freeze_frame"]
                        if ff and ff != "{}" and not row["snapshot_origin"]:
                            updates["snapshot_origin"] = "LEGACY_RECORDED_CONTEXT"
                    if updates:
                        set_sql = ", ".join(f"{k} = ?" for k in updates)
                        conn.execute(
                            f"UPDATE dtc_events SET {set_sql} WHERE id = ?",
                            [*updates.values(), row_id],
                        )

                self._maybe_fail("after_backfill")

                # 4. Ensure legacy-v1 session record exists if any legacy rows are present
                has_legacy = any(
                    conn.execute(
                        f"SELECT 1 FROM {tbl} WHERE session_id = ? LIMIT 1",
                        (LEGACY_SESSION_ID,),
                    ).fetchone()
                    is not None
                    for tbl in ("telemetry_logs", "dtc_events", "anomaly_events")
                )
                if has_legacy:
                    existing_leg = conn.execute(
                        "SELECT session_id FROM diagnostic_sessions WHERE session_id = ?",
                        (LEGACY_SESSION_ID,),
                    ).fetchone()
                    if existing_leg is None:
                        t_bounds = conn.execute(
                            "SELECT MIN(epoch), MAX(epoch), MIN(timestamp), MAX(timestamp) "
                            "FROM telemetry_logs WHERE session_id = ?",
                            (LEGACY_SESSION_ID,),
                        ).fetchone()
                        d_bounds = conn.execute(
                            "SELECT MIN(detected_epoch), MAX(COALESCE(cleared_epoch, detected_epoch)), "
                            "MIN(detected_at), MAX(COALESCE(cleared_at, detected_at)) "
                            "FROM dtc_events WHERE session_id = ?",
                            (LEGACY_SESSION_ID,),
                        ).fetchone()
                        epochs = [x for x in (t_bounds[0], t_bounds[1], d_bounds[0], d_bounds[1]) if x is not None]
                        start_ep = float(min(epochs)) if epochs else 0.0
                        end_ep = float(max(epochs)) if epochs else start_ep
                        start_iso = t_bounds[2] or d_bounds[2] or utc_now_iso()
                        end_iso = t_bounds[3] or d_bounds[3] or start_iso
                        conn.execute(
                            """
                            INSERT INTO diagnostic_sessions
                                (session_id, source_kind, display_label, source_ref, status, is_simulated,
                                 started_at, started_epoch, ended_at, ended_epoch, notes)
                            VALUES (?, ?, ?, NULL, 'LEGACY', 0, ?, ?, ?, ?, ?)
                            """,
                            (
                                LEGACY_SESSION_ID,
                                LEGACY_SOURCE_KIND,
                                "Legacy v1 History (unknown source)",
                                start_iso,
                                start_ep,
                                end_iso,
                                end_ep,
                                "Imported from pre-session v1 database. Original source/vehicle cannot be established from v1 rows.",
                            ),
                        )
                        legacy_session_created = True

                # 5. Indexes
                conn.execute("CREATE INDEX IF NOT EXISTS idx_telemetry_epoch ON telemetry_logs(epoch DESC)")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_telemetry_session_epoch ON telemetry_logs(session_id, epoch ASC, id ASC)"
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_dtc_status ON dtc_events(status, detected_at DESC)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_dtc_session_status ON dtc_events(session_id, status, id DESC)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_anomaly_epoch ON anomaly_events(epoch DESC)")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_anomaly_session_epoch ON anomaly_events(session_id, epoch DESC, id DESC)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_sessions_started ON diagnostic_sessions(started_epoch DESC)"
                )

                self._maybe_fail("before_commit")

                conn.execute(f"PRAGMA user_version = {RUNTIME_SCHEMA_VERSION}")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

            self.migration_report = {
                "from_version": from_version,
                "to_version": RUNTIME_SCHEMA_VERSION,
                "added_columns": added_columns,
                "legacy_rows_tagged": legacy_rows_tagged,
                "legacy_session_created": legacy_session_created,
            }

    def backup_to(self, dest_path: str | Path) -> Path:
        """Create a consistent SQLite snapshot using the built-in online backup API."""
        target = Path(dest_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            dest_conn = sqlite3.connect(str(target))
            try:
                self._conn.backup(dest_conn)
            finally:
                dest_conn.close()
        return target

    def schema_version(self) -> int:
        with self._lock:
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # Diagnostic Sessions
    # ------------------------------------------------------------------
    def start_session(
        self,
        source_kind: str,
        display_label: str,
        source_ref: Optional[str] = None,
        is_simulated: bool = False,
        notes: Optional[str] = None,
        session_id: Optional[str] = None,
        set_active: bool = True,
    ) -> dict[str, Any]:
        kind = source_kind.lower().strip()
        if kind not in VALID_SOURCE_KINDS:
            raise ValueError(f"Invalid source_kind '{source_kind}'. Expected one of {sorted(VALID_SOURCE_KINDS)}")
        sid = session_id or f"{kind}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
        now_iso = utc_now_iso()
        now_ep = time.time()
        safe_ref = Path(source_ref).name if source_ref and ("/" in source_ref or "\\" in source_ref) else source_ref
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    """
                    INSERT INTO diagnostic_sessions
                        (session_id, source_kind, display_label, source_ref, status, is_simulated,
                         started_at, started_epoch, notes)
                    VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?, ?, ?)
                    """,
                    (sid, kind, display_label[:120], safe_ref, 1 if is_simulated else 0, now_iso, now_ep, notes),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            if set_active:
                self.active_session_id = sid
        return self.get_session(sid) or {"session_id": sid, "source_kind": kind, "display_label": display_label}

    def end_session(self, session_id: Optional[str] = None) -> None:
        sid = session_id or self.active_session_id
        if not sid or sid == LEGACY_SESSION_ID:
            return
        now_iso = utc_now_iso()
        now_ep = time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE diagnostic_sessions SET status = 'ENDED', ended_at = ?, ended_epoch = ? "
                "WHERE session_id = ? AND status = 'ACTIVE'",
                (now_iso, now_ep, sid),
            )

    def get_session(self, session_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM diagnostic_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["is_simulated"] = bool(d.get("is_simulated"))
        return d

    def _resolve_read_session_id(self, session_id: Optional[str]) -> Optional[str]:
        return session_id

    def _resolve_write_session_id(self, session_id: Optional[str]) -> Optional[str]:
        return session_id if session_id is not None else self.active_session_id

    def _session_source_kind(self, session_id: Optional[str]) -> Optional[str]:
        if not session_id:
            return None
        row = self._conn.execute(
            "SELECT source_kind FROM diagnostic_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return str(row["source_kind"]) if row else None

    def list_sessions(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        lim = max(1, min(200, int(limit)))
        off = max(0, int(offset))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    s.*,
                    (SELECT COUNT(*) FROM telemetry_logs t WHERE t.session_id = s.session_id) AS telemetry_count,
                    (SELECT COUNT(*) FROM dtc_events d WHERE d.session_id = s.session_id) AS dtc_count,
                    (SELECT COUNT(*) FROM dtc_events d WHERE d.session_id = s.session_id AND d.status IN ('ACTIVE', 'PENDING')) AS active_dtc_count,
                    (SELECT COUNT(*) FROM anomaly_events a WHERE a.session_id = s.session_id) AS anomaly_count,
                    (SELECT MIN(epoch) FROM telemetry_logs t WHERE t.session_id = s.session_id) AS first_telemetry_epoch,
                    (SELECT MAX(epoch) FROM telemetry_logs t WHERE t.session_id = s.session_id) AS last_telemetry_epoch,
                    (SELECT MIN(timestamp) FROM telemetry_logs t WHERE t.session_id = s.session_id) AS first_telemetry_at,
                    (SELECT MAX(timestamp) FROM telemetry_logs t WHERE t.session_id = s.session_id) AS last_telemetry_at
                FROM diagnostic_sessions s
                ORDER BY
                    CASE WHEN s.status = 'ACTIVE' THEN 0 WHEN s.status = 'ENDED' THEN 1 ELSE 2 END,
                    s.started_epoch DESC
                LIMIT ? OFFSET ?
                """,
                (lim, off),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["is_simulated"] = bool(item.get("is_simulated"))
            out.append(item)
        return out

    # ------------------------------------------------------------------
    # Telemetry
    # ------------------------------------------------------------------
    def insert_telemetry(
        self,
        snapshot: dict[str, Any],
        session_id: Optional[str] = None,
        source_kind: Optional[str] = None,
    ) -> int:
        ts = snapshot.get("timestamp") or utc_now_iso()
        epoch = float(snapshot.get("epoch") if snapshot.get("epoch") is not None else time.time())
        values = [snapshot.get(pid) for pid in UNIFIED_PIDS]
        is_injected = 1 if snapshot.get("is_injected") else 0
        fault_tag = snapshot.get("fault_tag")
        data_stale = 1 if snapshot.get("data_stale") else 0
        conn_state = snapshot.get("connection_state")

        cols = ", ".join(UNIFIED_PIDS)
        placeholders = ", ".join("?" for _ in UNIFIED_PIDS)
        sql = (
            f"INSERT INTO telemetry_logs "
            f"(timestamp, epoch, {cols}, is_injected, fault_tag, session_id, source_kind, data_stale, connection_state) "
            f"VALUES (?, ?, {placeholders}, ?, ?, ?, ?, ?, ?)"
        )
        with self._lock:
            sid = self._resolve_write_session_id(session_id)
            kind = source_kind or snapshot.get("source_kind") or self._session_source_kind(sid)
            cur = self._conn.execute(
                sql,
                [ts, epoch, *values, is_injected, fault_tag, sid, kind, data_stale, conn_state],
            )
            return int(cur.lastrowid)

    def get_latest_telemetry(self, session_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        sid = self._resolve_read_session_id(session_id)
        with self._lock:
            if sid is not None:
                row = self._conn.execute(
                    "SELECT * FROM telemetry_logs WHERE session_id = ? ORDER BY epoch DESC, id DESC LIMIT 1",
                    (sid,),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM telemetry_logs ORDER BY epoch DESC, id DESC LIMIT 1"
                ).fetchone()
        return dict(row) if row else None

    def get_telemetry_window(
        self,
        limit: int = 300,
        since_epoch: Optional[float] = None,
        session_id: Optional[str] = None,
        end_epoch: Optional[float] = None,
    ) -> list[dict[str, Any]]:
        sid = self._resolve_read_session_id(session_id)
        lim = max(1, min(5000, int(limit)))
        clauses: list[str] = []
        params: list[Any] = []
        if sid is not None:
            clauses.append("session_id = ?")
            params.append(sid)
        if since_epoch is not None:
            clauses.append("epoch >= ?")
            params.append(float(since_epoch))
        if end_epoch is not None:
            clauses.append("epoch <= ?")
            params.append(float(end_epoch))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            if since_epoch is not None or end_epoch is not None:
                rows = self._conn.execute(
                    f"SELECT * FROM telemetry_logs {where} ORDER BY epoch ASC, id ASC LIMIT ?",
                    [*params, lim],
                ).fetchall()
            else:
                rows = self._conn.execute(
                    f"SELECT * FROM (SELECT * FROM telemetry_logs {where} ORDER BY epoch DESC, id DESC LIMIT ?) "
                    "ORDER BY epoch ASC, id ASC",
                    [*params, lim],
                ).fetchall()
        return [dict(r) for r in rows]

    def get_session_telemetry(
        self,
        session_id: str,
        start_epoch: Optional[float] = None,
        end_epoch: Optional[float] = None,
        max_points: int = 240,
    ) -> dict[str, Any]:
        """Bounded, evenly downsampled telemetry slice for timeline charts (avoids loading full session)."""
        cap = max(10, min(1000, int(max_points)))
        clauses = ["session_id = ?"]
        params: list[Any] = [session_id]
        if start_epoch is not None:
            clauses.append("epoch >= ?")
            params.append(float(start_epoch))
        if end_epoch is not None:
            clauses.append("epoch <= ?")
            params.append(float(end_epoch))
        where = " AND ".join(clauses)
        with self._lock:
            total = int(
                self._conn.execute(f"SELECT COUNT(*) FROM telemetry_logs WHERE {where}", params).fetchone()[0]
            )
            step = max(1, (total + cap - 1) // cap)
            if step == 1:
                rows = self._conn.execute(
                    f"SELECT id, timestamp, epoch, RPM, SPEED, ECT, MAF, MAP, IAT, VPWR, LOAD_PCT, "
                    f"SHRTFT1, LONGFT1, FUEL_RATE, is_injected, fault_tag, data_stale, connection_state "
                    f"FROM telemetry_logs WHERE {where} ORDER BY epoch ASC, id ASC LIMIT ?",
                    [*params, cap],
                ).fetchall()
            else:
                rows = self._conn.execute(
                    f"SELECT id, timestamp, epoch, RPM, SPEED, ECT, MAF, MAP, IAT, VPWR, LOAD_PCT, "
                    f"SHRTFT1, LONGFT1, FUEL_RATE, is_injected, fault_tag, data_stale, connection_state "
                    f"FROM ("
                    f"  SELECT *, ROW_NUMBER() OVER (ORDER BY epoch ASC, id ASC) AS rn "
                    f"  FROM telemetry_logs WHERE {where}"
                    f") WHERE ((rn - 1) % ? = 0) OR (rn = ?) "
                    f"ORDER BY epoch ASC, id ASC LIMIT ?",
                    [*params, step, total, cap],
                ).fetchall()
        points = []
        for r in rows:
            d = dict(r)
            d["is_injected"] = bool(d.get("is_injected"))
            d["data_stale"] = bool(d.get("data_stale"))
            points.append(d)
        return {
            "session_id": session_id,
            "total_in_range": total,
            "returned": len(points),
            "downsample_step": step,
            "points": points,
        }

    def get_sensor_trend(
        self,
        pid: str,
        days: int = 14,
        max_points: int = 120,
        session_id: Optional[str] = None,
    ) -> dict[str, Any]:
        pid_upper = pid.upper()
        if pid_upper not in UNIFIED_PIDS:
            raise ValueError(f"Unsupported PID '{pid}'. Must be one of {UNIFIED_PIDS}")

        cutoff = time.time() - max(1, days) * 86400.0
        sid = self._resolve_read_session_id(session_id)
        clauses = ["epoch >= ?", f"{pid_upper} IS NOT NULL"]
        params: list[Any] = [cutoff]
        if sid is not None:
            clauses.append("session_id = ?")
            params.append(sid)
        where = " AND ".join(clauses)

        with self._lock:
            stats_row = self._conn.execute(
                f"""
                SELECT
                    COUNT({pid_upper}) AS count,
                    MIN({pid_upper}) AS min_val,
                    MAX({pid_upper}) AS max_val,
                    AVG({pid_upper}) AS avg_val
                FROM telemetry_logs
                WHERE {where}
                """,
                params,
            ).fetchone()
            total = int(stats_row["count"] or 0)
            step = max(1, (total + max_points - 1) // max_points) if total > max_points else 1
            if step == 1:
                rows = self._conn.execute(
                    f"SELECT timestamp, epoch, {pid_upper} AS value FROM telemetry_logs "
                    f"WHERE {where} ORDER BY epoch ASC, id ASC LIMIT ?",
                    [*params, max_points],
                ).fetchall()
            else:
                rows = self._conn.execute(
                    f"SELECT timestamp, epoch, value FROM ("
                    f"  SELECT timestamp, epoch, {pid_upper} AS value, "
                    f"  ROW_NUMBER() OVER (ORDER BY epoch ASC, id ASC) AS rn "
                    f"  FROM telemetry_logs WHERE {where}"
                    f") WHERE ((rn - 1) % ? = 0) OR (rn = ?) "
                    f"ORDER BY epoch ASC, id ASC LIMIT ?",
                    [*params, step, total, max_points],
                ).fetchall()

        series = [{"timestamp": r["timestamp"], "epoch": r["epoch"], "value": r["value"]} for r in rows]
        latest_val = series[-1]["value"] if series else None
        delta = (series[-1]["value"] - series[0]["value"]) if len(series) >= 2 else 0.0
        return {
            "pid": pid_upper,
            "days": days,
            "session_id": sid,
            "count": total,
            "min": stats_row["min_val"],
            "max": stats_row["max_val"],
            "avg": round(float(stats_row["avg_val"]), 3) if stats_row["avg_val"] is not None else None,
            "latest": latest_val,
            "delta": round(float(delta), 3),
            "series": series,
        }

    # ------------------------------------------------------------------
    # Local DTC Event Records (NOTE: never transmits ECU Mode 04 clear)
    # ------------------------------------------------------------------
    @staticmethod
    def _format_dtc_row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["is_simulated"] = bool(d.get("is_simulated"))
        obs_raw = d.get("observation_snapshot")
        ff_raw = d.get("freeze_frame")
        parsed_obs: dict[str, Any] = {}
        origin = d.get("snapshot_origin")
        if obs_raw:
            try:
                parsed_obs = json.loads(obs_raw)
            except json.JSONDecodeError:
                parsed_obs = {}
            if not origin:
                origin = "AUTOSAGE_OBSERVATION"
        elif ff_raw:
            try:
                parsed_obs = json.loads(ff_raw)
            except json.JSONDecodeError:
                parsed_obs = {}
            if not origin and parsed_obs:
                origin = "LEGACY_RECORDED_CONTEXT"
        d["observation_snapshot"] = parsed_obs
        d["snapshot_origin"] = origin or "NONE"
        # Reserve freeze_frame semantics strictly for ECU Mode 02 data (legacy preserved if non-empty)
        if origin == "ECU_FREEZE_FRAME" and ff_raw:
            try:
                d["freeze_frame"] = json.loads(ff_raw)
            except json.JSONDecodeError:
                d["freeze_frame"] = {}
        elif origin == "LEGACY_RECORDED_CONTEXT" and ff_raw:
            d["freeze_frame"] = parsed_obs
        else:
            d["freeze_frame"] = None
        if not d.get("verification_status"):
            d["verification_status"] = "UNVERIFIED_LEGACY" if d.get("source_kind") == LEGACY_SOURCE_KIND else "UNVERIFIED"
        if not d.get("dtc_source"):
            d["dtc_source"] = "legacy_unknown" if d.get("source_kind") == LEGACY_SOURCE_KIND else "unspecified"
        return d

    def record_dtc(
        self,
        code: str,
        status: str = "ACTIVE",
        meaning: str = "",
        domain: str = "Powertrain",
        severity: str = "MINOR",
        freeze_frame: Optional[dict[str, Any]] = None,
        *,
        session_id: Optional[str] = None,
        source_kind: Optional[str] = None,
        is_simulated: bool = False,
        dtc_source: Optional[str] = None,
        verification_status: Optional[str] = None,
        observation_snapshot: Optional[dict[str, Any]] = None,
        snapshot_origin: Optional[str] = None,
        detected_epoch: Optional[float] = None,
        detected_at: Optional[str] = None,
        event_note: Optional[str] = None,
    ) -> int:
        code = code.upper().strip()
        status_u = status.upper().strip()
        obs = observation_snapshot if observation_snapshot is not None else freeze_frame
        is_ecu_ff = snapshot_origin == "ECU_FREEZE_FRAME"
        origin = snapshot_origin or ("AUTOSAGE_OBSERVATION" if obs is not None else "NONE")
        ts = detected_at or utc_now_iso()
        ep = float(detected_epoch if detected_epoch is not None else time.time())
        with self._lock:
            sid = self._resolve_write_session_id(session_id)
            kind = source_kind or self._session_source_kind(sid)
            if status_u in {"ACTIVE", "PENDING"}:
                if sid is not None:
                    existing = self._conn.execute(
                        "SELECT id FROM dtc_events WHERE session_id = ? AND code = ? AND status = ?",
                        (sid, code, status_u),
                    ).fetchone()
                else:
                    existing = self._conn.execute(
                        "SELECT id FROM dtc_events WHERE session_id IS NULL AND code = ? AND status = ?",
                        (code, status_u),
                    ).fetchone()
                if existing:
                    return int(existing["id"])
            cur = self._conn.execute(
                """
                INSERT INTO dtc_events (
                    code, status, meaning, domain, severity,
                    freeze_frame, detected_at, detected_epoch,
                    session_id, source_kind, is_simulated,
                    dtc_source, verification_status,
                    observation_snapshot, snapshot_origin, event_note
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    code,
                    status_u,
                    meaning,
                    domain,
                    severity,
                    json.dumps(obs or {}) if is_ecu_ff else None,
                    ts,
                    ep,
                    sid,
                    kind,
                    1 if is_simulated else 0,
                    dtc_source,
                    verification_status,
                    json.dumps(obs or {}) if obs is not None else None,
                    origin,
                    event_note,
                ),
            )
            return int(cur.lastrowid)

    def clear_active_dtcs(
        self,
        code: Optional[str] = None,
        *,
        session_id: Optional[str] = None,
        simulated_only: bool = False,
        new_status: str = "CLEARED",
        cleared_epoch: Optional[float] = None,
        cleared_at: Optional[str] = None,
        event_note: Optional[str] = None,
    ) -> int:
        """Archive local SQLite DTC rows (never clears vehicle ECU DTCs / never sends Mode 04)."""
        now_iso = cleared_at or utc_now_iso()
        now_ep = float(cleared_epoch if cleared_epoch is not None else time.time())
        clauses = ["status IN ('ACTIVE', 'PENDING')"]
        params: list[Any] = [new_status, now_iso, now_ep]
        set_extra = ""
        if event_note is not None:
            set_extra = ", event_note = COALESCE(event_note || ' | ', '') || ?"
            params.append(event_note)
        if code:
            clauses.append("code = ?")
            params.append(code.upper().strip())
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if simulated_only:
            clauses.append("is_simulated = 1")
        sql = (
            f"UPDATE dtc_events SET status = ?, cleared_at = ?, cleared_epoch = ?{set_extra} "
            f"WHERE {' AND '.join(clauses)}"
        )
        with self._lock:
            cur = self._conn.execute(sql, params)
            return int(cur.rowcount or 0)

    def expire_simulated_dtcs(
        self,
        session_id: str,
        active_codes: Optional[set[str]] = None,
        new_status: str = "EXPIRED",
        cleared_epoch: Optional[float] = None,
        event_note: Optional[str] = None,
    ) -> int:
        """Transition simulated DTCs not in `active_codes` out of ACTIVE status within one session only."""
        now_iso = utc_now_iso()
        now_ep = float(cleared_epoch if cleared_epoch is not None else time.time())
        codes_keep = {c.upper().strip() for c in (active_codes or set())}
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, code FROM dtc_events WHERE session_id = ? AND is_simulated = 1 AND status IN ('ACTIVE', 'PENDING')",
                (session_id,),
            ).fetchall()
            to_close = [int(r["id"]) for r in rows if str(r["code"]).upper() not in codes_keep]
            if not to_close:
                return 0
            placeholders = ", ".join("?" for _ in to_close)
            note_sql = ", event_note = COALESCE(event_note || ' | ', '') || ?" if event_note else ""
            params: list[Any] = [new_status, now_iso, now_ep]
            if event_note:
                params.append(event_note)
            params.extend(to_close)
            cur = self._conn.execute(
                f"UPDATE dtc_events SET status = ?, cleared_at = ?, cleared_epoch = ?{note_sql} WHERE id IN ({placeholders})",
                params,
            )
            return int(cur.rowcount or 0)

    def resolve_absent_live_dtcs(
        self,
        session_id: str,
        present_codes: set[str],
        cleared_epoch: Optional[float] = None,
    ) -> int:
        """Call ONLY after a successful live ECU read returning a complete code list."""
        now_iso = utc_now_iso()
        now_ep = float(cleared_epoch if cleared_epoch is not None else time.time())
        keep = {c.upper().strip() for c in present_codes}
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, code FROM dtc_events WHERE session_id = ? AND is_simulated = 0 AND status IN ('ACTIVE', 'PENDING')",
                (session_id,),
            ).fetchall()
            to_close = [int(r["id"]) for r in rows if str(r["code"]).upper() not in keep]
            if not to_close:
                return 0
            placeholders = ", ".join("?" for _ in to_close)
            cur = self._conn.execute(
                f"UPDATE dtc_events SET status = 'NOT_REPORTED', cleared_at = ?, cleared_epoch = ?, "
                f"event_note = COALESCE(event_note || ' | ', '') || 'Absent on subsequent successful read' "
                f"WHERE id IN ({placeholders})",
                [now_iso, now_ep, *to_close],
            )
            return int(cur.rowcount or 0)

    def get_active_dtcs(self, session_id: Optional[str] = None) -> list[dict[str, Any]]:
        sid = self._resolve_read_session_id(session_id)
        with self._lock:
            if sid is not None:
                rows = self._conn.execute(
                    "SELECT * FROM dtc_events WHERE session_id = ? AND status IN ('ACTIVE', 'PENDING') "
                    "ORDER BY COALESCE(detected_epoch, 0) DESC, id DESC",
                    (sid,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM dtc_events WHERE status IN ('ACTIVE', 'PENDING') "
                    "ORDER BY COALESCE(detected_epoch, 0) DESC, id DESC"
                ).fetchall()
        return [self._format_dtc_row(r) for r in rows]

    def get_dtc_history(self, limit: int = 50, session_id: Optional[str] = None) -> list[dict[str, Any]]:
        lim = max(1, min(500, int(limit)))
        sid = self._resolve_read_session_id(session_id)
        with self._lock:
            if sid is not None:
                rows = self._conn.execute(
                    "SELECT * FROM dtc_events WHERE session_id = ? "
                    "ORDER BY COALESCE(detected_epoch, 0) DESC, id DESC LIMIT ?",
                    (sid, lim),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM dtc_events ORDER BY COALESCE(detected_epoch, 0) DESC, id DESC LIMIT ?",
                    (lim,),
                ).fetchall()
        return [self._format_dtc_row(r) for r in rows]

    # ------------------------------------------------------------------
    # Anomalies
    # ------------------------------------------------------------------
    def insert_anomaly(
        self,
        engine_state: str,
        detector: str,
        anomaly_score: float,
        severity: str,
        top_pids: list[dict[str, Any]],
        snapshot: dict[str, Any],
        summary: str = "",
        *,
        session_id: Optional[str] = None,
        source_kind: Optional[str] = None,
        is_simulated: Optional[bool] = None,
    ) -> int:
        ts = snapshot.get("timestamp") or utc_now_iso()
        epoch = float(snapshot.get("epoch") if snapshot.get("epoch") is not None else time.time())
        sim = bool(snapshot.get("is_injected")) if is_simulated is None else bool(is_simulated)
        with self._lock:
            sid = self._resolve_write_session_id(session_id)
            kind = source_kind or snapshot.get("source_kind") or self._session_source_kind(sid)
            cur = self._conn.execute(
                """
                INSERT INTO anomaly_events
                    (timestamp, epoch, engine_state, detector, anomaly_score, severity,
                     top_pids_json, snapshot_json, summary, session_id, source_kind, is_simulated)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    epoch,
                    engine_state,
                    detector,
                    float(anomaly_score),
                    severity,
                    json.dumps(top_pids),
                    json.dumps(snapshot),
                    summary,
                    sid,
                    kind,
                    1 if sim else 0,
                ),
            )
            return int(cur.lastrowid)

    def get_recent_anomalies(self, limit: int = 20, session_id: Optional[str] = None) -> list[dict[str, Any]]:
        lim = max(1, min(500, int(limit)))
        sid = self._resolve_read_session_id(session_id)
        with self._lock:
            if sid is not None:
                rows = self._conn.execute(
                    "SELECT * FROM anomaly_events WHERE session_id = ? ORDER BY epoch DESC, id DESC LIMIT ?",
                    (sid, lim),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM anomaly_events ORDER BY epoch DESC, id DESC LIMIT ?",
                    (lim,),
                ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["top_pids"] = json.loads(item.pop("top_pids_json", "[]"))
            item["snapshot"] = json.loads(item.pop("snapshot_json", "{}"))
            item["is_simulated"] = bool(item.get("is_simulated") or item["snapshot"].get("is_injected"))
            out.append(item)
        return out

    # ------------------------------------------------------------------
    # Diagnostic Session Summary & Timeline
    # ------------------------------------------------------------------
    def _compute_session_runs(
        self,
        session_id: str,
        start_epoch: Optional[float] = None,
        end_epoch: Optional[float] = None,
        gap_threshold_s: float = 10.0,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Scan session telemetry in bounded chunks to derive stale periods and simulated fault runs."""
        stale_periods: list[dict[str, Any]] = []
        fault_runs: list[dict[str, Any]] = []
        clauses = ["session_id = ?"]
        params: list[Any] = [session_id]
        if start_epoch is not None:
            clauses.append("epoch >= ?")
            params.append(float(start_epoch))
        if end_epoch is not None:
            clauses.append("epoch <= ?")
            params.append(float(end_epoch))
        where = " AND ".join(clauses)

        cur_stale: Optional[dict[str, Any]] = None
        cur_fault: Optional[dict[str, Any]] = None
        prev_ep: Optional[float] = None
        prev_ts: Optional[str] = None

        with self._lock:
            cursor = self._conn.execute(
                f"SELECT epoch, timestamp, data_stale, connection_state, is_injected, fault_tag "
                f"FROM telemetry_logs WHERE {where} ORDER BY epoch ASC, id ASC",
                params,
            )
            while True:
                batch = cursor.fetchmany(500)
                if not batch:
                    break
                for row in batch:
                    ep = float(row["epoch"])
                    ts = str(row["timestamp"])
                    is_stale = bool(row["data_stale"]) or row["connection_state"] in {"CONNECTED_STALE", "DISCONNECTED"}
                    is_inj = bool(row["is_injected"])
                    ftag = row["fault_tag"] or ("simulated" if is_inj else None)

                    if prev_ep is not None and (ep - prev_ep) > gap_threshold_s:
                        stale_periods.append(
                            {
                                "kind": "telemetry_gap",
                                "start_epoch": prev_ep,
                                "end_epoch": ep,
                                "start_at": prev_ts,
                                "end_at": ts,
                                "duration_s": round(ep - prev_ep, 2),
                                "samples": 0,
                                "reason": f"Gap of {ep - prev_ep:.1f}s between telemetry observations",
                            }
                        )

                    if is_stale:
                        if cur_stale is None:
                            cur_stale = {
                                "kind": "stale_readings",
                                "start_epoch": ep,
                                "end_epoch": ep,
                                "start_at": ts,
                                "end_at": ts,
                                "duration_s": 0.0,
                                "samples": 1,
                                "reason": f"Source state: {row['connection_state'] or 'STALE'}",
                            }
                        else:
                            cur_stale["end_epoch"] = ep
                            cur_stale["end_at"] = ts
                            cur_stale["samples"] += 1
                            cur_stale["duration_s"] = round(ep - cur_stale["start_epoch"], 2)
                    elif cur_stale is not None:
                        stale_periods.append(cur_stale)
                        cur_stale = None

                    if is_inj:
                        if cur_fault is None or cur_fault["fault_tag"] != ftag:
                            if cur_fault is not None:
                                fault_runs.append(cur_fault)
                            cur_fault = {
                                "fault_tag": ftag,
                                "start_epoch": ep,
                                "end_epoch": ep,
                                "start_at": ts,
                                "end_at": ts,
                                "samples": 1,
                                "duration_s": 0.0,
                            }
                        else:
                            cur_fault["end_epoch"] = ep
                            cur_fault["end_at"] = ts
                            cur_fault["samples"] += 1
                            cur_fault["duration_s"] = round(ep - cur_fault["start_epoch"], 2)
                    elif cur_fault is not None:
                        fault_runs.append(cur_fault)
                        cur_fault = None

                    prev_ep = ep
                    prev_ts = ts

        if cur_stale is not None:
            stale_periods.append(cur_stale)
        if cur_fault is not None:
            fault_runs.append(cur_fault)
        return stale_periods, fault_runs

    def get_session_summary(self, session_id: str) -> Optional[dict[str, Any]]:
        session = self.get_session(session_id)
        if session is None:
            return None
        with self._lock:
            pid_counts_expr = ", ".join(f"COUNT({pid}) AS c_{pid}" for pid in UNIFIED_PIDS)
            stats = self._conn.execute(
                f"""
                SELECT
                    COUNT(*) AS total_rows,
                    SUM(CASE WHEN data_stale = 1 THEN 1 ELSE 0 END) AS stale_rows,
                    SUM(CASE WHEN is_injected = 1 THEN 1 ELSE 0 END) AS injected_rows,
                    MIN(epoch) AS first_epoch,
                    MAX(epoch) AS last_epoch,
                    MIN(timestamp) AS first_at,
                    MAX(timestamp) AS last_at,
                    {pid_counts_expr}
                FROM telemetry_logs
                WHERE session_id = ?
                """,
                (session_id,),
            ).fetchone()
            dtc_counts_rows = self._conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM dtc_events WHERE session_id = ? GROUP BY status",
                (session_id,),
            ).fetchall()
            anom_counts_rows = self._conn.execute(
                "SELECT severity, COUNT(*) AS cnt FROM anomaly_events WHERE session_id = ? GROUP BY severity",
                (session_id,),
            ).fetchall()

        total_rows = int(stats["total_rows"] or 0)
        coverage: dict[str, dict[str, Any]] = {}
        core_present_pids: list[str] = []
        core_missing_pids: list[str] = []
        for pid in UNIFIED_PIDS:
            cnt = int(stats[f"c_{pid}"] or 0)
            pct = round((cnt / total_rows) * 100.0, 1) if total_rows > 0 else 0.0
            coverage[pid] = {"non_null": cnt, "total": total_rows, "pct": pct}
            if pid in CORE_DIAGNOSTIC_PIDS:
                if cnt > 0:
                    core_present_pids.append(pid)
                else:
                    core_missing_pids.append(pid)

        stale_periods, fault_runs = self._compute_session_runs(session_id)
        dtc_by_status = {str(r["status"]): int(r["cnt"]) for r in dtc_counts_rows}
        anom_by_severity = {str(r["severity"]): int(r["cnt"]) for r in anom_counts_rows}

        return {
            **session,
            "telemetry_count": total_rows,
            "stale_sample_count": int(stats["stale_rows"] or 0),
            "simulated_sample_count": int(stats["injected_rows"] or 0),
            "first_telemetry_epoch": stats["first_epoch"],
            "last_telemetry_epoch": stats["last_epoch"],
            "first_telemetry_at": stats["first_at"],
            "last_telemetry_at": stats["last_at"],
            "duration_s": (
                round(float(stats["last_epoch"]) - float(stats["first_epoch"]), 2)
                if stats["first_epoch"] is not None and stats["last_epoch"] is not None
                else 0.0
            ),
            "core_sensors_present": len(core_present_pids),
            "core_sensors_expected": len(CORE_DIAGNOSTIC_PIDS),
            "core_present_pids": core_present_pids,
            "core_missing_pids": core_missing_pids,
            "coverage": coverage,
            "stale_periods": stale_periods[:50],
            "stale_period_count": len(stale_periods),
            "simulated_fault_runs": fault_runs[:50],
            "dtc_by_status": dtc_by_status,
            "dtc_total": sum(dtc_by_status.values()),
            "anomaly_by_severity": anom_by_severity,
            "anomaly_total": sum(anom_by_severity.values()),
        }

    def get_session_timeline(
        self,
        session_id: str,
        start_epoch: Optional[float] = None,
        end_epoch: Optional[float] = None,
        event_types: Optional[set[str]] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Return bounded chronological timeline events for one diagnostic session."""
        lim = max(1, min(200, int(limit)))
        off = max(0, int(offset))
        wanted = {t.upper() for t in event_types} if event_types else {"DTC", "ANOMALY", "STALE", "SIMULATED"}
        events: list[dict[str, Any]] = []

        if "DTC" in wanted:
            with self._lock:
                dtc_rows = self._conn.execute(
                    "SELECT * FROM dtc_events WHERE session_id = ? ORDER BY COALESCE(detected_epoch, 0) ASC, id ASC LIMIT 500",
                    (session_id,),
                ).fetchall()
            for r in dtc_rows:
                d = self._format_dtc_row(r)
                det_ep = d.get("detected_epoch")
                if det_ep is None:
                    det_ep = _parse_iso_epoch(d.get("detected_at")) or 0.0
                if (start_epoch is None or det_ep >= start_epoch) and (end_epoch is None or det_ep <= end_epoch):
                    events.append(
                        {
                            "event_id": f"dtc-det-{d['id']}",
                            "event_type": "DTC",
                            "subtype": "DTC_DETECTED",
                            "epoch": float(det_ep),
                            "timestamp": d.get("detected_at"),
                            "severity": d.get("severity") or "MINOR",
                            "title": f"{d['code']} recorded ({d['status']})",
                            "summary": d.get("meaning") or "Definition unavailable",
                            "is_simulated": bool(d.get("is_simulated")),
                            "source_kind": d.get("source_kind"),
                            "details": {
                                "code": d["code"],
                                "status": d["status"],
                                "domain": d.get("domain"),
                                "dtc_source": d.get("dtc_source"),
                                "verification_status": d.get("verification_status"),
                                "snapshot_origin": d.get("snapshot_origin"),
                                "observation_snapshot": d.get("observation_snapshot") or {},
                                "event_note": d.get("event_note"),
                            },
                        }
                    )
                if d.get("cleared_at"):
                    clr_ep = d.get("cleared_epoch")
                    if clr_ep is None:
                        clr_ep = _parse_iso_epoch(d.get("cleared_at")) or det_ep
                    if (start_epoch is None or clr_ep >= start_epoch) and (end_epoch is None or clr_ep <= end_epoch):
                        events.append(
                            {
                                "event_id": f"dtc-clr-{d['id']}",
                                "event_type": "DTC",
                                "subtype": f"DTC_{d['status']}",
                                "epoch": float(clr_ep),
                                "timestamp": d.get("cleared_at"),
                                "severity": "INFO",
                                "title": f"{d['code']} left active ({d['status']})",
                                "summary": d.get("event_note") or f"Status transitioned to {d['status']} (local record only).",
                                "is_simulated": bool(d.get("is_simulated")),
                                "source_kind": d.get("source_kind"),
                                "details": {
                                    "code": d["code"],
                                    "status": d["status"],
                                    "dtc_source": d.get("dtc_source"),
                                    "verification_status": d.get("verification_status"),
                                    "event_note": d.get("event_note"),
                                },
                            }
                        )

        if "ANOMALY" in wanted:
            clauses = ["session_id = ?"]
            params: list[Any] = [session_id]
            if start_epoch is not None:
                clauses.append("epoch >= ?")
                params.append(float(start_epoch))
            if end_epoch is not None:
                clauses.append("epoch <= ?")
                params.append(float(end_epoch))
            with self._lock:
                anom_rows = self._conn.execute(
                    f"SELECT * FROM anomaly_events WHERE {' AND '.join(clauses)} ORDER BY epoch ASC, id ASC LIMIT 500",
                    params,
                ).fetchall()
            for r in anom_rows:
                top_pids = json.loads(r["top_pids_json"] or "[]")
                snap = json.loads(r["snapshot_json"] or "{}")
                is_sim = bool(r["is_simulated"] or snap.get("is_injected"))
                # Keep only scalar sensor readings for observation context
                obs = {pid: snap.get(pid) for pid in UNIFIED_PIDS if pid in snap}
                events.append(
                    {
                        "event_id": f"anom-{r['id']}",
                        "event_type": "ANOMALY",
                        "subtype": r["detector"],
                        "epoch": float(r["epoch"]),
                        "timestamp": r["timestamp"],
                        "severity": r["severity"],
                        "title": f"{r['severity']} anomaly ({r['detector']}, score={float(r['anomaly_score']):.2f})",
                        "summary": r["summary"] or "Statistical deviation vs rolling baseline",
                        "is_simulated": is_sim,
                        "source_kind": r["source_kind"],
                        "details": {
                            "engine_state": r["engine_state"],
                            "detector": r["detector"],
                            "anomaly_score": float(r["anomaly_score"]),
                            "top_pids": top_pids,
                            "snapshot_origin": "AUTOSAGE_OBSERVATION",
                            "observation_snapshot": obs,
                            "fault_tag": snap.get("fault_tag"),
                        },
                    }
                )

        if "STALE" in wanted or "SIMULATED" in wanted:
            stale_periods, fault_runs = self._compute_session_runs(
                session_id, start_epoch=start_epoch, end_epoch=end_epoch
            )
            if "STALE" in wanted:
                for idx, sp in enumerate(stale_periods[:100]):
                    events.append(
                        {
                            "event_id": f"stale-{idx}-{int(sp['start_epoch'])}",
                            "event_type": "STALE",
                            "subtype": sp["kind"].upper(),
                            "epoch": float(sp["start_epoch"]),
                            "timestamp": sp["start_at"],
                            "severity": "LIMITED",
                            "title": "Stale / missing telemetry period" if sp["kind"] == "stale_readings" else "Telemetry gap",
                            "summary": f"{sp['reason']} ({sp['duration_s']}s, {sp['samples']} stale ticks)",
                            "is_simulated": False,
                            "source_kind": None,
                            "details": sp,
                        }
                    )
            if "SIMULATED" in wanted:
                for idx, fr in enumerate(fault_runs[:100]):
                    events.append(
                        {
                            "event_id": f"sim-{idx}-{int(fr['start_epoch'])}",
                            "event_type": "SIMULATED",
                            "subtype": "INJECTED_FAULT",
                            "epoch": float(fr["start_epoch"]),
                            "timestamp": fr["start_at"],
                            "severity": "INFO",
                            "title": f"Simulated {fr['fault_tag']} fault run",
                            "summary": f"Replay-only injection active for {fr['samples']} ticks ({fr['duration_s']}s).",
                            "is_simulated": True,
                            "source_kind": "replay",
                            "details": fr,
                        }
                    )

        events.sort(key=lambda e: (e["epoch"], e["event_id"]))
        total = len(events)
        page = events[off : off + lim]
        return {
            "session_id": session_id,
            "total": total,
            "limit": lim,
            "offset": off,
            "has_more": (off + lim) < total,
            "events": page,
        }

    # ------------------------------------------------------------------
    # Knowledge Base: SQLite FTS5 Primary + Optional sqlite-vec
    # ------------------------------------------------------------------
    def clear_kb(self) -> None:
        with self._lock:
            if self.vec_loaded:
                self._conn.execute("DELETE FROM kb_vectors;")
            self._conn.execute("DELETE FROM kb_documents;")
            self._conn.execute("INSERT INTO kb_fts(kb_fts) VALUES('rebuild');")

    def count_kb_documents(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM kb_documents").fetchone()
        return int(row["cnt"]) if row else 0

    def insert_kb_document(
        self,
        source: str,
        title: str,
        content: str,
        embedding: Optional[Iterable[float]] = None,
        domain: Optional[str] = None,
        code: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO kb_documents (source, title, domain, code, content, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (source, title, domain, code, content, json.dumps(metadata or {})),
            )
            doc_id = int(cur.lastrowid)
            self._conn.execute(
                "INSERT INTO kb_fts (rowid, title, code, domain, content) VALUES (?, ?, ?, ?, ?)",
                (doc_id, title or "", code or "", domain or "", content),
            )
            if self.vec_loaded and embedding is not None:
                vec = np.asarray(list(embedding), dtype=np.float32)
                if vec.shape[0] != self.embedding_dim:
                    raise ValueError(f"Expected embedding dim {self.embedding_dim}, got {vec.shape[0]}")
                self._conn.execute(
                    "INSERT INTO kb_vectors (doc_id, embedding) VALUES (?, ?)",
                    (doc_id, vec.tobytes()),
                )
            return doc_id

    def search_kb_fts(self, query: str, top_k: int = 4) -> list[dict[str, Any]]:
        tokens = [t for t in re.findall(r"[a-zA-Z0-9_]+", query) if len(t) >= 2]
        if not tokens:
            return []
        fts_query = " OR ".join(f'"{t}"' for t in tokens[:12])
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    d.id AS doc_id,
                    bm25(kb_fts) AS rank,
                    d.source,
                    d.title,
                    d.domain,
                    d.code,
                    d.content,
                    d.metadata_json
                FROM kb_fts
                JOIN kb_documents d ON d.id = kb_fts.rowid
                WHERE kb_fts MATCH ?
                ORDER BY rank ASC
                LIMIT ?
                """,
                (fts_query, top_k),
            ).fetchall()

        results = []
        for r in rows:
            raw_bm25 = float(r["rank"])
            score = max(0.0, min(1.0, abs(raw_bm25) / (abs(raw_bm25) + 3.0)))
            results.append(
                {
                    "doc_id": int(r["doc_id"]),
                    "source": r["source"],
                    "title": r["title"],
                    "domain": r["domain"],
                    "code": r["code"],
                    "content": r["content"],
                    "bm25": round(raw_bm25, 4),
                    "similarity": round(score, 4),
                    "retrieval_backend": "sqlite_fts5",
                    "metadata": json.loads(r["metadata_json"] or "{}"),
                }
            )
        return results

    def search_kb_vectors(self, query_embedding: Iterable[float], top_k: int = 5) -> list[dict[str, Any]]:
        if not self.vec_loaded:
            raise RuntimeError("sqlite-vec is not enabled on this Database instance.")
        vec = np.asarray(list(query_embedding), dtype=np.float32)
        if vec.shape[0] != self.embedding_dim:
            raise ValueError(f"Expected embedding dim {self.embedding_dim}, got {vec.shape[0]}")
        blob = vec.tobytes()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    v.doc_id,
                    v.distance,
                    d.source,
                    d.title,
                    d.domain,
                    d.code,
                    d.content,
                    d.metadata_json
                FROM kb_vectors v
                JOIN kb_documents d ON d.id = v.doc_id
                WHERE v.embedding MATCH ?
                  AND k = ?
                ORDER BY v.distance ASC
                """,
                (blob, top_k),
            ).fetchall()

        results = []
        for r in rows:
            dist = float(r["distance"])
            similarity = max(0.0, min(1.0, 1.0 - (dist * dist) / 2.0))
            results.append(
                {
                    "doc_id": int(r["doc_id"]),
                    "source": r["source"],
                    "title": r["title"],
                    "domain": r["domain"],
                    "code": r["code"],
                    "content": r["content"],
                    "distance": round(dist, 4),
                    "similarity": round(similarity, 4),
                    "retrieval_backend": "sqlite_vec",
                    "metadata": json.loads(r["metadata_json"] or "{}"),
                }
            )
        return results
