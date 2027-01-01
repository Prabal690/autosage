"""Unified IngestionAdapter interface, SAE J1979 schema, read-only guard, and J1699 warm-up guard."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Iterator, Optional

import yaml

from src.storage.db import UNIFIED_PIDS, utc_now_iso

# Principle: Strictly read-only diagnostic monitoring.
# Allowed SAE J1979 OBD-II modes:
#   01 = Show current data
#   02 = Show freeze frame data
#   03 = Show stored DTCs
#   07 = Show pending DTCs
#   09 = Request vehicle information (VIN, calibration IDs)
ALLOWED_OBD_MODES: frozenset[int] = frozenset({0x01, 0x02, 0x03, 0x07, 0x09})
FORBIDDEN_OBD_MODES: frozenset[int] = frozenset({0x04, 0x05, 0x06, 0x08, 0x0A})

FORBIDDEN_OBD_COMMAND_KEYWORDS: tuple[str, ...] = (
    "CLEAR",
    "RESET",
    "ERASE",
    "WRITE",
    "ACTUAT",
    "TEST_CONTROL",
    "SECURITY",
    "REPROGRAM",
    "FLASH",
)


def is_obd_mode_allowed(mode: int) -> bool:
    return int(mode) in ALLOWED_OBD_MODES


def load_pid_thresholds(path: str | Path = "config/pid_thresholds.yaml") -> dict[str, Any]:
    cfg_path = Path(path)
    if not cfg_path.exists():
        return {"pids": {}, "triage": {"warmup_guard_seconds": 30}}
    return yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}


def clamp_pid(pid: str, value: Optional[float], thresholds: dict[str, Any]) -> Optional[float]:
    if value is None:
        return None
    meta = thresholds.get("pids", {}).get(pid, {})
    p_min = meta.get("physical_min")
    p_max = meta.get("physical_max")
    val = float(value)
    if p_min is not None:
        val = max(float(p_min), val)
    if p_max is not None:
        val = min(float(p_max), val)
    return round(val, 4)


def classify_operating_state(
    rpm: Optional[float],
    speed: Optional[float],
    powertrain_type: str = "ICE",
) -> str:
    """
    Powertrain-aware operating-state classifier.
    CRITICAL: RPM == 0 does NOT automatically mean ignition-off, especially on HEV/PHEV/EV.
    """
    pt = (powertrain_type or "UNKNOWN").upper().strip()
    spd = float(speed) if speed is not None else None
    if rpm is None:
        return "UNKNOWN"
    rpm_f = float(rpm)
    if pt == "EV":
        return "EV_DRIVE" if (spd is not None and spd > 1.0) else "EV_STOPPED"
    if pt in {"HEV", "PHEV"}:
        if rpm_f <= 100.0:
            return "HYBRID_EV_DRIVE" if (spd is not None and spd > 1.0) else "HYBRID_ENGINE_STOPPED"
        return "HYBRID_ICE_DRIVE" if (spd is not None and spd > 1.0) else "HYBRID_ICE_IDLE"
    # ICE / conventional powertrain
    if rpm_f <= 100.0:
        if spd is not None and spd > 1.0:
            return "ICE_COAST_OR_RPM0_MOVING"
        return "ICE_STOPPED_OR_KEY_ON"
    if spd is None or spd <= 1.0:
        return "ICE_IDLE"
    if spd < 60.0:
        return "ICE_LOW_SPEED"
    return "ICE_CRUISE"


class WarmupGuard:
    """
    SAE J1699 warm-up guard: tracks continuous engine runtime (RPM > 0).
    Suppresses anomaly alerts for the first `guard_seconds` (default 30s)
    after engine start to prevent cranking/open-loop false positives.
    """

    def __init__(self, guard_seconds: float = 30.0) -> None:
        self.guard_seconds = float(guard_seconds)
        self._engine_start_epoch: Optional[float] = None
        self._last_epoch: Optional[float] = None
        self.engine_runtime_s: float = 0.0

    def reset(self) -> None:
        self._engine_start_epoch = None
        self._last_epoch = None
        self.engine_runtime_s = 0.0

    def update(self, rpm: Optional[float], epoch: Optional[float] = None) -> dict[str, Any]:
        now = float(epoch if epoch is not None else time.time())
        rpm_val = float(rpm or 0.0)

        if rpm_val <= 0.0:
            self._engine_start_epoch = None
            self._last_epoch = now
            self.engine_runtime_s = 0.0
            return {
                "engine_state": "ENGINE_OFF",
                "engine_runtime_s": 0.0,
                "suppress_anomalies": False,
                "warmup_remaining_s": 0.0,
            }

        if self._engine_start_epoch is None:
            self._engine_start_epoch = now
            self.engine_runtime_s = 0.0
        else:
            self.engine_runtime_s = max(0.0, now - self._engine_start_epoch)
        self._last_epoch = now

        in_warmup = self.engine_runtime_s < self.guard_seconds
        remaining = max(0.0, self.guard_seconds - self.engine_runtime_s) if in_warmup else 0.0
        return {
            "engine_state": "ENGINE_ON",
            "engine_runtime_s": round(self.engine_runtime_s, 2),
            "suppress_anomalies": in_warmup,
            "warmup_remaining_s": round(remaining, 2),
        }


class IngestionAdapter(ABC):
    """Unified read-only telemetry ingestion interface across Replay, ELM327 OBD-II, and SocketCAN."""

    read_only: bool = True

    def __init__(
        self,
        thresholds_path: str | Path = "config/pid_thresholds.yaml",
        powertrain_type: str = "ICE",
        stale_after_s: float = 5.0,
    ) -> None:
        self.thresholds = load_pid_thresholds(thresholds_path)
        self.powertrain_type = powertrain_type
        self.stale_after_s = float(stale_after_s)
        guard_sec = float(self.thresholds.get("triage", {}).get("warmup_guard_seconds", 30.0))
        self.warmup_guard = WarmupGuard(guard_seconds=guard_sec)
        self.connected = False
        self.last_snapshot_monotonic: Optional[float] = None

    def reset_session_state(self) -> None:
        """Clear warm-up timer and freshness tracking when switching source or session."""
        self.warmup_guard.reset()
        self.last_snapshot_monotonic = None

    def last_valid_age_s(self, now_monotonic: Optional[float] = None) -> Optional[float]:
        if self.last_snapshot_monotonic is None:
            return None
        now = time.monotonic() if now_monotonic is None else now_monotonic
        return round(max(0.0, now - self.last_snapshot_monotonic), 3)

    def is_stale(self, now_monotonic: Optional[float] = None) -> bool:
        if not self.connected or self.last_snapshot_monotonic is None:
            return True
        now = time.monotonic() if now_monotonic is None else now_monotonic
        return (now - self.last_snapshot_monotonic) > self.stale_after_s

    def connection_state(self, now_monotonic: Optional[float] = None) -> str:
        if not self.connected:
            return "DISCONNECTED"
        if self.is_stale(now_monotonic=now_monotonic):
            return "CONNECTED_STALE"
        return "CONNECTED_FRESH"

    def normalize_snapshot(
        self,
        raw: dict[str, Any],
        epoch: Optional[float] = None,
        *,
        update_freshness: bool = True,
        data_stale: bool = False,
        connection_state: Optional[str] = None,
        stale_pids: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        ep = float(epoch if epoch is not None else raw.get("epoch") or time.time())
        ts = raw.get("timestamp") or utc_now_iso()
        snap: dict[str, Any] = {
            "timestamp": ts,
            "epoch": ep,
            "is_injected": bool(raw.get("is_injected", False)),
            "fault_tag": raw.get("fault_tag"),
            "data_stale": bool(data_stale),
            "stale_pids": list(stale_pids or []),
        }
        for pid in UNIFIED_PIDS:
            val = raw.get(pid)
            snap[pid] = clamp_pid(pid, float(val), self.thresholds) if val not in (None, "") else None

        guard_info = self.warmup_guard.update(snap.get("RPM"), ep)
        snap.update(guard_info)
        snap["operating_state"] = classify_operating_state(
            snap.get("RPM"), snap.get("SPEED"), powertrain_type=self.powertrain_type
        )
        if update_freshness:
            self.last_snapshot_monotonic = time.monotonic()
        snap["connection_state"] = connection_state or self.connection_state()
        return snap

    @abstractmethod
    def connect(self) -> bool:
        """Open read-only connection to telemetry source."""

    @abstractmethod
    def disconnect(self) -> None:
        """Close connection to telemetry source."""

    @abstractmethod
    def read_snapshot(self) -> Optional[dict[str, Any]]:
        """Read next normalized SAE J1979 snapshot."""

    def read_dtcs(self) -> list[dict[str, Any]]:
        """Return any active DTCs reported by the adapter."""
        return []

    def read_dtcs_result(self) -> dict[str, Any]:
        """Return DTC read status distinguishing ok (even if empty) from unavailable/error."""
        try:
            dtcs = self.read_dtcs()
            return {"status": "ok", "dtcs": list(dtcs), "error": None}
        except Exception as exc:
            return {"status": "error", "dtcs": [], "error": str(exc)}

    def stream(self, interval_s: float = 1.0) -> Iterator[dict[str, Any]]:
        """Yield snapshots at a fixed cadence (default 1 Hz)."""
        if not self.connected:
            self.connect()
        while self.connected:
            snap = self.read_snapshot()
            if snap is not None:
                yield snap
            if interval_s > 0:
                time.sleep(interval_s)
