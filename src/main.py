"""AutoSage FastAPI + WebSocket entrypoint with session isolation, timeline, and hardened API boundaries."""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import logging
import math
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import uvicorn
from fastapi import FastAPI, File, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.ai.agent import VehicleGPTAgent
from src.ai.model_manager import ModelManager
from src.ai.voice import VoicePipeline
from src.diagnostics.rolling_detector import RollingAnomalyDetector
from src.diagnostics.triage import SeverityTriage, TriageResult
from src.ingestion.adapter import IngestionAdapter
from src.ingestion.can_source import SocketCANSource
from src.ingestion.obd_source import OBDSource
from src.ingestion.replay_source import ReplaySource
from src.storage.db import Database
from src.storage.rag_indexer import RAGIndexer
from src.storage.report import generate_session_markdown_report

logger = logging.getLogger("vehiclegpt")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

ROOT_DIR = Path(__file__).resolve().parent.parent
UI_DIR = Path(__file__).resolve().parent / "ui"
APP_VERSION = "2.0.0-rc.1"

MAX_VOICE_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB hard bound
AUDIO_UPLOAD_CHUNK_BYTES = 64 * 1024
AUDIO_RETENTION_SECONDS = 30 * 60  # 30 minutes
AUDIO_MAX_FILES = 40
ALLOWED_FAULT_TYPES: frozenset[str] = frozenset(
    {"coolant", "fuel", "throttle", "lorenz", "voltage", "clear", "none", "reset"}
)
ALLOWED_REPLAY_CATALOG: tuple[str, ...] = (
    "data/runtime/replay_ved_apache2.csv",
    "data/real_replay_sample.csv",
    "data/sample_replay.csv",
)
LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


class ChatRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    conversation_context: str = Field(default="", max_length=8000)
    skip_clarification: bool = False
    session_id: Optional[str] = Field(default=None, max_length=120)


class FaultInjectRequest(BaseModel):
    fault_type: str = Field(min_length=1, max_length=32)
    intensity: float = 1.5
    duration_ticks: int = 30


class SettingsUpdateRequest(BaseModel):
    profile: Optional[str] = None
    paused: Optional[bool] = None
    replay_source: Optional[str] = None


def _is_loopback(host: str) -> bool:
    return host.strip().lower() in LOOPBACK_HOSTS


def _safe_replay_catalog_paths() -> dict[str, Path]:
    """Return mapping of safe catalog relative path -> resolved existing Path."""
    out: dict[str, Path] = {}
    data_root = (ROOT_DIR / "data").resolve()
    for rel in ALLOWED_REPLAY_CATALOG:
        candidate = (ROOT_DIR / rel).resolve()
        try:
            is_contained = candidate.is_relative_to(data_root)
        except AttributeError:
            is_contained = data_root in candidate.parents
        if is_contained and candidate.suffix.lower() == ".csv" and candidate.is_file():
            out[rel] = candidate
    return out


class VehicleGPTAppState:
    """Holds shared singletons with strict per-session isolation across source transitions."""

    def __init__(
        self,
        mode: str = "replay",
        profile_override: Optional[str] = None,
        db_path: str | Path = "vehicle_gpt.db",
        csv_path: str | Path | None = None,
        audio_dir: Optional[Path] = None,
    ) -> None:
        self.mode = mode.lower().strip()
        if self.mode not in {"replay", "obd", "can"}:
            self.mode = "replay"

        self.db = Database(db_path=db_path)
        self.indexer = RAGIndexer(
            db=self.db,
            dtc_db_path=ROOT_DIR / "data/kb/dtc_starter.json",
            manuals_dir=ROOT_DIR / "data/kb",
        )
        self.indexer.build_index()

        self.model_manager = ModelManager(
            profiles_path=ROOT_DIR / "config/profiles.yaml",
            profile_override=profile_override,
        )
        self.agent = VehicleGPTAgent(
            db=self.db,
            indexer=self.indexer,
            model_manager=self.model_manager,
            thresholds_path=ROOT_DIR / "config/pid_thresholds.yaml",
        )
        self.voice = VoicePipeline(
            model_manager=self.model_manager,
            models_dir=ROOT_DIR / "models",
        )
        self.voice.start_wake_word_if_enabled()

        self.detector = RollingAnomalyDetector(thresholds_path=ROOT_DIR / "config/pid_thresholds.yaml")
        self.triage = SeverityTriage(thresholds_path=ROOT_DIR / "config/pid_thresholds.yaml")

        self._owns_audio_dir = audio_dir is None
        self.audio_dir = audio_dir or Path(tempfile.mkdtemp(prefix="vgpt_audio_"))
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self.clients: set[WebSocket] = set()
        self.latest_payload: dict[str, Any] = {}
        self._last_voice_alert_epoch: float = 0.0
        self._last_dtc_read_status: str = "not_yet_read"
        self._last_dtc_read_error: Optional[str] = None
        self._task: Optional[asyncio.Task[Any]] = None
        self._running = False
        self.paused = False
        self._tick_lock = threading.Lock()
        self._session_generation: int = 0
        self.session_id: str = ""
        self.current_session: dict[str, Any] = {}
        self.data_source_label = "REPLAY" if self.mode == "replay" else self.mode.upper()

        self.adapter: IngestionAdapter = self._build_adapter(self.mode, csv_path=csv_path)
        self._start_new_session(source_kind=self.mode, adapter=self.adapter)

    def _build_adapter(self, mode: str, csv_path: str | Path | None = None) -> IngestionAdapter:
        if mode == "obd":
            return OBDSource(thresholds_path=ROOT_DIR / "config/pid_thresholds.yaml")
        if mode == "can":
            return SocketCANSource(thresholds_path=ROOT_DIR / "config/pid_thresholds.yaml")
        return ReplaySource(
            csv_path=csv_path,
            thresholds_path=ROOT_DIR / "config/pid_thresholds.yaml",
            seed=42,
            simulated_clock=True,
        )

    def _start_new_session(self, source_kind: str, adapter: IngestionAdapter) -> dict[str, Any]:
        """Start a durable session and reset all session-scoped detector/cache state."""
        if self.session_id:
            self.db.end_session(self.session_id)

        if isinstance(adapter, ReplaySource):
            safe_ref = Path(adapter.csv_path).name
            label = f"Replay: {safe_ref}"
            is_sim = True
        elif isinstance(adapter, SocketCANSource):
            safe_ref = adapter.interface
            label = f"SocketCAN RX-only ({safe_ref})"
            is_sim = False
        else:
            safe_ref = getattr(adapter, "portstr", None) or "auto"
            label = "OBD-II Read-Only"
            is_sim = False

        sess = self.db.start_session(
            source_kind=source_kind,
            display_label=label,
            source_ref=safe_ref,
            is_simulated=is_sim,
            set_active=True,
        )
        self.session_id = str(sess["session_id"])
        self.current_session = sess
        self.agent.set_session_id(self.session_id)
        self.detector = RollingAnomalyDetector(thresholds_path=ROOT_DIR / "config/pid_thresholds.yaml")
        self._last_voice_alert_epoch = 0.0
        self._last_dtc_read_status = "not_yet_read"
        self._last_dtc_read_error = None
        self.latest_payload = {}
        self._session_generation += 1
        return sess

    def switch_replay_source(self, target_csv: Path) -> dict[str, Any]:
        """Switch replay CSV cleanly: end old session, reset state, block in-flight ticks from leaking."""
        with self._tick_lock:
            self._session_generation += 1
            old_adapter = self.adapter
            old_adapter.disconnect()

            new_adapter = ReplaySource(
                csv_path=target_csv,
                thresholds_path=ROOT_DIR / "config/pid_thresholds.yaml",
                seed=42,
                simulated_clock=True,
            )
            new_adapter.connect()
            self.adapter = new_adapter
            self.mode = "replay"
            self.data_source_label = "REPLAY"
            sess = self._start_new_session(source_kind="replay", adapter=new_adapter)
            return sess

    def cleanup_audio_files(self) -> int:
        """Remove expired or excess temporary audio files inside audio_dir."""
        removed = 0
        now = time.time()
        try:
            files = sorted(
                (p for p in self.audio_dir.iterdir() if p.is_file() and p.suffix.lower() == ".wav"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            return 0
        for idx, path in enumerate(files):
            try:
                age = now - path.stat().st_mtime
                if age > AUDIO_RETENTION_SECONDS or idx >= AUDIO_MAX_FILES:
                    path.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                pass
        return removed

    def shutdown_cleanup(self) -> None:
        self.db.end_session(self.session_id)
        if self._owns_audio_dir and self.audio_dir.exists():
            shutil.rmtree(self.audio_dir, ignore_errors=True)

    def _compute_connection_state(self, snap: Optional[dict[str, Any]] = None) -> str:
        if not self.adapter.connected:
            return "DISCONNECTED"
        if snap is not None and snap.get("data_stale"):
            return "CONNECTED_STALE"
        if self.adapter.is_stale():
            return "CONNECTED_STALE"
        return "CONNECTED_FRESH"

    def _build_disconnected_payload(self) -> dict[str, Any]:
        tri = self.triage.classify(
            snapshot={"connection_state": "DISCONNECTED", "data_stale": True},
            detection=self.detector.evaluate({"data_stale": True, "connection_state": "DISCONNECTED"}),
            active_dtcs=self.db.get_active_dtcs(session_id=self.session_id),
            data_stale=True,
            connection_state="DISCONNECTED",
        )
        return {
            "type": "telemetry",
            "session_id": self.session_id,
            "session": self.current_session,
            "snapshot": {
                "timestamp": None,
                "epoch": time.time(),
                "operating_state": "UNKNOWN",
                "engine_state": "UNKNOWN",
                "suppress_anomalies": False,
                "data_stale": True,
                "connection_state": "DISCONNECTED",
                "stale_pids": [],
            },
            "triage": {
                "severity": tri.severity,
                "pill_color": tri.pill_color,
                "summary": tri.summary,
                "display_status": tri.display_status,
                "sensors_present": tri.sensors_present,
                "sensors_expected": tri.sensors_expected,
                "missing_core_sensors": tri.missing_core_sensors or [],
                "voice_alert": False,
                "voice_alert_url": None,
                "reasons": tri.reasons,
            },
            "detection": {
                "is_anomaly": False,
                "suppressed": False,
                "detector": "none",
                "anomaly_score": 0.0,
                "top_pids": [],
            },
            "active_dtcs": self.db.get_active_dtcs(session_id=self.session_id),
            "recent_anomalies": self.db.get_recent_anomalies(limit=6, session_id=self.session_id),
            "system": {
                "mode": self.mode,
                "session_id": self.session_id,
                "read_only": bool(self.adapter.read_only),
                "connected": False,
                "connection_state": "DISCONNECTED",
                "data_stale": True,
                "stale_pids": [],
                "last_valid_age_s": self.adapter.last_valid_age_s(),
                "dtc_read_status": self._last_dtc_read_status,
                "dtc_read_error": self._last_dtc_read_error,
                **self.model_manager.status_dict(),
                "active_fault": None,
                "voice": self.voice.availability_dict(),
                "replay_source": None,
            },
        }

    def prime_replay_baseline(self) -> None:
        """
        In Replay Mode, advance past the initial warm-up rows so the live cluster
        is immediately active for the current session.
        """
        if not isinstance(self.adapter, ReplaySource):
            return
        with self._tick_lock:
            self.adapter.connect()
            if self.db.get_latest_telemetry(session_id=self.session_id) is None:
                for _ in range(55):
                    snap = self.adapter.read_snapshot()
                    if snap is not None:
                        self.db.insert_telemetry(snap, session_id=self.session_id, source_kind=self.mode)
                        self.detector.evaluate(snap)

    def _sync_dtcs(self, snap: dict[str, Any], session_id: str) -> None:
        if isinstance(self.adapter, ReplaySource):
            # Prefer tick-local synthetic_dtcs so even 1-tick faults record and then expire cleanly
            tick_dtcs = snap.get("synthetic_dtcs")
            if tick_dtcs is None:
                dtc_res = self.adapter.read_dtcs_result()
                tick_dtcs = dtc_res["dtcs"]
                self._last_dtc_read_status = dtc_res["status"]
                self._last_dtc_read_error = dtc_res.get("error")
            else:
                self._last_dtc_read_status = "ok"
                self._last_dtc_read_error = None

            active_sim_codes: set[str] = set()
            obs_ctx = {k: snap.get(k) for k in ("ECT", "RPM", "VPWR", "SPEED", "MAF", "SHRTFT1", "LONGFT1")}
            for dtc in tick_dtcs:
                code = str(dtc["code"]).upper().strip()
                active_sim_codes.add(code)
                entry = self.indexer.describe_dtc(code)
                self.db.record_dtc(
                    code=code,
                    status=dtc.get("status", "ACTIVE"),
                    meaning=entry.get("meaning", ""),
                    domain=entry.get("domain", "Unknown"),
                    severity=entry.get("severity", "MINOR"),
                    session_id=session_id,
                    source_kind="replay",
                    is_simulated=True,
                    dtc_source=entry.get("source"),
                    verification_status=entry.get("verification_status"),
                    observation_snapshot=obs_ctx,
                    snapshot_origin="AUTOSAGE_OBSERVATION",
                    detected_epoch=snap.get("epoch"),
                    event_note="Simulated replay fault DTC",
                )
            # Transition expired simulated DTCs out of ACTIVE while preserving history
            self.db.expire_simulated_dtcs(
                session_id=session_id,
                active_codes=active_sim_codes,
                new_status="EXPIRED",
                cleared_epoch=snap.get("epoch"),
                event_note="Simulated replay fault expired",
            )
            return

        # Live read-only OBD or receive-only CAN
        dtc_res = self.adapter.read_dtcs_result()
        self._last_dtc_read_status = str(dtc_res.get("status", "unavailable"))
        self._last_dtc_read_error = dtc_res.get("error")
        if self._last_dtc_read_status != "ok":
            # NEVER clear or fabricate DTC absence on failed/unavailable read!
            return

        present_codes: set[str] = set()
        obs_ctx = {k: snap.get(k) for k in ("ECT", "RPM", "VPWR", "SPEED", "MAF", "SHRTFT1", "LONGFT1")}
        for dtc in dtc_res.get("dtcs") or []:
            code = str(dtc["code"]).upper().strip()
            present_codes.add(code)
            entry = self.indexer.describe_dtc(code)
            self.db.record_dtc(
                code=code,
                status=dtc.get("status", "ACTIVE"),
                meaning=entry.get("meaning", ""),
                domain=entry.get("domain", "Unknown"),
                severity=entry.get("severity", "MINOR"),
                session_id=session_id,
                source_kind=self.mode,
                is_simulated=False,
                dtc_source=entry.get("source"),
                verification_status=entry.get("verification_status"),
                observation_snapshot=obs_ctx,
                snapshot_origin="AUTOSAGE_OBSERVATION",
                detected_epoch=snap.get("epoch"),
            )
        self.db.resolve_absent_live_dtcs(
            session_id=session_id,
            present_codes=present_codes,
            cleared_epoch=snap.get("epoch"),
        )

    def process_one_tick(self) -> Optional[dict[str, Any]]:
        with self._tick_lock:
            gen = self._session_generation
            sid = self.session_id
            snap = self.adapter.read_snapshot()
            if snap is None:
                payload = self._build_disconnected_payload()
                self.latest_payload = payload
                return payload

            # Guard against any source switch happening mid-read
            if gen != self._session_generation:
                return None

            conn_state = self._compute_connection_state(snap)
            snap["connection_state"] = conn_state
            snap["data_stale"] = bool(snap.get("data_stale") or conn_state == "CONNECTED_STALE")
            self.db.insert_telemetry(snap, session_id=sid, source_kind=self.mode)

            self._sync_dtcs(snap, session_id=sid)
            active_dtcs = self.db.get_active_dtcs(session_id=sid)

            # Only feed fresh readings into the anomaly detector
            if snap["data_stale"]:
                det = self.detector.evaluate(
                    {
                        "RPM": None,
                        "SPEED": None,
                        "ECT": None,
                        "MAF": None,
                        "MAP": None,
                        "IAT": None,
                        "SHRTFT1": None,
                        "LONGFT1": None,
                        "VPWR": None,
                        "LOAD_PCT": None,
                        "FUEL_RATE": None,
                        "suppress_anomalies": False,
                        "engine_state": "UNKNOWN",
                        "operating_state": "UNKNOWN",
                    }
                )
                top_pids: list[dict[str, Any]] = []
            else:
                det = self.detector.evaluate(snap)
                top_pids = list(det.top_pids)

            tri: TriageResult = self.triage.classify(
                snapshot=snap,
                detection=det,
                active_dtcs=active_dtcs,
                top_pids=top_pids,
                data_stale=snap["data_stale"],
                connection_state=conn_state,
            )

            if det.is_anomaly and not snap["data_stale"]:
                # Avoid storing internal synthetic_dtcs list inside anomaly snapshot_json
                clean_snap = {k: v for k, v in snap.items() if k != "synthetic_dtcs"}
                self.db.insert_anomaly(
                    engine_state=det.engine_state,
                    detector=det.detector,
                    anomaly_score=det.anomaly_score,
                    severity=tri.severity,
                    top_pids=top_pids,
                    snapshot=clean_snap,
                    summary=tri.summary,
                    session_id=sid,
                    source_kind=self.mode,
                    is_simulated=bool(clean_snap.get("is_injected")),
                )

            voice_alert_url: Optional[str] = None
            if tri.voice_alert and (snap["epoch"] - self._last_voice_alert_epoch) >= 15.0:
                self._last_voice_alert_epoch = snap["epoch"]
                self.cleanup_audio_files()
                alert_name = f"alert_{uuid.uuid4().hex[:8]}.wav"
                alert_path = self.audio_dir / alert_name
                self.voice.synthesize_wav(f"Alert: {tri.summary}", output_wav=alert_path)
                voice_alert_url = f"/api/audio/{alert_name}"

            clean_out_snap = {k: v for k, v in snap.items() if k != "synthetic_dtcs"}
            payload = {
                "type": "telemetry",
                "session_id": sid,
                "session": self.current_session,
                "snapshot": clean_out_snap,
                "triage": {
                    "severity": tri.severity,
                    "pill_color": tri.pill_color,
                    "summary": tri.summary,
                    "display_status": tri.display_status,
                    "sensors_present": tri.sensors_present,
                    "sensors_expected": tri.sensors_expected,
                    "missing_core_sensors": tri.missing_core_sensors or [],
                    "voice_alert": tri.voice_alert,
                    "voice_alert_url": voice_alert_url,
                    "reasons": tri.reasons,
                },
                "detection": {
                    "is_anomaly": det.is_anomaly,
                    "suppressed": det.suppressed,
                    "detector": det.detector,
                    "anomaly_score": det.anomaly_score,
                    "top_pids": top_pids,
                },
                "active_dtcs": active_dtcs,
                "recent_anomalies": self.db.get_recent_anomalies(limit=6, session_id=sid),
                "system": {
                    "mode": self.mode,
                    "session_id": sid,
                    "read_only": bool(self.adapter.read_only),
                    "connected": bool(self.adapter.connected),
                    "connection_state": conn_state,
                    "data_stale": bool(snap["data_stale"]),
                    "stale_pids": list(snap.get("stale_pids") or []),
                    "last_valid_age_s": self.adapter.last_valid_age_s(),
                    "dtc_read_status": self._last_dtc_read_status,
                    "dtc_read_error": self._last_dtc_read_error,
                    **self.model_manager.status_dict(),
                    "active_fault": self.adapter.get_active_fault() if isinstance(self.adapter, ReplaySource) else None,
                    "voice": self.voice.availability_dict(),
                    "replay_source": (
                        Path(self.adapter.csv_path).name
                        if isinstance(self.adapter, ReplaySource)
                        else self.mode
                    ),
                },
            }
            self.latest_payload = payload
            return payload

    async def broadcast(self, payload: dict[str, Any]) -> None:
        if not self.clients:
            return
        msg = json.dumps(payload)
        dead: list[WebSocket] = []
        for ws in list(self.clients):
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def ingestion_loop(self) -> None:
        self._running = True
        while self._running:
            try:
                if not self.paused:
                    payload = await asyncio.to_thread(self.process_one_tick)
                    if payload is not None:
                        await self.broadcast(payload)
            except Exception as exc:
                logger.exception("Ingestion loop error: %s", exc)
            await asyncio.sleep(1.0)


def create_app(
    mode: str = "replay",
    profile_override: Optional[str] = None,
    db_path: str | Path = "vehicle_gpt.db",
    csv_path: str | Path | None = None,
    enable_background_loop: bool = True,
) -> FastAPI:
    state = VehicleGPTAppState(
        mode=mode,
        profile_override=profile_override,
        db_path=db_path,
        csv_path=csv_path,
    )

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        if state.mode == "replay":
            state.prime_replay_baseline()
        else:
            state.adapter.connect()
        state.process_one_tick()
        if enable_background_loop:
            state._task = asyncio.create_task(state.ingestion_loop())
        try:
            yield
        finally:
            state._running = False
            if state._task is not None:
                state._task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await state._task
            state.adapter.disconnect()
            state.shutdown_cleanup()
            state.db.close()

    app = FastAPI(title="AutoSage", version=APP_VERSION, lifespan=lifespan)
    app.state.vgpt = state
    app.mount("/static", StaticFiles(directory=str(UI_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        return HTMLResponse((UI_DIR / "index.html").read_text(encoding="utf-8"))

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        if not state.latest_payload:
            state.process_one_tick()
        return state.latest_payload

    @app.get("/api/system/metrics")
    async def system_metrics() -> dict[str, Any]:
        catalog = _safe_replay_catalog_paths()
        replay_options = list(catalog.keys())
        current_csv_name = (
            Path(state.adapter.csv_path).name
            if isinstance(state.adapter, ReplaySource)
            else None
        )
        conn_state = state._compute_connection_state(state.latest_payload.get("snapshot"))
        return {
            "version": APP_VERSION,
            "mode": state.mode,
            "session_id": state.session_id,
            "session": state.current_session,
            "paused": state.paused,
            "read_only": bool(state.adapter.read_only),
            "connected": bool(state.adapter.connected),
            "connection_state": conn_state,
            "data_stale": bool(state.adapter.is_stale()),
            "last_valid_age_s": state.adapter.last_valid_age_s(),
            "dtc_read_status": state._last_dtc_read_status,
            "replay_options": replay_options,
            "current_replay_source": current_csv_name,
            "kb_documents": state.db.count_kb_documents(),
            "telemetry_rows": state.db.get_sensor_trend("RPM", days=3650, session_id=state.session_id)["count"],
            "voice": state.voice.availability_dict(),
            **state.model_manager.status_dict(),
        }

    @app.post("/api/settings")
    async def update_settings(req: SettingsUpdateRequest) -> dict[str, Any]:
        if req.profile is not None:
            try:
                state.model_manager.switch_profile(req.profile)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        if req.paused is not None:
            state.paused = bool(req.paused)
        if req.replay_source is not None:
            if not isinstance(state.adapter, ReplaySource):
                raise HTTPException(status_code=400, detail="Replay source can only be changed in Replay Mode.")
            normalized_key = req.replay_source.strip().replace("\\", "/")
            catalog = _safe_replay_catalog_paths()
            target = catalog.get(normalized_key)
            if target is None:
                raise HTTPException(
                    status_code=400,
                    detail="Invalid or unavailable replay source. Select an entry from replay_options.",
                )
            state.switch_replay_source(target)
            await asyncio.to_thread(state.prime_replay_baseline)
            tick = await asyncio.to_thread(state.process_one_tick)
            if tick is not None:
                await state.broadcast(tick)
        return await system_metrics()

    # ------------------------------------------------------------------
    # Diagnostic Sessions & Timeline API
    # ------------------------------------------------------------------
    @app.get("/api/sessions")
    async def list_sessions(
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        sessions = state.db.list_sessions(limit=limit, offset=offset)
        return {
            "active_session_id": state.session_id,
            "sessions": sessions,
            "count": len(sessions),
        }

    @app.get("/api/sessions/{session_id}")
    async def get_session(session_id: str) -> dict[str, Any]:
        summary = state.db.get_session_summary(session_id)
        if summary is None:
            raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")
        return summary

    @app.get("/api/sessions/{session_id}/timeline")
    async def get_session_timeline(
        session_id: str,
        start_epoch: Optional[float] = Query(default=None),
        end_epoch: Optional[float] = Query(default=None),
        event_types: Optional[str] = Query(default=None, description="Comma-separated: DTC,ANOMALY,STALE,SIMULATED"),
        limit: int = Query(default=100, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        if state.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")
        types_set: Optional[set[str]] = None
        if event_types:
            types_set = {t.strip().upper() for t in event_types.split(",") if t.strip()}
        return state.db.get_session_timeline(
            session_id=session_id,
            start_epoch=start_epoch,
            end_epoch=end_epoch,
            event_types=types_set,
            limit=limit,
            offset=offset,
        )

    @app.get("/api/sessions/{session_id}/telemetry")
    async def get_session_telemetry(
        session_id: str,
        start_epoch: Optional[float] = Query(default=None),
        end_epoch: Optional[float] = Query(default=None),
        max_points: int = Query(default=240, ge=10, le=1000),
    ) -> dict[str, Any]:
        if state.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")
        return state.db.get_session_telemetry(
            session_id=session_id,
            start_epoch=start_epoch,
            end_epoch=end_epoch,
            max_points=max_points,
        )

    @app.get("/api/sessions/{session_id}/report")
    async def export_session_report(
        session_id: str,
        format: str = Query(default="json", pattern="^(json|md)$"),
    ):
        try:
            report = generate_session_markdown_report(state.db, session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if format == "md":
            return PlainTextResponse(
                content=report["markdown"],
                media_type="text/markdown; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{report["filename"]}"'},
            )
        return report

    @app.get("/api/trends")
    async def trends(
        pid: str = "ECT",
        days: int = Query(default=14, ge=1, le=3650),
        session_id: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        target_sid = session_id or state.session_id
        try:
            return state.db.get_sensor_trend(pid=pid, days=days, session_id=target_sid)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/history")
    async def history(
        session_id: Optional[str] = Query(default=None),
        limit: int = Query(default=30, ge=1, le=200),
    ) -> dict[str, Any]:
        target_sid = session_id or state.session_id
        return {
            "session_id": target_sid,
            "active_dtcs": state.db.get_active_dtcs(session_id=target_sid),
            "dtc_history": state.db.get_dtc_history(limit=limit, session_id=target_sid),
            "anomalies": state.db.get_recent_anomalies(limit=min(limit, 50), session_id=target_sid),
        }

    @app.post("/api/chat")
    async def chat(req: ChatRequest) -> dict[str, Any]:
        target_sid = req.session_id or state.session_id
        res = await asyncio.to_thread(
            state.agent.diagnose,
            req.query,
            req.conversation_context,
            req.skip_clarification,
            None,
            target_sid,
        )
        return res

    @app.post("/api/voice")
    async def voice_turn(audio: UploadFile = File(...)) -> dict[str, Any]:
        state.cleanup_audio_files()
        in_path = state.audio_dir / f"in_{uuid.uuid4().hex[:8]}.wav"
        out_path = state.audio_dir / f"out_{uuid.uuid4().hex[:8]}.wav"
        total_bytes = 0
        try:
            with in_path.open("wb") as fh:
                while True:
                    chunk = await audio.read(AUDIO_UPLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > MAX_VOICE_UPLOAD_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail=f"Audio upload exceeds maximum size of {MAX_VOICE_UPLOAD_BYTES // (1024 * 1024)} MB.",
                        )
                    fh.write(chunk)
            if total_bytes == 0:
                raise HTTPException(status_code=400, detail="Audio upload is empty.")

            result = await asyncio.to_thread(
                state.voice.run_voice_turn,
                in_path,
                state.agent,
                out_path,
            )
            wav_bytes = Path(result["tts"]["wav_path"]).read_bytes()
            result["tts"]["audio_b64"] = base64.b64encode(wav_bytes).decode("ascii")
            result["tts"]["audio_url"] = f"/api/audio/{out_path.name}"
            return result
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Voice processing error: {exc}") from exc
        finally:
            # Uploaded input audio is never retained after transcription
            in_path.unlink(missing_ok=True)
            state.cleanup_audio_files()

    @app.get("/api/audio/{filename}")
    async def get_audio(filename: str) -> FileResponse:
        safe_name = Path(filename).name
        if safe_name != filename or not safe_name.lower().endswith(".wav"):
            raise HTTPException(status_code=400, detail="Invalid audio filename.")
        root = state.audio_dir.resolve()
        target = (root / safe_name).resolve()
        try:
            contained = target.is_relative_to(root)
        except AttributeError:
            contained = root in target.parents
        if not contained or not target.is_file():
            raise HTTPException(status_code=404, detail="Audio file not found")
        return FileResponse(target, media_type="audio/wav")

    @app.post("/api/fault/inject")
    async def inject_fault(req: FaultInjectRequest) -> dict[str, Any]:
        if not isinstance(state.adapter, ReplaySource):
            raise HTTPException(status_code=400, detail="Fault injector is only available in Replay Mode.")
        ft = req.fault_type.lower().strip()
        if ft not in ALLOWED_FAULT_TYPES:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unsupported fault_type '{req.fault_type}'. "
                    f"Allowed: {', '.join(sorted(ALLOWED_FAULT_TYPES))}."
                ),
            )
        if not math.isfinite(req.intensity) or not (0.1 <= req.intensity <= 5.0):
            raise HTTPException(status_code=400, detail="intensity must be a finite number between 0.1 and 5.0.")
        if not (1 <= req.duration_ticks <= 600):
            raise HTTPException(status_code=400, detail="duration_ticks must be an integer between 1 and 600.")

        try:
            with state._tick_lock:
                info = state.adapter.inject_fault(
                    fault_type=ft,
                    intensity=req.intensity,
                    duration_ticks=req.duration_ticks,
                )
                if ft in {"clear", "none", "reset"}:
                    # Strictly clear only simulated DTCs in the active replay session
                    state.db.clear_active_dtcs(
                        session_id=state.session_id,
                        simulated_only=True,
                        new_status="CLEARED_SIM",
                        event_note="Manual replay simulation reset",
                    )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        tick_payload = await asyncio.to_thread(state.process_one_tick)
        if tick_payload is not None:
            await state.broadcast(tick_payload)
        return {"injection": info, "latest": tick_payload}

    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        state.clients.add(websocket)
        try:
            if state.latest_payload:
                await websocket.send_text(json.dumps(state.latest_payload))
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            state.clients.discard(websocket)
        except Exception:
            state.clients.discard(websocket)

    return app


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AutoSage On-Device Automotive Diagnostic Assistant")
    parser.add_argument("--mode", choices=["replay", "obd", "can"], default="replay")
    parser.add_argument(
        "--profile",
        choices=["auto", "minimal", "eco", "balanced", "performance", "headless"],
        default=None,
    )
    parser.add_argument("--db", default="vehicle_gpt.db")
    parser.add_argument("--csv", default=None)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Explicitly allow binding beyond loopback (not recommended without auth/TLS).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if not _is_loopback(args.host) and not args.allow_remote:
        raise SystemExit(
            f"Refusing to bind non-loopback host '{args.host}' without --allow-remote. "
            "AutoSage supports loopback (127.0.0.1) by default."
        )
    app = create_app(
        mode=args.mode,
        profile_override=args.profile,
        db_path=args.db,
        csv_path=args.csv,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
