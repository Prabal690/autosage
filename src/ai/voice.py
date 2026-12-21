"""Offline voice pipeline wrapping whisper.cpp (STT), Piper TTS, and optional openWakeWord."""

from __future__ import annotations

import logging
import math
import shutil
import struct
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any, Callable, Optional

from src.ai.agent import VehicleGPTAgent
from src.ai.model_manager import ModelManager

logger = logging.getLogger(__name__)


def write_silence_or_tone_wav(out_path: Path, duration_s: float = 0.6, freq_hz: float = 440.0, sample_rate: int = 16000) -> Path:
    """Write a valid 16-bit mono PCM WAV file (used for alert chimes or offline TTS fallback)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = int(duration_s * sample_rate)
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_frames):
            val = int(8000 * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return out_path


class VoicePipeline:
    """
    Coordinates 100% offline speech-to-text (whisper.cpp), wake-word detection
    (openWakeWord when enabled), and text-to-speech (Piper TTS) while strictly
    obeying ModelManager's sequential/warm_slm/concurrent RAM discipline.
    """

    def __init__(
        self,
        model_manager: ModelManager,
        models_dir: str | Path = "models",
        stt_fn: Optional[Callable[[Path, str], str]] = None,
        tts_fn: Optional[Callable[[str, Path, str], Path]] = None,
    ) -> None:
        self.mm = model_manager
        self.models_dir = Path(models_dir)
        self._stt_fn = stt_fn
        self._tts_fn = tts_fn
        runtime = self.mm.raw_cfg.get("runtime", {})
        self.whisper_bin = str(runtime.get("whisper_cli_bin", "whisper-cli"))
        self.piper_bin = str(runtime.get("piper_bin", "piper"))
        self.wake_word_active = False

    def _resolve_whisper_bin(self) -> Optional[str]:
        root = Path(__file__).resolve().parents[2]
        for candidate in (
            root / "tools" / "whisper" / "Release" / "whisper-cli.exe",
            root / "tools" / "whisper" / "whisper-cli.exe",
            root / "tools" / "whisper" / "whisper-cli",
        ):
            if candidate.exists():
                return str(candidate)
        return shutil.which(self.whisper_bin)

    def _resolve_piper_bin(self) -> Optional[str]:
        root = Path(__file__).resolve().parents[2]
        for candidate in (
            root / "tools" / "piper" / "venv" / "Scripts" / "piper.exe",
            root / "tools" / "piper" / "venv" / "bin" / "piper",
            root / "tools" / "piper" / "piper.exe",
            root / "tools" / "piper" / "piper",
        ):
            if candidate.exists():
                return str(candidate)
        return shutil.which(self.piper_bin)

    def availability_dict(self) -> dict[str, Any]:
        wb = self._resolve_whisper_bin()
        wm = self._resolve_whisper_model()
        pb = self._resolve_piper_bin()
        pm = self._resolve_piper_model()
        return {
            "whisper_bin_found": wb is not None,
            "whisper_model_found": wm is not None,
            "whisper_ready": wb is not None and wm is not None,
            "whisper_bin": wb,
            "whisper_model_path": str(wm) if wm else None,
            "piper_bin_found": pb is not None,
            "piper_model_found": pm is not None,
            "piper_ready": pb is not None and pm is not None,
            "piper_bin": pb,
            "piper_model_path": str(pm) if pm else None,
            "voice_ready": (wb is not None and wm is not None) or (pb is not None and pm is not None),
            "wake_word_enabled": bool(self.mm.profile.wake_word_enabled),
            "wake_word_active": bool(self.wake_word_active),
        }

    def start_wake_word_if_enabled(self) -> bool:
        """Enable openWakeWord only if profile permits (disabled on Eco 2 GB tier)."""
        if not self.mm.profile.wake_word_enabled:
            self.wake_word_active = False
            return False
        try:
            import openwakeword  # type: ignore  # noqa: F401

            self.wake_word_active = True
        except ImportError:
            # openWakeWord optional; Push-to-Talk always remains available
            self.wake_word_active = False
        return self.wake_word_active

    def _resolve_whisper_model(self) -> Optional[Path]:
        w_dir = self.models_dir / "whisper"
        target = f"ggml-{self.mm.profile.whisper_model}.bin"
        candidate = w_dir / target
        if candidate.exists():
            return candidate
        alt = self.models_dir / target
        return alt if alt.exists() else None

    def _resolve_piper_model(self) -> Optional[Path]:
        p_dir = self.models_dir / "piper"
        target = f"{self.mm.profile.piper_voice}.onnx"
        candidate = p_dir / target
        if candidate.exists():
            return candidate
        alt = self.models_dir / target
        return alt if alt.exists() else None

    def transcribe_wav(self, wav_path: str | Path) -> dict[str, Any]:
        wav = Path(wav_path)
        if not wav.exists():
            raise FileNotFoundError(f"Audio WAV file not found: {wav}")

        # Verify valid WAV header
        with wave.open(str(wav), "rb") as wf:
            n_frames = wf.getnframes()
            sr = wf.getframerate()
            duration_s = round(n_frames / max(1, sr), 2)

        self.mm.acquire_stage("whisper")
        try:
            if self._stt_fn is not None:
                transcript = self._stt_fn(wav, self.mm.profile.whisper_model)
                backend = "custom_stt"
            else:
                whisper_bin = self._resolve_whisper_bin()
                whisper_model = self._resolve_whisper_model()
                if whisper_bin and whisper_model is not None:
                    proc = subprocess.run(
                        [
                            whisper_bin,
                            "-m",
                            str(whisper_model),
                            "-f",
                            str(wav),
                            "-nt",
                            "-np",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=60,
                        check=False,
                    )
                    transcript = proc.stdout.strip()
                    backend = "whisper.cpp"
                else:
                    transcript = ""
                    backend = "whisper_unavailable"

            return {
                "text": transcript,
                "backend": backend,
                "model": self.mm.profile.whisper_model,
                "duration_s": duration_s,
            }
        finally:
            if self.mm.profile.memory_strategy in {"sequential", "warm_slm"}:
                self.mm.release_stage("whisper")

    def synthesize_wav(self, text: str, output_wav: Optional[str | Path] = None) -> dict[str, Any]:
        out_path = Path(output_wav) if output_wav else Path(tempfile.mkdtemp()) / "reply.wav"
        out_path.parent.mkdir(parents=True, exist_ok=True)

        self.mm.acquire_stage("piper")
        try:
            if self._tts_fn is not None:
                produced = self._tts_fn(text, out_path, self.mm.profile.piper_voice)
                backend = "custom_tts"
            else:
                piper_bin = self._resolve_piper_bin()
                piper_model = self._resolve_piper_model()
                if piper_bin and piper_model is not None:
                    proc = subprocess.run(
                        [
                            piper_bin,
                            "-m",
                            str(piper_model),
                            "-f",
                            str(out_path),
                        ],
                        input=text,
                        text=True,
                        capture_output=True,
                        timeout=60,
                        check=False,
                    )
                    if out_path.exists() and out_path.stat().st_size > 44:
                        produced = out_path
                        backend = "piper"
                    else:
                        logger.warning("Piper exited %s: %s", proc.returncode, proc.stderr[:200])
                        produced = write_silence_or_tone_wav(out_path, duration_s=0.45, freq_hz=520.0)
                        backend = "pcm_tone_fallback"
                else:
                    # Valid offline WAV chime fallback when Piper binary/voice is not yet installed
                    produced = write_silence_or_tone_wav(out_path, duration_s=0.45, freq_hz=520.0)
                    backend = "pcm_tone_fallback"

            return {
                "wav_path": str(produced),
                "backend": backend,
                "voice": self.mm.profile.piper_voice,
            }
        finally:
            if self.mm.profile.memory_strategy in {"sequential", "warm_slm"}:
                self.mm.release_stage("piper")

    def run_voice_turn(
        self,
        input_wav: str | Path,
        agent: VehicleGPTAgent,
        output_wav: Optional[str | Path] = None,
    ) -> dict[str, Any]:
        """
        End-to-end offline voice diagnostic turn:
          WAV -> whisper.cpp STT -> VehicleGPTAgent -> Piper TTS WAV
        Strictly enforces sequential unloading on Eco (2 GB) devices.
        """
        stt = self.transcribe_wav(input_wav)
        user_text = stt["text"].strip()
        if not user_text:
            user_text = "Check current vehicle health and live sensors."

        diag = agent.diagnose(user_text)
        tts = self.synthesize_wav(diag["answer"], output_wav=output_wav)
        return {
            "stt": stt,
            "query": user_text,
            "diagnosis": diag,
            "tts": tts,
            "lifecycle_log": list(self.mm.lifecycle_log),
            "active_residents_after": sorted(self.mm.active_residents),
        }
