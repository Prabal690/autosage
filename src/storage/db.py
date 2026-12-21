"""Lean SQLite storage layer with FTS5 primary KB search and optional sqlite-vec."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import numpy as np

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


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    """Thread-safe local SQLite database with built-in FTS5 (optional sqlite-vec)."""

    def __init__(
        self,
        db_path: str | Path = "vehicle_gpt.db",
        embedding_dim: int = 128,
        enable_vec: bool = False,
    ) -> None:
        self.db_path = str(db_path)
        self.embedding_dim = embedding_dim
        self.enable_vec = enable_vec
        self.vec_loaded = False
        self._lock = threading.RLock()
        self._conn = self._connect()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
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

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.executescript(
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
                    fault_tag TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_telemetry_epoch
                    ON telemetry_logs(epoch DESC);

                CREATE TABLE IF NOT EXISTS dtc_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    meaning TEXT,
                    domain TEXT,
                    severity TEXT DEFAULT 'MINOR',
                    freeze_frame TEXT,
                    detected_at TEXT NOT NULL,
                    cleared_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_dtc_status
                    ON dtc_events(status, detected_at DESC);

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
                    summary TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_anomaly_epoch
                    ON anomaly_events(epoch DESC);

                CREATE TABLE IF NOT EXISTS kb_documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    title TEXT,
                    domain TEXT,
                    code TEXT,
                    content TEXT NOT NULL,
                    metadata_json TEXT
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS kb_fts USING fts5(
                    title,
                    code,
                    domain,
                    content,
                    content='kb_documents',
                    content_rowid='id'
                );
                """
            )
            if self.vec_loaded:
                cur.execute(
                    f"""
                    CREATE VIRTUAL TABLE IF NOT EXISTS kb_vectors USING vec0(
                        doc_id INTEGER PRIMARY KEY,
                        embedding FLOAT[{self.embedding_dim}]
                    )
                    """
                )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # Telemetry
    # ------------------------------------------------------------------
    def insert_telemetry(self, snapshot: dict[str, Any]) -> int:
        ts = snapshot.get("timestamp") or utc_now_iso()
        epoch = float(snapshot.get("epoch") if snapshot.get("epoch") is not None else time.time())
        values = [snapshot.get(pid) for pid in UNIFIED_PIDS]
        is_injected = 1 if snapshot.get("is_injected") else 0
        fault_tag = snapshot.get("fault_tag")

        cols = ", ".join(UNIFIED_PIDS)
        placeholders = ", ".join("?" for _ in UNIFIED_PIDS)
        sql = (
            f"INSERT INTO telemetry_logs (timestamp, epoch, {cols}, is_injected, fault_tag) "
            f"VALUES (?, ?, {placeholders}, ?, ?)"
        )
        with self._lock:
            cur = self._conn.execute(sql, [ts, epoch, *values, is_injected, fault_tag])
            self._conn.commit()
            return int(cur.lastrowid)

    def get_latest_telemetry(self) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM telemetry_logs ORDER BY epoch DESC, id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def get_telemetry_window(
        self,
        limit: int = 300,
        since_epoch: Optional[float] = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            if since_epoch is not None:
                rows = self._conn.execute(
                    "SELECT * FROM telemetry_logs WHERE epoch >= ? ORDER BY epoch ASC, id ASC LIMIT ?",
                    (since_epoch, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM (SELECT * FROM telemetry_logs ORDER BY epoch DESC, id DESC LIMIT ?) "
                    "ORDER BY epoch ASC, id ASC",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_sensor_trend(self, pid: str, days: int = 14, max_points: int = 120) -> dict[str, Any]:
        pid_upper = pid.upper()
        if pid_upper not in UNIFIED_PIDS:
            raise ValueError(f"Unsupported PID '{pid}'. Must be one of {UNIFIED_PIDS}")

        cutoff = time.time() - max(1, days) * 86400.0
        with self._lock:
            stats_row = self._conn.execute(
                f"""
                SELECT
                    COUNT({pid_upper}) AS count,
                    MIN({pid_upper}) AS min_val,
                    MAX({pid_upper}) AS max_val,
                    AVG({pid_upper}) AS avg_val
                FROM telemetry_logs
                WHERE epoch >= ? AND {pid_upper} IS NOT NULL
                """,
                (cutoff,),
            ).fetchone()
            rows = self._conn.execute(
                f"""
                SELECT timestamp, epoch, {pid_upper} AS value
                FROM telemetry_logs
                WHERE epoch >= ? AND {pid_upper} IS NOT NULL
                ORDER BY epoch ASC, id ASC
                """,
                (cutoff,),
            ).fetchall()

        series = [{"timestamp": r["timestamp"], "epoch": r["epoch"], "value": r["value"]} for r in rows]
        if len(series) > max_points:
            step = max(1, len(series) // max_points)
            series = series[::step][-max_points:]

        latest_val = series[-1]["value"] if series else None
        delta = (series[-1]["value"] - series[0]["value"]) if len(series) >= 2 else 0.0
        return {
            "pid": pid_upper,
            "days": days,
            "count": int(stats_row["count"] or 0),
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
    def record_dtc(
        self,
        code: str,
        status: str = "ACTIVE",
        meaning: str = "",
        domain: str = "Powertrain",
        severity: str = "MINOR",
        freeze_frame: Optional[dict[str, Any]] = None,
    ) -> int:
        code = code.upper().strip()
        with self._lock:
            if status == "ACTIVE":
                existing = self._conn.execute(
                    "SELECT id FROM dtc_events WHERE code = ? AND status = 'ACTIVE'",
                    (code,),
                ).fetchone()
                if existing:
                    return int(existing["id"])
            cur = self._conn.execute(
                """
                INSERT INTO dtc_events (code, status, meaning, domain, severity, freeze_frame, detected_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    code,
                    status,
                    meaning,
                    domain,
                    severity,
                    json.dumps(freeze_frame or {}),
                    utc_now_iso(),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def clear_active_dtcs(self, code: Optional[str] = None) -> int:
        """Archive local SQLite DTC rows (for Replay UI reset only; NEVER clears vehicle ECU DTCs)."""
        now = utc_now_iso()
        with self._lock:
            if code:
                cur = self._conn.execute(
                    "UPDATE dtc_events SET status = 'CLEARED', cleared_at = ? WHERE code = ? AND status = 'ACTIVE'",
                    (now, code.upper().strip()),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE dtc_events SET status = 'CLEARED', cleared_at = ? WHERE status = 'ACTIVE'",
                    (now,),
                )
            self._conn.commit()
            return cur.rowcount

    def get_active_dtcs(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM dtc_events WHERE status IN ('ACTIVE', 'PENDING') ORDER BY detected_at DESC, id DESC"
            ).fetchall()
        results = []
        for r in rows:
            d = dict(r)
            try:
                d["freeze_frame"] = json.loads(d.get("freeze_frame") or "{}")
            except json.JSONDecodeError:
                d["freeze_frame"] = {}
            results.append(d)
        return results

    def get_dtc_history(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM dtc_events ORDER BY detected_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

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
    ) -> int:
        ts = snapshot.get("timestamp") or utc_now_iso()
        epoch = float(snapshot.get("epoch") if snapshot.get("epoch") is not None else time.time())
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO anomaly_events
                    (timestamp, epoch, engine_state, detector, anomaly_score, severity, top_pids_json, snapshot_json, summary)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_recent_anomalies(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM anomaly_events ORDER BY epoch DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["top_pids"] = json.loads(item.pop("top_pids_json", "[]"))
            item["snapshot"] = json.loads(item.pop("snapshot_json", "{}"))
            out.append(item)
        return out

    # ------------------------------------------------------------------
    # Knowledge Base: SQLite FTS5 Primary + Optional sqlite-vec
    # ------------------------------------------------------------------
    def clear_kb(self) -> None:
        with self._lock:
            if self.vec_loaded:
                self._conn.execute("DELETE FROM kb_vectors;")
            self._conn.execute("DELETE FROM kb_documents;")
            self._conn.execute("INSERT INTO kb_fts(kb_fts) VALUES('rebuild');")
            self._conn.commit()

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
            self._conn.commit()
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
            raw_bm25 = float(r["rank"])  # SQLite FTS5 bm25() returns negative values (more negative = better match)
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
