"""Focused regression tests for AutoSage local v2 milestone:
- Session isolation & durable session identity
- Idempotent v1->v2 SQLite migration and rollback recovery
- Replay synthetic DTC lifecycle & cross-source history isolation
- Live DTC read status distinction (ok vs unavailable vs error)
- SocketCAN receive-only freshness, malformed/partial/unrelated frames, silence, disconnect, reconnect
- DTC provenance & AutoSage observation snapshot labeling
- Diagnostic Session Timeline bounded queries & allowlisted Markdown report export
- API input validation, replay catalog containment, voice upload bounds & audio cleanup
"""

from __future__ import annotations

import io
import json
import socket
import sqlite3
import struct
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.ai.model_manager import ModelManager
from src.diagnostics.triage import SeverityTriage
from src.ingestion.can_source import SocketCANSource
from src.ingestion.obd_source import OBDSource
from src.main import MAX_VOICE_UPLOAD_BYTES, create_app, main as app_main
from src.storage.db import LEGACY_SESSION_ID, RUNTIME_SCHEMA_VERSION, Database
from src.storage.rag_indexer import RAGIndexer
from src.storage.report import EXCLUDED_SENSITIVE_FIELDS, generate_session_markdown_report

ROOT = Path(__file__).resolve().parents[1]
VED_REPLAY = ROOT / "data/runtime/replay_ved_apache2.csv"


def _create_disposable_v1_db(path: Path) -> None:
    """Create a realistic v1-schema SQLite DB with legacy rows and an extra table."""
    con = sqlite3.connect(str(path))
    con.executescript(
        """
        CREATE TABLE telemetry_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            epoch REAL NOT NULL,
            RPM REAL, SPEED REAL, ECT REAL, MAF REAL, MAP REAL, IAT REAL,
            SHRTFT1 REAL, LONGFT1 REAL, O2_B1S1 REAL, TP REAL, LOAD_PCT REAL,
            VPWR REAL, FUEL_RATE REAL, FRP REAL,
            is_injected INTEGER NOT NULL DEFAULT 0,
            fault_tag TEXT
        );
        CREATE TABLE dtc_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            meaning TEXT, domain TEXT, severity TEXT DEFAULT 'MINOR',
            freeze_frame TEXT,
            detected_at TEXT NOT NULL,
            cleared_at TEXT
        );
        CREATE TABLE anomaly_events (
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
        CREATE TABLE extra_v1_meta (k TEXT PRIMARY KEY, v TEXT);
        INSERT INTO extra_v1_meta VALUES ('preserved', 'yes');
        INSERT INTO telemetry_logs (timestamp, epoch, RPM, SPEED, MAF, is_injected)
            VALUES ('2026-12-01T10:00:00+00:00', 1764583200.0, 1500.0, 42.0, 11.2, 0);
        INSERT INTO dtc_events (code, status, meaning, domain, severity, freeze_frame, detected_at)
            VALUES ('P0171', 'ACTIVE', 'Old v1 lean note', 'Powertrain', 'MINOR', '{"RPM": 1500.0}', '2026-12-01T10:01:00+00:00');
        INSERT INTO anomaly_events (timestamp, epoch, engine_state, detector, anomaly_score, severity, top_pids_json, snapshot_json, summary)
            VALUES ('2026-12-01T10:02:00+00:00', 1764583320.0, 'ENGINE_ON', 'RollingEWMA+ZScore', 0.65, 'MINOR', '[]', '{}', 'Legacy anomaly');
        """
    )
    con.commit()
    con.close()


def test_v1_migration_preserves_rows_and_is_idempotent(tmp_path: Path) -> None:
    dbp = tmp_path / "v1_upgrade.db"
    _create_disposable_v1_db(dbp)

    # First upgrade
    db = Database(dbp)
    assert db.schema_version() == RUNTIME_SCHEMA_VERSION
    assert db.migration_report["from_version"] == 0
    assert db.migration_report["legacy_session_created"] is True
    assert db.migration_report["legacy_rows_tagged"] == {
        "telemetry_logs": 1,
        "dtc_events": 1,
        "anomaly_events": 1,
    }

    legacy = db.get_session(LEGACY_SESSION_ID)
    assert legacy is not None
    assert legacy["source_kind"] == "legacy"
    assert legacy["status"] == "LEGACY"
    assert "unknown source" in legacy["display_label"].lower()

    # Preserved legacy DTC labeled honestly
    dtcs = db.get_dtc_history(session_id=LEGACY_SESSION_ID)
    assert len(dtcs) == 1
    assert dtcs[0]["code"] == "P0171"
    assert dtcs[0]["snapshot_origin"] == "LEGACY_RECORDED_CONTEXT"
    assert dtcs[0]["verification_status"] == "UNVERIFIED_LEGACY"
    assert dtcs[0]["observation_snapshot"] == {"RPM": 1500.0}

    # Extra unknown v1 table untouched
    val = db._conn.execute("SELECT v FROM extra_v1_meta WHERE k='preserved'").fetchone()[0]
    assert val == "yes"
    db.close()

    # Re-opening is idempotent (no duplicate legacy rows or added columns)
    db2 = Database(dbp)
    assert db2.schema_version() == RUNTIME_SCHEMA_VERSION
    assert db2.migration_report["added_columns"] == []
    assert db2.migration_report["legacy_session_created"] is False
    assert db2.migration_report["legacy_rows_tagged"] == {
        "telemetry_logs": 0,
        "dtc_events": 0,
        "anomaly_events": 0,
    }
    assert len(db2.get_telemetry_window(session_id=LEGACY_SESSION_ID)) == 1
    db2.close()


def test_v1_migration_rollback_recovery(tmp_path: Path) -> None:
    dbp = tmp_path / "v1_rollback.db"
    _create_disposable_v1_db(dbp)

    # Simulate failure mid-migration -> transaction must roll back cleanly
    with pytest.raises(RuntimeError, match="Simulated migration failure"):
        Database(dbp, _fail_migration_step="after_backfill")

    # Verify DB stayed cleanly at v1 schema version with all original rows intact
    con = sqlite3.connect(str(dbp))
    assert con.execute("PRAGMA user_version").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM telemetry_logs").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM dtc_events").fetchone()[0] == 1
    cols = {r[1] for r in con.execute("PRAGMA table_info(telemetry_logs)").fetchall()}
    assert "session_id" not in cols
    con.close()

    # Recovery: opening normally succeeds cleanly
    db_ok = Database(dbp)
    assert db_ok.schema_version() == RUNTIME_SCHEMA_VERSION
    assert len(db_ok.get_telemetry_window(session_id=LEGACY_SESSION_ID)) == 1
    db_ok.close()


def test_replay_dtc_expiry_and_cross_source_isolation(tmp_path: Path) -> None:
    if not VED_REPLAY.exists():
        pytest.skip("data/runtime/replay_ved_apache2.csv not generated")

    dbp = tmp_path / "isolated.db"
    app_replay = create_app(
        mode="replay",
        profile_override="minimal",
        db_path=dbp,
        csv_path=VED_REPLAY,
        enable_background_loop=False,
    )
    with TestClient(app_replay) as client:
        replay_sid = app_replay.state.vgpt.session_id
        # Inject a non-simulated control DTC to confirm synthetic reset never clears it
        app_replay.state.vgpt.db.record_dtc(
            "P0101",
            status="ACTIVE",
            meaning="Test real record",
            session_id=replay_sid,
            source_kind="obd",
            is_simulated=False,
            dtc_source="test",
            verification_status="UNVERIFIED",
        )

        # Inject coolant fault for 2 ticks -> records simulated P0217 with AutoSage observation snapshot
        r = client.post("/api/fault/inject", json={"fault_type": "coolant", "intensity": 1.5, "duration_ticks": 2})
        assert r.status_code == 200
        active_now = app_replay.state.vgpt.db.get_active_dtcs(session_id=replay_sid)
        p0217_rows = [d for d in active_now if d["code"] == "P0217"]
        assert len(p0217_rows) == 1
        assert p0217_rows[0]["is_simulated"] is True
        assert p0217_rows[0]["snapshot_origin"] == "AUTOSAGE_OBSERVATION"
        assert p0217_rows[0]["freeze_frame"] is None
        assert p0217_rows[0]["verification_status"] == "UNVERIFIED_STARTER_ENTRY"
        assert "starter" in str(p0217_rows[0]["dtc_source"]).lower()

        # Tick 2 (last active tick) then ticks 3 & 4 (expired)
        app_replay.state.vgpt.process_one_tick()
        app_replay.state.vgpt.process_one_tick()
        app_replay.state.vgpt.process_one_tick()

        assert app_replay.state.vgpt.adapter.get_active_fault() is None
        active_after = [d["code"] for d in app_replay.state.vgpt.db.get_active_dtcs(session_id=replay_sid)]
        assert "P0217" not in active_after
        assert "P0101" in active_after

        # Historical P0217 event remains in replay session as EXPIRED
        hist_p0217 = [
            d for d in app_replay.state.vgpt.db.get_dtc_history(session_id=replay_sid) if d["code"] == "P0217"
        ]
        assert len(hist_p0217) == 1
        assert hist_p0217[0]["status"] == "EXPIRED"

        # Manual synthetic reset MUST NOT clear non-simulated P0101
        r_clr = client.post("/api/fault/inject", json={"fault_type": "clear", "intensity": 1.0, "duration_ticks": 1})
        assert r_clr.status_code == 200
        assert [d["code"] for d in app_replay.state.vgpt.db.get_active_dtcs(session_id=replay_sid)] == ["P0101"]

        # Switching replay source starts a new isolated session
        r_sw = client.post("/api/settings", json={"replay_source": "data/runtime/replay_ved_apache2.csv"})
        assert r_sw.status_code == 200
        new_replay_sid = r_sw.json()["session_id"]
        assert new_replay_sid != replay_sid
        assert client.get("/api/history").json()["active_dtcs"] == []

    # Open CAN-mode app on the SAME DB -> zero leak from replay sessions
    app_can = create_app(mode="can", profile_override="minimal", db_path=dbp, enable_background_loop=False)
    with TestClient(app_can) as c_can:
        h_can = c_can.get("/api/history").json()
        assert h_can["active_dtcs"] == []
        assert h_can["dtc_history"] == []
        assert h_can["anomalies"] == []

        # Minimal text diagnostics reads CAN session only (does not see replay's P0217/P0101)
        chat_can = c_can.post("/api/chat", json={"query": "What is the current health status?"}).json()
        assert chat_can["session_id"] == app_can.state.vgpt.session_id
        assert "P0217" not in chat_can["answer"]

        # Prior replay session remains explicitly reviewable via /api/sessions & timeline
        sess_list = c_can.get("/api/sessions").json()["sessions"]
        assert any(s["session_id"] == replay_sid for s in sess_list)
        tl = c_can.get(f"/api/sessions/{replay_sid}/timeline?event_types=DTC&limit=20").json()
        assert any(e["details"].get("code") == "P0217" for e in tl["events"])


def test_obd_read_dtcs_result_distinguishes_ok_unavailable_error() -> None:
    src = OBDSource()
    assert src.read_dtcs_result()["status"] == "unavailable"

    src.connected = True
    src._obd_mod = SimpleNamespace(
        commands=SimpleNamespace(
            GET_DTC=SimpleNamespace(mode=0x03),
            GET_CURRENT_DTC=SimpleNamespace(mode=0x07),
        )
    )
    # Successful empty read
    src._conn = SimpleNamespace(
        supports=lambda _c: True,
        query=lambda _c: SimpleNamespace(is_null=lambda: False, value=[]),
    )
    res_ok = src.read_dtcs_result()
    assert res_ok["status"] == "ok" and res_ok["dtcs"] == []

    # Null/unsupported read -> unavailable (must NOT be mistaken for empty ok)
    src._conn = SimpleNamespace(
        supports=lambda _c: True,
        query=lambda _c: SimpleNamespace(is_null=lambda: True, value=None),
    )
    assert src.read_dtcs_result()["status"] == "unavailable"

    # Exception during read -> error
    def _boom(_c):
        raise RuntimeError("ELM timeout")

    src._conn = SimpleNamespace(supports=lambda _c: True, query=_boom)
    res_err = src.read_dtcs_result()
    assert res_err["status"] == "error" and "ELM timeout" in res_err["error"]


def test_socketcan_freshness_partial_unrelated_timeout_disconnect_reconnect() -> None:
    class ScriptedSock:
        def __init__(self, actions):
            self.actions = list(actions)
            self.closed = False

        def recv(self, _n):
            if not self.actions:
                raise socket.timeout("empty")
            act = self.actions.pop(0)
            if isinstance(act, Exception):
                raise act
            return act

        def close(self):
            self.closed = True

    rpm_frame = struct.pack("=IB3x8s", 0x7E8, 8, bytes([4, 0x41, 0x0C, 0x1F, 0x40, 0, 0, 0]))  # 2000 rpm
    unrelated_frame = struct.pack("=IB3x8s", 0x123, 8, bytes([1, 2, 3, 4, 5, 6, 7, 8]))
    partial_rpm_frame = struct.pack("=IB3x8s", 0x7E8, 4, bytes([4, 0x41, 0x0C, 0x1F, 0, 0, 0, 0]))  # missing 2nd byte
    short_raw = b"\x01\x02\x03"

    can = SocketCANSource(stale_after_s=2.0)
    can.connected = True
    can._sock = ScriptedSock([
        rpm_frame,          # t=10.0 valid
        socket.timeout(),   # t=10.5 still fresh from t=10.0, MUST NOT refresh timestamp
        unrelated_frame,    # t=11.0 ignored, MUST NOT refresh
        partial_rpm_frame,  # t=11.5 malformed, MUST NOT refresh
        short_raw,          # t=12.0 malformed, MUST NOT refresh
        socket.timeout(),   # t=12.5 expired (>2.0s since t=10.0!)
        OSError("link down"),  # t=13.0 disconnect
    ])

    s1 = can.read_snapshot(now_monotonic=10.0)
    assert s1["RPM"] == 2000.0 and s1["data_stale"] is False and s1["connection_state"] == "CONNECTED_FRESH"

    s2 = can.read_snapshot(now_monotonic=10.5)
    assert s2["RPM"] == 2000.0 and s2["signal_age_s"]["RPM"] == 0.5
    assert can.last_valid_age_s(now_monotonic=10.5) == 0.5

    s3 = can.read_snapshot(now_monotonic=11.0)
    assert can.ignored_frame_count == 1
    assert s3["signal_age_s"]["RPM"] == 1.0

    s4 = can.read_snapshot(now_monotonic=11.5)
    assert can.malformed_frame_count == 1
    assert s4["signal_age_s"]["RPM"] == 1.5

    s5 = can.read_snapshot(now_monotonic=12.0)
    assert can.malformed_frame_count == 2
    assert s5["signal_age_s"]["RPM"] == 2.0

    # Prolonged silence past stale_after_s (2.0s): expired RPM becomes None, never current evidence
    s6 = can.read_snapshot(now_monotonic=12.5)
    assert s6["RPM"] is None
    assert s6["data_stale"] is True
    assert s6["connection_state"] == "CONNECTED_STALE"
    assert "RPM" in s6["stale_pids"]

    tri = SeverityTriage(ROOT / "config/pid_thresholds.yaml").classify(
        s6,
        SimpleNamespace(is_anomaly=False, detector="none", anomaly_score=0.0),
        data_stale=True,
        connection_state=s6["connection_state"],
    )
    assert tri.severity == "STALE" and tri.pill_color == "slate"

    # Disconnect on OSError
    s7 = can.read_snapshot(now_monotonic=13.0)
    assert s7 is None and can.connected is False
    assert can.connection_state() == "DISCONNECTED"

    # Reconnect resets stale counters cleanly and accepts fresh frame
    can.reset_session_state()
    can.connected = True
    can._sock = ScriptedSock([rpm_frame])
    s8 = can.read_snapshot(now_monotonic=20.0)
    assert s8["RPM"] == 2000.0 and s8["data_stale"] is False and can.malformed_frame_count == 0


def test_timeline_pagination_report_allowlist_and_unknown_dtc(tmp_path: Path) -> None:
    db = Database(tmp_path / "tl.db")
    indexer = RAGIndexer(db)
    indexer.build_index()

    unknown = indexer.describe_dtc("P9999")
    assert unknown["verification_status"] == "UNAVAILABLE"
    assert unknown["source"] == "none"

    sess = db.start_session("replay", "Walkthrough Test", source_ref="data/secret/path/file.csv", is_simulated=True)
    sid = sess["session_id"]
    base = 1765000000.0
    for i in range(10):
        db.insert_telemetry(
            {
                "timestamp": f"2026-12-06T10:00:{i:02d}+00:00",
                "epoch": base + i,
                "RPM": 1200.0 + i * 50,
                "SPEED": 30.0,
                "MAF": 8.5,
                "data_stale": i in (5, 6),
                "connection_state": "CONNECTED_STALE" if i in (5, 6) else "CONNECTED_FRESH",
                "is_injected": i in (3, 4),
                "fault_tag": "coolant" if i in (3, 4) else None,
            },
            session_id=sid,
        )
    db.record_dtc(
        "P0217",
        status="ACTIVE",
        meaning="Coolant overtemp",
        severity="MAJOR",
        session_id=sid,
        is_simulated=True,
        dtc_source="AutoSage starter table (dtc_starter.json)",
        verification_status="UNVERIFIED_STARTER_ENTRY",
        observation_snapshot={"ECT": 115.0, "RPM": 1350.0},
        snapshot_origin="AUTOSAGE_OBSERVATION",
        detected_epoch=base + 3,
    )
    db.expire_simulated_dtcs(sid, active_codes=set(), cleared_epoch=base + 5)

    p1 = db.get_session_timeline(sid, limit=2, offset=0)
    p2 = db.get_session_timeline(sid, limit=2, offset=2)
    assert len(p1["events"]) == 2 and p1["has_more"] is True
    assert p1["events"][0]["event_id"] != p2["events"][0]["event_id"]

    stale_only = db.get_session_timeline(sid, event_types={"STALE"})
    assert len(stale_only["events"]) == 1

    # Report excludes raw file paths & lists sensitive exclusions explicitly
    rep = generate_session_markdown_report(db, sid)
    md = rep["markdown"]
    assert "data/secret/path" not in md
    assert "P0217" in md
    assert "AUTOSAGE_OBSERVATION" in md
    assert set(rep["fields_excluded"]) == set(EXCLUDED_SENSITIVE_FIELDS)
    db.close()


def test_api_validation_containment_voice_bounds_and_loopback_guard(tmp_path: Path, monkeypatch) -> None:
    if not VED_REPLAY.exists():
        pytest.skip("data/runtime/replay_ved_apache2.csv not generated")

    app = create_app(
        mode="replay",
        profile_override="minimal",
        db_path=tmp_path / "api_guard.db",
        csv_path=VED_REPLAY,
        enable_background_loop=False,
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        # Invalid fault params return 400 (never 500)
        assert client.post("/api/fault/inject", json={"fault_type": "bogus", "intensity": 1.5, "duration_ticks": 5}).status_code == 400
        assert client.post("/api/fault/inject", json={"fault_type": "coolant", "intensity": 99.0, "duration_ticks": 5}).status_code == 400
        assert client.post("/api/fault/inject", json={"fault_type": "coolant", "intensity": 1.0, "duration_ticks": 0}).status_code == 400
        assert client.post("/api/fault/inject", json={"fault_type": "coolant", "intensity": 1.0, "duration_ticks": 9999}).status_code == 400

        # Replay source containment rejects prefix attacks / traversal
        for bad_src in ("../README.md", "data_evil/fake.csv", "data/kb/dtc_starter.json", "/etc/passwd"):
            assert client.post("/api/settings", json={"replay_source": bad_src}).status_code == 400

        # Oversized voice upload rejected with HTTP 413 & temp input deleted
        oversized = b"\x00" * (MAX_VOICE_UPLOAD_BYTES + 1024)
        r_big = client.post("/api/voice", files={"audio": ("big.wav", io.BytesIO(oversized), "audio/wav")})
        assert r_big.status_code == 413
        audio_dir = app.state.vgpt.audio_dir
        assert not list(audio_dir.glob("in_*.wav"))

        # Valid small WAV cleans up uploaded input file immediately
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 800)
        buf.seek(0)
        r_ok = client.post("/api/voice", files={"audio": ("ok.wav", buf, "audio/wav")})
        assert r_ok.status_code == 200
        assert not list(audio_dir.glob("in_*.wav"))

        # Audio download rejects path traversal and non-wav
        assert client.get("/api/audio/..%2Fsecret.wav").status_code in (400, 404)
        assert client.get("/api/audio/notes.txt").status_code == 400

    # Non-loopback host refused without --allow-remote
    monkeypatch.setattr("sys.argv", ["autosage", "--host", "0.0.0.0"])
    with pytest.raises(SystemExit, match="allow-remote"):
        app_main()
