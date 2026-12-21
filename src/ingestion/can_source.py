"""Receive-only Linux SocketCAN / ICSim ingestion plugin.

SAFETY ENFORCEMENT:
  - Strictly listen-only (no transmit path). Calling send()/transmit() raises PermissionError.
  - Initializes all sensor fields to None until actual CAN frames arrive (no synthetic defaults).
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
    ) -> None:
        super().__init__(thresholds_path=thresholds_path, powertrain_type=powertrain_type)
        self.interface = interface
        self._sock: Optional[socket.socket] = None
        # No synthetic sensor defaults — remain None until real frames are decoded
        self._state: dict[str, Optional[float]] = {pid: None for pid in UNIFIED_PIDS}

    def send(self, *_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("CAN transmit is strictly prohibited: SocketCANSource is listen-only.")

    def transmit(self, *_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("CAN transmit is strictly prohibited: SocketCANSource is listen-only.")

    def connect(self) -> bool:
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

    def _decode_frame(self, can_id: int, data: bytes) -> None:
        """Decode standard SAE J1979 Mode 01 response frames (0x7E8..0x7EF) only."""
        if 0x7E8 <= can_id <= 0x7EF and len(data) >= 4 and data[1] == 0x41:
            pid = data[2]
            a = data[3]
            b = data[4] if len(data) > 4 else 0
            if pid == 0x0C:
                self._state["RPM"] = ((a * 256) + b) / 4.0
            elif pid == 0x0D:
                self._state["SPEED"] = float(a)
            elif pid == 0x05:
                self._state["ECT"] = float(a) - 40.0
            elif pid == 0x10:
                self._state["MAF"] = ((a * 256) + b) / 100.0
            elif pid == 0x0B:
                self._state["MAP"] = float(a)
            elif pid == 0x0F:
                self._state["IAT"] = float(a) - 40.0
            elif pid == 0x11:
                self._state["TP"] = (a * 100.0) / 255.0
            elif pid == 0x04:
                self._state["LOAD_PCT"] = (a * 100.0) / 255.0

    def read_snapshot(self) -> Optional[dict[str, Any]]:
        if not self.connected or self._sock is None:
            return None
        try:
            frame = self._sock.recv(16)
            can_id, _dlc, data = struct.unpack(self.CAN_FRAME_FMT, frame)
            self._decode_frame(can_id & 0x1FFFFFFF, data)
        except socket.timeout:
            pass
        now = time.time()
        raw: dict[str, Any] = dict(self._state)
        raw["timestamp"] = utc_now_iso()
        raw["epoch"] = now
        return self.normalize_snapshot(raw, epoch=now)
