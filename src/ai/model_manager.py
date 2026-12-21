"""Resource-adaptive ModelManager supporting 5 profiles (minimal, eco, balanced, performance, headless).

Detects effective container/VM/cgroup memory & CPU limits (not just host physical RAM),
monitors live memory pressure, and falls back gracefully to deterministic templates if
a local SLM cannot fit safely within the active resource budget.
"""

from __future__ import annotations

import ctypes
import gc
import logging
import os
import platform
import shutil
import subprocess
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
import psutil
import yaml

logger = logging.getLogger(__name__)

FORBIDDEN_QUANTS = ("Q3_", "Q2_", "IQ2", "IQ3")


@dataclass
class EffectiveResources:
    host_total_ram_gb: float
    effective_ram_limit_gb: float
    available_ram_gb: float
    memory_pressure_pct: float
    host_cpu_count: int
    effective_cpu_quota: float
    limit_source: str  # cgroup_v2 | cgroup_v1 | win_job_object | env_override | host_psutil
    is_env_override: bool = False


@dataclass
class HardwareProfile:
    name: str
    max_ram_gb: float
    min_free_ram_mb: float
    slm_enabled: bool
    ui_enabled: bool
    model_name: str
    quant: str
    context_length: int
    thinking_mode_default: bool
    temperature: float
    presence_penalty: float
    fts_top_k: int
    whisper_model: str
    piper_voice: str
    wake_word_enabled: bool
    memory_strategy: str  # template_only | sequential | warm_slm | concurrent


def _read_win_job_memory_limit_bytes() -> tuple[Optional[int], str]:
    """Read Windows Kernel Job Object memory limit when running inside a constrained job."""
    if os.name != "nt":
        return None, "host_psutil"
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        in_job = wintypes.BOOL(False)
        hproc = kernel32.GetCurrentProcess()
        if not kernel32.IsProcessInJob(hproc, None, ctypes.byref(in_job)) or not in_job.value:
            return None, "host_psutil"

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class _BASIC(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _EXTENDED(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BASIC),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = _EXTENDED()
        ret_len = wintypes.DWORD(0)
        JobObjectExtendedLimitInformation = 9
        ok = kernel32.QueryInformationJobObject(
            None,
            JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
            ctypes.byref(ret_len),
        )
        if not ok:
            return None, "host_psutil"
        flags = info.BasicLimitInformation.LimitFlags
        JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
        JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
        limits = []
        if (flags & JOB_OBJECT_LIMIT_JOB_MEMORY) and info.JobMemoryLimit > 0:
            limits.append(int(info.JobMemoryLimit))
        if (flags & JOB_OBJECT_LIMIT_PROCESS_MEMORY) and info.ProcessMemoryLimit > 0:
            limits.append(int(info.ProcessMemoryLimit))
        if limits:
            return min(limits), "win_job_object"
    except Exception:
        pass
    return None, "host_psutil"


def _read_cgroup_memory_limit_bytes() -> tuple[Optional[int], str]:
    """Read Linux cgroup v2/v1 or Windows Job Object memory limit when constrained."""
    v2 = Path("/sys/fs/cgroup/memory.max")
    if v2.exists():
        raw = v2.read_text(encoding="utf-8").strip()
        if raw.isdigit():
            val = int(raw)
            if val < (1 << 50):
                return val, "cgroup_v2"
    v1 = Path("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    if v1.exists():
        raw = v1.read_text(encoding="utf-8").strip()
        if raw.isdigit():
            val = int(raw)
            if val < (1 << 50):
                return val, "cgroup_v1"
    return _read_win_job_memory_limit_bytes()


def _read_cgroup_cpu_quota(host_cpus: int) -> float:
    """Read Linux cgroup v2/v1 CPU quota or affinity count."""
    v2 = Path("/sys/fs/cgroup/cpu.max")
    if v2.exists():
        parts = v2.read_text(encoding="utf-8").strip().split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            period = max(1, int(parts[1]))
            return round(max(0.25, int(parts[0]) / period), 2)
    if hasattr(os, "sched_getaffinity"):
        try:
            return float(len(os.sched_getaffinity(0)))
        except Exception:
            pass
    return float(host_cpus)


def detect_effective_resources() -> EffectiveResources:
    """Inspect host RAM, container cgroup limits, env overrides, memory pressure, and CPU quota."""
    vm = psutil.virtual_memory()
    host_total_gb = vm.total / (1024.0 ** 3)
    host_avail_gb = vm.available / (1024.0 ** 3)
    host_cpus = os.cpu_count() or 2

    limit_bytes, source = _read_cgroup_memory_limit_bytes()
    effective_gb = host_total_gb
    if limit_bytes is not None:
        effective_gb = min(host_total_gb, limit_bytes / (1024.0 ** 3))

    # Optional explicit container/launcher override via AUTOSAGE_MEM_LIMIT_GB
    is_env_override = False
    env_mem = os.environ.get("AUTOSAGE_MEM_LIMIT_GB")
    if env_mem:
        try:
            effective_gb = min(effective_gb, float(env_mem))
            source = f"env_override (base={source})"
            is_env_override = True
        except ValueError:
            pass

    eff_cpu = _read_cgroup_cpu_quota(host_cpus)
    env_cpu = os.environ.get("AUTOSAGE_CPU_LIMIT")
    if env_cpu:
        try:
            eff_cpu = max(0.5, min(float(host_cpus), float(env_cpu)))
            is_env_override = True
        except ValueError:
            pass

    return EffectiveResources(
        host_total_ram_gb=round(host_total_gb, 2),
        effective_ram_limit_gb=round(effective_gb, 2),
        available_ram_gb=round(min(host_avail_gb, effective_gb), 2),
        memory_pressure_pct=round(float(vm.percent), 1),
        host_cpu_count=host_cpus,
        effective_cpu_quota=round(eff_cpu, 2),
        limit_source=source,
        is_env_override=is_env_override,
    )


def detect_system_ram_gb() -> float:
    return detect_effective_resources().effective_ram_limit_gb


class ModelManager:
    """
    Loads config/profiles.yaml, selects the matching resource profile (auto or manual),
    validates quantization (>= Q4_K_S), enforces memory lifecycle across SLM/Whisper/Piper,
    and falls back safely to deterministic templates when resources cannot fit a model.
    """

    def __init__(
        self,
        profiles_path: str | Path = "config/profiles.yaml",
        profile_override: Optional[str] = None,
        ram_gb_override: Optional[float] = None,
        custom_llm_fn: Optional[Callable[[str, str, bool, dict[str, Any]], str]] = None,
    ) -> None:
        self.profiles_path = Path(profiles_path)
        self.raw_cfg = yaml.safe_load(self.profiles_path.read_text(encoding="utf-8"))
        self.resources = detect_effective_resources()
        if ram_gb_override is not None:
            self.resources.effective_ram_limit_gb = float(ram_gb_override)
            self.resources.limit_source = "manual_ram_override"
        self.system_ram_gb = self.resources.effective_ram_limit_gb
        self.auto_selected = profile_override is None
        self.profile = self._select_profile(profile_override)
        self._validate_quantization(self.profile.quant)

        self.active_residents: set[str] = set()
        self.lifecycle_log: list[str] = []
        self._llama_cpp_instance: Any = None
        self._llama_server_proc: Optional[subprocess.Popen[bytes]] = None
        self._llama_server_port: int = 18081
        self._custom_llm_fn = custom_llm_fn
        self.last_fallback_reason: Optional[str] = None

    def available_profiles(self) -> list[str]:
        return list(self.raw_cfg.get("profiles", {}).keys())

    def _build_profile(self, name: str, cfg: dict[str, Any]) -> HardwareProfile:
        slm = cfg["slm"]
        voice = cfg["voice"]
        ret = cfg.get("retrieval", {})
        return HardwareProfile(
            name=name,
            max_ram_gb=float(cfg["max_ram_gb"]),
            min_free_ram_mb=float(cfg.get("min_free_ram_mb", 800)),
            slm_enabled=bool(cfg.get("slm_enabled", True)),
            ui_enabled=bool(cfg.get("ui_enabled", True)),
            model_name=str(slm["model_name"]),
            quant=str(slm["quant"]),
            context_length=int(slm["context_length"]),
            thinking_mode_default=bool(slm.get("thinking_mode_default", False)),
            temperature=float(slm.get("temperature", 0.2)),
            presence_penalty=float(slm.get("presence_penalty", 1.2)),
            fts_top_k=int(ret.get("fts_top_k", 3)),
            whisper_model=str(voice["whisper_model"]),
            piper_voice=str(voice["piper_voice"]),
            wake_word_enabled=bool(voice.get("wake_word_enabled", False)),
            memory_strategy=str(cfg["memory_strategy"]),
        )

    def _select_profile(self, override: Optional[str]) -> HardwareProfile:
        profiles = self.raw_cfg.get("profiles", {})
        if override and override.lower().strip() != "auto":
            key = override.lower().strip()
            if key not in profiles:
                raise ValueError(f"Unknown profile '{override}'. Available: {list(profiles.keys())}")
            return self._build_profile(key, profiles[key])

        # Exclude headless from automatic RAM-based selection
        auto_candidates = [
            (name, cfg) for name, cfg in profiles.items() if name != "headless"
        ]
        auto_candidates.sort(key=lambda kv: float(kv[1]["max_ram_gb"]))
        selected_name, selected_cfg = auto_candidates[-1]
        for name, cfg in auto_candidates:
            if self.resources.effective_ram_limit_gb <= float(cfg["max_ram_gb"]):
                selected_name, selected_cfg = name, cfg
                break
        return self._build_profile(selected_name, selected_cfg)

    def switch_profile(self, profile_name: str) -> HardwareProfile:
        """Runtime profile switch (releases loaded SLM if strategy or ctx changes)."""
        self.release_stage("slm")
        if profile_name.lower().strip() == "auto":
            self.resources = detect_effective_resources()
            self.auto_selected = True
            self.profile = self._select_profile(None)
        else:
            self.auto_selected = False
            self.profile = self._select_profile(profile_name)
        self._validate_quantization(self.profile.quant)
        return self.profile

    @staticmethod
    def _validate_quantization(quant: str) -> None:
        q_upper = quant.upper()
        for bad in FORBIDDEN_QUANTS:
            if q_upper.startswith(bad):
                raise ValueError(
                    f"Forbidden sub-4-bit quantization '{quant}'. Use Q4_K_S, Q4_K_M, or Q5_0."
                )

    def _inference_threads(self) -> int:
        return max(1, min(8, int(round(self.resources.effective_cpu_quota))))

    def resolve_gguf_path(self) -> Optional[Path]:
        models_dir = Path(self.raw_cfg.get("runtime", {}).get("models_dir", "models"))
        if not models_dir.exists():
            return None
        target_stem = self.profile.model_name.lower()
        target_quant = self.profile.quant.lower()
        candidates = sorted(models_dir.glob("*.gguf"))
        for c in candidates:
            name_low = c.name.lower()
            if target_stem in name_low and target_quant in name_low:
                return c
        for c in candidates:
            if target_stem in c.name.lower():
                return c
        return candidates[0] if candidates else None

    def can_fit_slm(self) -> tuple[bool, str]:
        """Safety check before loading a GGUF model to prevent OOM crashes."""
        if not self.profile.slm_enabled or self.profile.memory_strategy == "template_only":
            return False, f"profile '{self.profile.name}' disables SLM (template_only)"
        avail_mb = self.resources.available_ram_gb * 1024.0
        # Live host check (unless manually overridden for unit test simulation)
        if self.resources.limit_source not in {"manual_ram_override"}:
            live_avail_mb = psutil.virtual_memory().available / (1024.0 * 1024.0)
            avail_mb = min(avail_mb, live_avail_mb)
        if avail_mb < self.profile.min_free_ram_mb:
            return False, f"insufficient available RAM ({avail_mb:.0f} MB < {self.profile.min_free_ram_mb:.0f} MB required)"
        return True, "ok"

    # ------------------------------------------------------------------
    # Lifecycle management
    # ------------------------------------------------------------------
    def acquire_stage(self, stage: str) -> None:
        strategy = self.profile.memory_strategy
        if strategy in {"sequential", "template_only"}:
            for other in list(self.active_residents):
                if other != stage:
                    self.release_stage(other)
        elif strategy == "warm_slm":
            if stage in {"whisper", "piper"}:
                other_voice = "piper" if stage == "whisper" else "whisper"
                if other_voice in self.active_residents:
                    self.release_stage(other_voice)
        self.active_residents.add(stage)
        self.lifecycle_log.append(f"acquire:{stage}")

    def release_stage(self, stage: str) -> None:
        if stage == "slm":
            self._unload_slm()
        self.active_residents.discard(stage)
        self.lifecycle_log.append(f"release:{stage}")
        if self.profile.memory_strategy in {"sequential", "template_only"}:
            gc.collect()

    def _unload_slm(self) -> None:
        if self._llama_cpp_instance is not None:
            self._llama_cpp_instance = None
        if self._llama_server_proc is not None:
            try:
                self._llama_server_proc.terminate()
                self._llama_server_proc.wait(timeout=4)
            except Exception:
                try:
                    self._llama_server_proc.kill()
                except Exception:
                    pass
            self._llama_server_proc = None

    def _resolve_llama_server_bin(self) -> Optional[str]:
        for candidate in (
            Path("tools/llama.cpp/llama-server.exe"),
            Path("tools/llama.cpp/llama-server"),
        ):
            if candidate.exists():
                return str(candidate.resolve())
        server_bin = self.raw_cfg.get("runtime", {}).get("llama_server_bin", "llama-server")
        return shutil.which(server_bin)

    def _wait_llama_server_ready(self, timeout_s: float = 25.0) -> bool:
        deadline = time.time() + timeout_s
        url = f"http://127.0.0.1:{self._llama_server_port}/health"
        while time.time() < deadline:
            if self._llama_server_proc is not None and self._llama_server_proc.poll() is not None:
                return False
            try:
                if httpx.get(url, timeout=1.0).status_code == 200:
                    return True
            except Exception:
                pass
            time.sleep(0.25)
        return False

    def _ensure_local_slm(self) -> str:
        if self._custom_llm_fn is not None:
            return "custom"

        fits, reason = self.can_fit_slm()
        if not fits:
            self.last_fallback_reason = reason
            return "offline_template"

        gguf = self.resolve_gguf_path()
        if gguf is None:
            self.last_fallback_reason = "no local GGUF model found in models/"
            return "offline_template"

        server_bin = self._resolve_llama_server_bin()
        if server_bin is not None:
            if self._llama_server_proc is None or self._llama_server_proc.poll() is not None:
                threads = self._inference_threads()
                self._llama_server_proc = subprocess.Popen(
                    [
                        server_bin,
                        "-m", str(gguf),
                        "-c", str(self.profile.context_length),
                        "-t", str(threads),
                        "-ngl", "0",  # Force CPU-only inference for hardware-independent reproducibility
                        "--port", str(self._llama_server_port),
                        "--host", "127.0.0.1",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                if not self._wait_llama_server_ready(timeout_s=25.0):
                    self.last_fallback_reason = "llama-server failed to start or crashed"
                    self._unload_slm()
                    return "offline_template"
            self.last_fallback_reason = None
            return "llama_server"

        if self._llama_cpp_instance is not None:
            return "llama_cpp"
        try:
            from llama_cpp import Llama  # type: ignore

            self._llama_cpp_instance = Llama(
                model_path=str(gguf),
                n_ctx=self.profile.context_length,
                n_threads=self._inference_threads(),
                n_gpu_layers=0,
                verbose=False,
            )
            self.last_fallback_reason = None
            return "llama_cpp"
        except Exception as exc:
            self.last_fallback_reason = f"llama-cpp unavailable: {exc}"
        return "offline_template"

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        thinking_mode: Optional[bool] = None,
        max_tokens: int = 256,
        fallback_renderer: Optional[Callable[[], str]] = None,
    ) -> dict[str, Any]:
        think = self.profile.thinking_mode_default if thinking_mode is None else bool(thinking_mode)
        self.acquire_stage("slm")
        t0 = time.perf_counter()
        try:
            backend = self._ensure_local_slm()
            params = {
                "model": self.profile.model_name,
                "quant": self.profile.quant,
                "temperature": self.profile.temperature,
                "presence_penalty": self.profile.presence_penalty,
                "context_length": self.profile.context_length,
                "threads": self._inference_threads(),
                "thinking_mode": think,
                "max_tokens": max_tokens,
            }

            if backend == "custom" and self._custom_llm_fn is not None:
                text = self._custom_llm_fn(system_prompt, user_prompt, think, params)
            elif backend == "llama_server":
                qwen_prefix = "" if think else "/no_think\n"
                r = httpx.post(
                    f"http://127.0.0.1:{self._llama_server_port}/v1/chat/completions",
                    json={
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": f"{qwen_prefix}{user_prompt}"},
                        ],
                        "temperature": self.profile.temperature,
                        "presence_penalty": self.profile.presence_penalty,
                        "max_tokens": max_tokens,
                    },
                    timeout=90.0,
                )
                r.raise_for_status()
                text = r.json()["choices"][0]["message"]["content"]
            elif backend == "llama_cpp" and self._llama_cpp_instance is not None:
                qwen_prefix = "" if think else "/no_think\n"
                resp = self._llama_cpp_instance.create_chat_completion(
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": f"{qwen_prefix}{user_prompt}"},
                    ],
                    temperature=self.profile.temperature,
                    presence_penalty=self.profile.presence_penalty,
                    max_tokens=max_tokens,
                )
                text = resp["choices"][0]["message"]["content"]
            else:
                text = fallback_renderer() if fallback_renderer else "Local GGUF model unavailable."

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "text": text,
                "backend": backend,
                "profile": self.profile.name,
                "model": f"{self.profile.model_name} ({self.profile.quant})",
                "context_length": self.profile.context_length,
                "thinking_mode": think,
                "latency_ms": latency_ms,
                "fallback_reason": self.last_fallback_reason,
            }
        except Exception as exc:
            self.last_fallback_reason = str(exc)
            return {
                "text": fallback_renderer() if fallback_renderer else "Fallback template.",
                "backend": "offline_template",
                "profile": self.profile.name,
                "model": f"{self.profile.model_name} ({self.profile.quant})",
                "context_length": self.profile.context_length,
                "thinking_mode": think,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "fallback_reason": self.last_fallback_reason,
            }
        finally:
            if self.profile.memory_strategy in {"sequential", "template_only"}:
                self.release_stage("slm")

    def status_dict(self) -> dict[str, Any]:
        slm_rss_mb = 0.0
        if self._llama_server_proc is not None and self._llama_server_proc.poll() is None:
            try:
                slm_rss_mb = round(psutil.Process(self._llama_server_proc.pid).memory_info().rss / (1024 * 1024), 2)
            except psutil.Error:
                pass
        app_rss_mb = round(psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024), 2)
        fits, fit_msg = self.can_fit_slm()
        return {
            "profile": self.profile.name,
            "auto_selected": self.auto_selected,
            "available_profiles": self.available_profiles(),
            "system_ram_gb": self.resources.effective_ram_limit_gb,
            "host_total_ram_gb": self.resources.host_total_ram_gb,
            "available_ram_gb": self.resources.available_ram_gb,
            "memory_pressure_pct": self.resources.memory_pressure_pct,
            "effective_cpu_quota": self.resources.effective_cpu_quota,
            "host_cpu_count": self.resources.host_cpu_count,
            "limit_source": self.resources.limit_source,
            "is_env_override": self.resources.is_env_override,
            "cpu_only_enforced": True,
            "model_name": self.profile.model_name,
            "quant": self.profile.quant,
            "slm_enabled": self.profile.slm_enabled,
            "ui_enabled": self.profile.ui_enabled,
            "slm_fits": fits,
            "slm_fit_reason": fit_msg,
            "context_length": self.profile.context_length,
            "threads": self._inference_threads(),
            "thinking_mode_default": self.profile.thinking_mode_default,
            "memory_strategy": self.profile.memory_strategy,
            "whisper_model": self.profile.whisper_model,
            "piper_voice": self.profile.piper_voice,
            "wake_word_enabled": self.profile.wake_word_enabled,
            "active_residents": sorted(self.active_residents),
            "gguf_found": self.resolve_gguf_path() is not None,
            "llama_server_found": self._resolve_llama_server_bin() is not None,
            "app_rss_mb": app_rss_mb,
            "slm_rss_mb": slm_rss_mb,
            "total_rss_mb": round(app_rss_mb + slm_rss_mb, 2),
        }
