"""Final release regression tests covering triage coverage honesty, CPU-only SLM flags,
voice readiness & fallback, CLI profile choices, and zero-CDN offline UI."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

from src.ai.model_manager import ModelManager, detect_effective_resources
from src.ai.voice import VoicePipeline
from src.diagnostics.triage import SeverityTriage
from src.main import parse_args

ROOT = Path(__file__).resolve().parents[1]


def _fake_det(is_anomaly: bool = False, score: float = 0.0) -> SimpleNamespace:
    return SimpleNamespace(is_anomaly=is_anomaly, detector="rolling_ewma", anomaly_score=score)


def test_triage_never_shows_green_normal_with_missing_core_sensors() -> None:
    tri = SeverityTriage(ROOT / "config/pid_thresholds.yaml")
    # VED-like snapshot missing ECT, VPWR, IAT, MAP, LOAD_PCT
    ved_snap = {"RPM": 1400.0, "SPEED": 50.0, "MAF": 8.2}
    res_lim = tri.classify(ved_snap, _fake_det())
    assert res_lim.severity == "LIMITED"
    assert res_lim.pill_color == "slate"
    assert "No anomaly detected in available readings" in res_lim.summary
    assert res_lim.sensors_present == 3
    assert "ECT" in (res_lim.missing_core_sensors or [])

    # Nearly empty snapshot -> INSUFFICIENT
    res_ins = tri.classify({"RPM": 800.0}, _fake_det())
    assert res_ins.severity == "INSUFFICIENT"
    assert res_ins.pill_color == "slate"
    assert "Insufficient data" in res_ins.display_status

    # Full 10/10 core sensor coverage -> NORMAL green allowed
    full_snap = {
        "RPM": 900.0, "SPEED": 0.0, "ECT": 88.0, "IAT": 28.0, "MAP": 35.0,
        "MAF": 3.5, "LOAD_PCT": 22.0, "VPWR": 13.9, "SHRTFT1": 1.0, "LONGFT1": 0.5,
    }
    res_ok = tri.classify(full_snap, _fake_det())
    assert res_ok.severity == "NORMAL"
    assert res_ok.pill_color == "green"
    assert res_ok.sensors_present == 10


def test_model_manager_marks_env_override_and_enforces_cpu_only(monkeypatch) -> None:
    monkeypatch.setenv("AUTOSAGE_MEM_LIMIT_GB", "2.0")
    res = detect_effective_resources()
    assert res.is_env_override is True
    assert "env_override" in res.limit_source
    assert res.effective_ram_limit_gb <= 2.0

    mm = ModelManager(profiles_path=ROOT / "config/profiles.yaml", profile_override="eco")
    st = mm.status_dict()
    assert st["cpu_only_enforced"] is True
    assert st["is_env_override"] is True


def test_voice_availability_and_missing_model_fallback(tmp_path: Path) -> None:
    mm = ModelManager(profiles_path=ROOT / "config/profiles.yaml", profile_override="minimal")
    vp = VoicePipeline(mm, models_dir=ROOT / "models")
    avail = vp.availability_dict()
    assert "whisper_ready" in avail and "piper_ready" in avail
    if (ROOT / "tools/whisper/Release/whisper-cli.exe").exists() and (ROOT / "models/whisper/ggml-tiny.en.bin").exists():
        assert avail["whisper_ready"] is True
    if (ROOT / "tools/piper/venv/Scripts/piper.exe").exists() and (ROOT / "models/piper/en_US-lessac-low.onnx").exists():
        assert avail["piper_ready"] is True

    # Missing models must gracefully degrade without crashing
    dummy_wav = tmp_path / "dummy.wav"
    import wave
    with wave.open(str(dummy_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 1600)
    vp_miss = VoicePipeline(mm, models_dir=tmp_path / "empty_models")
    out = vp_miss.synthesize_wav("offline check", output_wav=tmp_path / "out.wav")
    assert Path(out["wav_path"]).exists()
    assert out["backend"] in {"pcm_tone_fallback", "piper"}


def test_ui_assets_contain_zero_external_cdn_links() -> None:
    for fname in ("index.html", "styles.css", "app.js"):
        txt = (ROOT / "src" / "ui" / fname).read_text(encoding="utf-8")
        urls = re.findall(r"https?://[^\s\"')>]+", txt)
        assert urls == [], f"External URL found in {fname}: {urls}"


def test_cli_parse_args_accepts_all_profiles(monkeypatch) -> None:
    for prof in ("auto", "minimal", "eco", "balanced", "performance", "headless"):
        monkeypatch.setattr(sys, "argv", ["autosage", "--profile", prof])
        assert parse_args().profile == prof
