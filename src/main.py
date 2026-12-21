"""VehicleGPT FastAPI + WebSocket entrypoint."""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import logging
import tempfile
import uuid
from pathlib import Path
from typing import Any, Optional

import uvicorn
from fastapi import FastAPI, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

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

logger = logging.getLogger("vehiclegpt")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

ROOT_DIR = Path(__file__).resolve().parent.parent
UI_DIR = Path(__file__).resolve().parent / "ui"


class ChatRequest(BaseModel):
    query: str
    conversation_context: str = ""
    skip_clarification: bool = False


class FaultInjectRequest(BaseModel):
    fault_type: str
    intensity: float = 1.5
    duration_ticks: int = 30


class SettingsUpdateRequest(BaseModel):
    profile: Optional[str] = None
    paused: Optional[bool] = None
    replay_source: Optional[str] = None


class VehicleGPTAppState:
    """Holds shared singletons for telemetry, diagnostics, AI agent, and WebSocket broadcast."""

    def __init__(
        self,
        mode: str = "replay",
        profile_override: Optional[str] = None,
        db_path: str | Path = "vehicle_gpt.db",
        csv_path: str | Path | None = None,
        audio_dir: Optional[Path] = None,
    ) -> None:
        self.mode = mode.lower().strip()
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

        self.adapter: IngestionAdapter
        if self.mode == "obd":
            self.adapter = OBDSource(thresholds_path=ROOT_DIR / "config/pid_thresholds.yaml")
        elif self.mode == "can":
            self.adapter = SocketCANSource(thresholds_path=ROOT_DIR / "config/pid_thresholds.yaml")
        else:
            self.mode = "replay"
            self.adapter = ReplaySource(
                csv_path=csv_path,
                thresholds_path=ROOT_DIR / "config/pid_thresholds.yaml",
                seed=42,
                simulated_clock=True,
            )

        self.audio_dir = audio_dir or Path(tempfile.mkdtemp(prefix="vgpt_audio_"))
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self.clients: set[WebSocket] = set()
        self.latest_payload: dict[str, Any] = {}
        self._last_voice_alert_epoch: float = 0.0
        self._task: Optional[asyncio.Task[Any]] = None
        self._running = False
        self.paused = False
        self.data_source_label = "REPLAY" if self.mode == "replay" else self.mode.upper()

    def prime_replay_baseline(self) -> None:
        """
        In Replay Mode, advance past the initial warm-up rows so the live cluster
        is immediately active and 14-day sparklines have initial history.
        """
        if not isinstance(self.adapter, ReplaySource):
            return
        self.adapter.connect()
        if self.db.get_latest_telemetry() is None:
            for _ in range(55):
                snap = self.adapter.read_snapshot()
                if snap is not None:
                    self.db.insert_telemetry(snap)
                    self.detector.evaluate(snap)

    def process_one_tick(self) -> Optional[dict[str, Any]]:
        snap = self.adapter.read_snapshot()
        if snap is None:
            return None

        self.db.insert_telemetry(snap)

        # Sync adapter DTCs (if any)
        adapter_dtcs = self.adapter.read_dtcs()
        if isinstance(self.adapter, ReplaySource):
            active_fault = self.adapter.get_active_fault()
            if active_fault is None and not adapter_dtcs:
                # Clear synthetic fault DTCs when replay fault ends
                pass
        for dtc in adapter_dtcs:
            code = dtc["code"]
            entry = self.indexer.lookup_dtc(code) or {}
            self.db.record_dtc(
                code=code,
                status=dtc.get("status", "ACTIVE"),
                meaning=entry.get("meaning", ""),
                domain=entry.get("domain", "Powertrain"),
                severity=entry.get("severity", "MINOR"),
                freeze_frame={"ECT": snap.get("ECT"), "RPM": snap.get("RPM"), "VPWR": snap.get("VPWR")},
            )

        active_dtcs = self.db.get_active_dtcs()
        det = self.detector.evaluate(snap)
        top_pids: list[dict[str, Any]] = list(det.top_pids)

        tri: TriageResult = self.triage.classify(
            snapshot=snap,
            detection=det,
            active_dtcs=active_dtcs,
            top_pids=top_pids,
        )

        if det.is_anomaly:
            self.db.insert_anomaly(
                engine_state=det.engine_state,
                detector=det.detector,
                anomaly_score=det.anomaly_score,
                severity=tri.severity,
                top_pids=top_pids,
                snapshot=snap,
                summary=tri.summary,
            )

        voice_alert_url: Optional[str] = None
        if tri.voice_alert and (snap["epoch"] - self._last_voice_alert_epoch) >= 15.0:
            self._last_voice_alert_epoch = snap["epoch"]
            alert_name = f"alert_{uuid.uuid4().hex[:8]}.wav"
            alert_path = self.audio_dir / alert_name
            self.voice.synthesize_wav(f"Alert: {tri.summary}", output_wav=alert_path)
            voice_alert_url = f"/api/audio/{alert_name}"

        payload = {
            "type": "telemetry",
            "snapshot": snap,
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
            "recent_anomalies": self.db.get_recent_anomalies(limit=6),
            "system": {
                "mode": self.mode,
                "read_only": bool(self.adapter.read_only),
                "data_stale": self.adapter.is_stale(),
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
            state.db.close()

    app = FastAPI(title="VehicleGPT", version="1.0.0", lifespan=lifespan)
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
        replay_options = []
        for p in (
            ROOT_DIR / "data/runtime/replay_ved_apache2.csv",
            ROOT_DIR / "data/real_replay_sample.csv",
            ROOT_DIR / "data/sample_replay.csv",
        ):
            if p.exists():
                replay_options.append(str(p.relative_to(ROOT_DIR)).replace("\\", "/"))
        current_csv = (
            str(state.adapter.csv_path).replace("\\", "/")
            if isinstance(state.adapter, ReplaySource)
            else None
        )
        return {
            "mode": state.mode,
            "paused": state.paused,
            "read_only": bool(state.adapter.read_only),
            "replay_options": replay_options,
            "current_replay_source": current_csv,
            "kb_documents": state.db.count_kb_documents(),
            "telemetry_rows": state.db.get_sensor_trend("RPM", days=3650)["count"],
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
        if req.replay_source is not None and isinstance(state.adapter, ReplaySource):
            target = (ROOT_DIR / req.replay_source).resolve()
            allowed_roots = [(ROOT_DIR / "data").resolve()]
            if not any(str(target).startswith(str(ar)) for ar in allowed_roots) or not target.exists():
                raise HTTPException(status_code=400, detail="Invalid or unavailable replay source path.")
            state.adapter = ReplaySource(
                csv_path=target,
                thresholds_path=ROOT_DIR / "config/pid_thresholds.yaml",
                seed=42,
                simulated_clock=True,
            )
            state.adapter.connect()
            state.detector.reset_session_state()
        return await system_metrics()

    @app.get("/api/trends")
    async def trends(pid: str = "ECT", days: int = 14) -> dict[str, Any]:
        try:
            return state.db.get_sensor_trend(pid=pid, days=days)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/history")
    async def history() -> dict[str, Any]:
        return {
            "active_dtcs": state.db.get_active_dtcs(),
            "dtc_history": state.db.get_dtc_history(limit=30),
            "anomalies": state.db.get_recent_anomalies(limit=20),
        }

    @app.post("/api/chat")
    async def chat(req: ChatRequest) -> dict[str, Any]:
        res = await asyncio.to_thread(
            state.agent.diagnose,
            req.query,
            req.conversation_context,
            req.skip_clarification,
        )
        return res

    @app.post("/api/voice")
    async def voice_turn(audio: UploadFile = File(...)) -> dict[str, Any]:
        raw = await audio.read()
        in_path = state.audio_dir / f"in_{uuid.uuid4().hex[:8]}.wav"
        out_path = state.audio_dir / f"out_{uuid.uuid4().hex[:8]}.wav"
        in_path.write_bytes(raw)
        try:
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
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Voice processing error: {exc}") from exc

    @app.get("/api/audio/{filename}")
    async def get_audio(filename: str) -> FileResponse:
        safe_name = Path(filename).name
        target = state.audio_dir / safe_name
        if not target.exists():
            raise HTTPException(status_code=404, detail="Audio file not found")
        return FileResponse(target, media_type="audio/wav")

    @app.post("/api/fault/inject")
    async def inject_fault(req: FaultInjectRequest) -> dict[str, Any]:
        if not isinstance(state.adapter, ReplaySource):
            raise HTTPException(status_code=400, detail="Fault injector is only available in Replay Mode.")
        info = state.adapter.inject_fault(
            fault_type=req.fault_type,
            intensity=req.intensity,
            duration_ticks=req.duration_ticks,
        )
        if req.fault_type.lower().strip() in {"clear", "none", "reset"}:
            state.db.clear_active_dtcs()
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
    parser = argparse.ArgumentParser(description="VehicleGPT On-Device Automotive Diagnostic Assistant")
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
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    app = create_app(
        mode=args.mode,
        profile_override=args.profile,
        db_path=args.db,
        csv_path=args.csv,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
