"""Receive-only Linux SocketCAN / ICSim ingestion plugin.

SAFETY ENFORCEMENT:
  - Strictly listen-only (no transmit path). Calling send()/transmit() raises PermissionError.
  - Initializes all sensor fields to None until actual CAN frames arrive (no synthetic defaults).
  - Tracks per-signal monotonic receive times; timeouts, unrelated frames, and malformed frames
    NEVER refresh freshness or keep expired values alive as current evidence.
"""

from __future__ import annotations

import logging
import platform
import socket
import struct
import time
from pathlib import Path
from typing import Any, Optional

from src.ingestion.adapter import IngestionAdapter
from src.storage.db import UNIFIED_PIDS, utc_now_iso

logger = logging.getLogger(__name__)

# SAE J1979 Mode 01 PID -> (unified_pid_name, required_payload_bytes)
_MODE01_PID_SPECS: dict[int, tuple[str, int]] = {
    0x0C: ("RPM", 2),
    0x0D: ("SPEED", 1),
    0x05: ("ECT", 1),
    0x10: ("MAF", 2),
    0x0B: ("MAP", 1),
    0x0F: ("IAT", 1),
    0x11: ("TP", 1),
    0x04: ("LOAD_PCT", 1),
}


class SocketCANSource(IngestionAdapter):
    """Receive-only SocketCAN reader for Linux / ICSim (`vcan0` / `can0`)."""

    CAN_FRAME_FMT = "=IB3x8s"
    read_only: bool = True
    listen_only: bool = True

    def __init__(
        self,
        interface: str = "vcan0",
        thresholds_path: str | Path = "config/pid_thresholds.yaml",
        powertrain_type: str = "ICE",
        stale_after_s: float = 5.0,
    ) -> None:
        super().__init__(
            thresholds_path=thresholds_path,
            powertrain_type=powertrain_type,
            stale_after_s=stale_after_s,
        )
        self.interface = interface
        self._sock: Optional[socket.socket] = None
        # Last decoded values (kept for diagnostics metadata only; expired values become None in snapshots)
        self._state: dict[str, Optional[float]] = {pid: None for pid in UNIFIED_PIDS}
        self._signal_last_monotonic: dict[str, float] = {}
        self._last_valid_frame_monotonic: Optional[float] = None
        self.malformed_frame_count: int = 0
        self.ignored_frame_count: int = 0
        self.timeout_count: int = 0
        self.valid_frame_count: int = 0

    def send(self, *_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("CAN transmit is strictly prohibited: SocketCANSource is listen-only.")

    def transmit(self, *_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("CAN transmit is strictly prohibited: SocketCANSource is listen-only.")

    def reset_session_state(self) -> None:
        super().reset_session_state()
        self._state = {pid: None for pid in UNIFIED_PIDS}
        self._signal_last_monotonic.clear()
        self._last_valid_frame_monotonic = None
        self.malformed_frame_count = 0
        self.ignored_frame_count = 0
        self.timeout_count = 0
        self.valid_frame_count = 0

    def connect(self) -> bool:
        self.reset_session_state()
        if platform.system() != "Linux" or not hasattr(socket, "AF_CAN"):
            logger.warning("SocketCAN is only supported on Linux AF_CAN kernels.")
            self.connected = False
            return False
        try:
            sock = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
            sock.settimeout(0.2)
            sock.bind((self.interface,))
            self._sock = sock
            self.connected = True
            return True
        except Exception as exc:
            logger.error("Failed to bind SocketCAN interface %s: %s", self.interface, exc)
            self.connected = False
            return False

    def disconnect(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
        self._sock = None
        self.connected = False

    def last_valid_age_s(self, now_monotonic: Optional[float] = None) -> Optional[float]:
        if self._last_valid_frame_monotonic is None:
            return None
        now = time.monotonic() if now_monotonic is None else now_monotonic
        return round(max(0.0, now - self._last_valid_frame_monotonic), 3)

    def is_stale(self, now_monotonic: Optional[float] = None) -> bool:
        if not self.connected or self._last_valid_frame_monotonic is None:
            return True
        now = time.monotonic() if now_monotonic is None else now_monotonic
        return (now - self._last_valid_frame_monotonic) > self.stale_after_s

    def _decode_frame(
        self,
        can_id: int,
        data: bytes,
        dlc: Optional[int] = None,
        now_monotonic: Optional[float] = None,
    ) -> Optional[str]:
        """
        Strictly validate and decode standard SAE J1979 Mode 01 response frames (0x7E8..0x7EF).
        Returns the decoded unified PID name, or None for unrelated/malformed frames.
        """
        if not (0x7E8 <= can_id <= 0x7EF):
            self.ignored_frame_count += 1
            return None
        if dlc is not None:
            if not (0 <= dlc <= 8) or dlc > len(data):
                self.malformed_frame_count += 1
                return None
            payload = data[:dlc]
        else:
            payload = data

        if len(payload) < 3:
            self.malformed_frame_count += 1
            return None

        # ISO-TP single-frame Mode 01 positive response
        length_byte = payload[0]
        service = payload[1]
        pid = payload[2]
        if service != 0x41:
            self.ignored_frame_count += 1
            return None

        spec = _MODE01_PID_SPECS.get(pid)
        if spec is None:
            self.ignored_frame_count += 1
            return None

        unified_pid, data_bytes = spec
        # Require both the ISO-TP length field and actual buffer to hold all PID bytes
        if length_byte < (2 + data_bytes) or len(payload) < (3 + data_bytes):
            self.malformed_frame_count += 1
            return None

        a = payload[3]
        b = payload[4] if data_bytes == 2 else 0

        if pid == 0x0C:
            value = ((a * 256) + b) / 4.0
        elif pid == 0x0D:
            value = float(a)
        elif pid == 0x05:
            value = float(a) - 40.0
        elif pid == 0x10:
            value = ((a * 256) + b) / 100.0
        elif pid == 0x0B:
            value = float(a)
        elif pid == 0x0F:
            value = float(a) - 40.0
        elif pid == 0x11:
            value = (a * 100.0) / 255.0
        elif pid == 0x04:
            value = (a * 100.0) / 255.0
        else:
            return None

        mono = time.monotonic() if now_monotonic is None else now_monotonic
        self._state[unified_pid] = value
        self._signal_last_monotonic[unified_pid] = mono
        self._last_valid_frame_monotonic = mono
        self.last_snapshot_monotonic = mono
        self.valid_frame_count += 1
        return unified_pid

    def read_dtcs_result(self) -> dict[str, Any]:
        """Receive-only CAN does not transmit Mode 03/07 DTC requests."""
        return {
            "status": "unavailable",
            "dtcs": [],
            "error": "Receive-only CAN mode cannot poll ECU DTC lists without transmitting.",
        }

    def read_snapshot(self, now_monotonic: Optional[float] = None) -> Optional[dict[str, Any]]:
        if not self.connected or self._sock is None:
            return None
        mono_before = time.monotonic() if now_monotonic is None else now_monotonic
        decoded_pid: Optional[str] = None
        try:
            frame = self._sock.recv(16)
            if len(frame) != 16:
                self.malformed_frame_count += 1
            else:
                can_id, dlc, data = struct.unpack(self.CAN_FRAME_FMT, frame)
                decoded_pid = self._decode_frame(
                    can_id & 0x1FFFFFFF,
                    data,
                    dlc=dlc,
                    now_monotonic=mono_before,
                )
        except socket.timeout:
            self.timeout_count += 1
        except OSError as exc:
            logger.warning("SocketCAN receive error on %s: %s", self.interface, exc)
            self.disconnect()
            return None

        mono_eval = time.monotonic() if now_monotonic is None else now_monotonic
        now = time.time()
        raw: dict[str, Any] = {"timestamp": utc_now_iso(), "epoch": now}
        fresh_pids: list[str] = []
        stale_pids: list[str] = []
        signal_age_s: dict[str, float] = {}

        for pid in UNIFIED_PIDS:
            last_mono = self._signal_last_monotonic.get(pid)
            if last_mono is None:
                raw[pid] = None
                continue
            age = max(0.0, mono_eval - last_mono)
            signal_age_s[pid] = round(age, 3)
            if age <= self.stale_after_s:
                raw[pid] = self._state[pid]
                fresh_pids.append(pid)
            else:
                # Expired signal: NEVER report stale cached value as current evidence
                raw[pid] = None
                stale_pids.append(pid)

        overall_stale = len(fresh_pids) == 0
        conn_state = "CONNECTED_FRESH" if not overall_stale else "CONNECTED_STALE"
        snap = self.normalize_snapshot(
            raw,
            epoch=now,
            update_freshness=(decoded_pid is not None),
            data_stale=overall_stale,
            connection_state=conn_state,
            stale_pids=stale_pids,
        )
        snap["signal_age_s"] = signal_age_s
        snap["fresh_pids"] = fresh_pids
        return snap
