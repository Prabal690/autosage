"""Phase 4 tests: Offline voice pipeline under Eco sequential RAM limits."""

from __future__ import annotations

import wave
from pathlib import Path

from src.ai.agent import VehicleGPTAgent
from src.ai.model_manager import ModelManager
from src.ai.voice import VoicePipeline, write_silence_or_tone_wav
from src.storage.db import Database
from src.storage.rag_indexer import RAGIndexer


def test_eco_end_to_end_wav_to_diagnosis_to_wav(tmp_path: Path) -> None:
    db = Database(tmp_path / "voice.db")
    indexer = RAGIndexer(db)
    indexer.build_index()

    db.insert_telemetry({"RPM": 1800.0, "SPEED": 50.0, "ECT": 115.8, "VPWR": 14.0, "SHRTFT1": 1.2})
    db.record_dtc("P0217", status="ACTIVE", meaning="Engine Coolant Overtemperature Condition", domain="Engine", severity="MAJOR")

    max_concurrent = 0
    original_acquire = ModelManager.acquire_stage

    def tracked_acquire(self_mm: ModelManager, stage: str) -> None:
        nonlocal max_concurrent
        original_acquire(self_mm, stage)
        max_concurrent = max(max_concurrent, len(self_mm.active_residents))

    mm = ModelManager(ram_gb_override=2.0)
    assert mm.profile.name == "eco"
    assert mm.profile.wake_word_enabled is False
    mm.acquire_stage = tracked_acquire.__get__(mm, ModelManager)  # type: ignore

    agent = VehicleGPTAgent(db=db, indexer=indexer, model_manager=mm)
    input_wav = write_silence_or_tone_wav(tmp_path / "user_question.wav", duration_s=0.3)
    output_wav = tmp_path / "reply.wav"

    def mock_stt(_wav: Path, model: str) -> str:
        assert model == "tiny.en"
        return "My coolant temperature is high, should I keep driving?"

    def mock_tts(text: str, out: Path, voice: str) -> Path:
        assert voice == "en_US-lessac-low"
        assert len(text) > 10
        return write_silence_or_tone_wav(out, duration_s=0.4)

    voice = VoicePipeline(mm, stt_fn=mock_stt, tts_fn=mock_tts)
    assert voice.start_wake_word_if_enabled() is False

    res = voice.run_voice_turn(input_wav=input_wav, agent=agent, output_wav=output_wav)
    assert res["diagnosis"]["mode"] == "FIXED_SAFETY_WARNING"
    assert res["diagnosis"]["severity"] == "MAJOR"
    assert Path(res["tts"]["wav_path"]).exists()
    assert max_concurrent == 1
    assert res["active_residents_after"] == []
    db.close()


def test_voice_pipeline_pcm_fallback_without_external_binaries(tmp_path: Path) -> None:
    mm = ModelManager(profile_override="balanced")
    voice = VoicePipeline(mm, models_dir=tmp_path / "empty_models")
    out = voice.synthesize_wav("Warning: Engine coolant overtemperature.", output_wav=tmp_path / "alert.wav")
    assert Path(out["wav_path"]).exists()
    with wave.open(out["wav_path"], "rb") as wf:
        assert wf.getframerate() == 16000
        assert wf.getnframes() > 1000
