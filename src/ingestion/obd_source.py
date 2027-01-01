"""Strictly read-only, fail-closed ELM327 OBD-II ingestion adapter via python-OBD.

SAFETY ENFORCEMENT (fail-closed):
  - Explicitly allow-lists permitted command names AND modes (01, 02, 03, 07, 09).
  - Rejects unknown commands, missing modes, arbitrary AT commands, Mode 04 (CLEAR_DTC),
    Mode 05/06/08/0A, UDS write/security/routine commands, and actuator tests.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Optional

from src.ingestion.adapter import (
    ALLOWED_OBD_MODES,
    FORBIDDEN_OBD_COMMAND_KEYWORDS,
    IngestionAdapter,
    is_obd_mode_allowed,
)
from src.storage.db import utc_now_iso

logger = logging.getLogger(__name__)

# Explicit fail-closed allow-list: ONLY these exact (command_name -> required SAE J1979 mode) are permitted.
PERMITTED_OBD_COMMANDS: dict[str, int] = {
    # Mode 01 — Current diagnostic telemetry reads
    "RPM": 0x01,
    "SPEED": 0x01,
    "COOLANT_TEMP": 0x01,
    "MAF": 0x01,
    "INTAKE_PRESSURE": 0x01,
    "INTAKE_TEMP": 0x01,
    "SHORT_FUEL_TRIM_1": 0x01,
    "LONG_FUEL_TRIM_1": 0x01,
    "O2_B1S1": 0x01,
    "THROTTLE_POS": 0x01,
    "ENGINE_LOAD": 0x01,
    "CONTROL_MODULE_VOLTAGE": 0x01,
    "FUEL_RATE": 0x01,
    "FUEL_RAIL_PRESSURE_DIRECT": 0x01,
    # Mode 02 — Freeze frame reads
    "FREEZE_DTC": 0x02,
    # Mode 03 — Stored DTC reads
    "GET_DTC": 0x03,
    # Mode 07 — Pending DTC reads
    "GET_CURRENT_DTC": 0x07,
    # Mode 09 — Vehicle identification reads
    "VIN": 0x09,
    "CALIBRATION_ID": 0x09,
}


def validate_obd_mode(mode: int) -> None:
    """Fail-closed mode validator: raise PermissionError unless mode is in {01, 02, 03, 07, 09}."""
    if not isinstance(mode, int) or isinstance(mode, bool) or not is_obd_mode_allowed(mode):
        raise PermissionError(
            f"OBD-II mode {mode!r} is forbidden. AutoSage is strictly read-only "
            f"(allowed modes: {sorted(f'0x{m:02X}' for m in ALLOWED_OBD_MODES)})."
        )


def validate_obd_command(cmd_name: str, mode: Optional[int] = None) -> int:
    """
    Fail-closed validator for OBD command name AND mode.
    Rejects unknown commands, arbitrary AT strings, write keywords, and mode mismatches.
    Returns the verified integer mode.
    """
    if not isinstance(cmd_name, str) or not cmd_name.strip():
        raise PermissionError("Empty or invalid OBD command rejected (fail-closed).")
    name_upper = cmd_name.upper().strip()
    if name_upper.startswith("AT"):
        raise PermissionError(f"Arbitrary AT command '{cmd_name}' is forbidden in read-only mode.")
    for kw in FORBIDDEN_OBD_COMMAND_KEYWORDS:
        if kw in name_upper:
            raise PermissionError(f"OBD-II command '{cmd_name}' rejected by read-only safety guard.")
    if name_upper not in PERMITTED_OBD_COMMANDS:
        raise PermissionError(
            f"Unknown or unapproved OBD-II command '{cmd_name}' rejected (fail-closed allow-list)."
        )
    expected_mode = PERMITTED_OBD_COMMANDS[name_upper]
    validate_obd_mode(expected_mode)
    if mode is not None:
        validate_obd_mode(mode)
        if int(mode) != expected_mode:
            raise PermissionError(
                f"Mode mismatch for '{cmd_name}': requested 0x{int(mode):02X}, expected 0x{expected_mode:02X}."
            )
    return expected_mode


class OBDSource(IngestionAdapter):
    """Strictly read-only, fail-closed ELM327 OBD-II adapter (Modes 01, 02, 03, 07, 09 only)."""

    read_only: bool = True

    def __init__(
        self,
        portstr: Optional[str] = None,
        baudrate: Optional[int] = None,
        thresholds_path: str | Path = "config/pid_thresholds.yaml",
        powertrain_type: str = "ICE",
    ) -> None:
        super().__init__(thresholds_path=thresholds_path, powertrain_type=powertrain_type)
        self.portstr = portstr
        self.baudrate = baudrate
        self._conn = None
        self._obd_mod = None

    def connect(self) -> bool:
        try:
            import obd  # type: ignore

            self._obd_mod = obd
            self._conn = obd.OBD(portstr=self.portstr, baudrate=self.baudrate, fast=False)
            self.connected = bool(self._conn.is_connected())
            if not self.connected:
                logger.warning("ELM327 adapter not detected on port=%s", self.portstr)
            return self.connected
        except Exception as exc:
            logger.error("Failed to initialize python-OBD: %s", exc)
            self.connected = False
            return False

    def disconnect(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None
        self.connected = False

    def _query_verified_command(self, cmd_name: str, mode: Optional[int] = None) -> Any:
        """Single fail-closed gateway for ALL OBD queries."""
        expected_mode = validate_obd_command(cmd_name, mode=mode)
        if not self._conn or not self._obd_mod:
            raise RuntimeError("OBD adapter is not connected.")
        cmd = getattr(self._obd_mod.commands, cmd_name.upper().strip(), None)
        if cmd is None:
            raise PermissionError(f"OBD command object '{cmd_name}' unavailable or unverified.")
        cmd_mode = getattr(cmd, "mode", None)
        if not isinstance(cmd_mode, int):
            raise PermissionError(f"OBD command '{cmd_name}' lacks verifiable integer mode (fail-closed).")
        validate_obd_mode(cmd_mode)
        if cmd_mode != expected_mode:
            raise PermissionError(
                f"Actual command mode 0x{cmd_mode:02X} does not match expected 0x{expected_mode:02X} for '{cmd_name}'."
            )
        if not self._conn.supports(cmd):
            return None
        return self._conn.query(cmd)

    def execute_command(self, cmd_name: str, mode: Optional[int] = None) -> Any:
        return self._query_verified_command(cmd_name, mode=mode)

    def clear_dtcs(self) -> None:
        raise PermissionError("Clearing DTCs (Mode 04) is strictly prohibited in AutoSage.")

    def _query_pid(self, cmd_name: str) -> Optional[float]:
        resp = self._query_verified_command(cmd_name, mode=0x01)
        if resp is None or resp.is_null():
            return None
        val = resp.value
        if hasattr(val, "magnitude"):
            return float(val.magnitude)
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    def read_snapshot(self) -> Optional[dict[str, Any]]:
        if not self.connected or self._conn is None:
            return None

        cmd_map = {
            "RPM": "RPM",
            "SPEED": "SPEED",
            "ECT": "COOLANT_TEMP",
            "MAF": "MAF",
            "MAP": "INTAKE_PRESSURE",
            "IAT": "INTAKE_TEMP",
            "SHRTFT1": "SHORT_FUEL_TRIM_1",
            "LONGFT1": "LONG_FUEL_TRIM_1",
            "O2_B1S1": "O2_B1S1",
            "TP": "THROTTLE_POS",
            "LOAD_PCT": "ENGINE_LOAD",
            "VPWR": "CONTROL_MODULE_VOLTAGE",
            "FUEL_RATE": "FUEL_RATE",
            "FRP": "FUEL_RAIL_PRESSURE_DIRECT",
        }
        now = time.time()
        raw: dict[str, Any] = {"timestamp": utc_now_iso(), "epoch": now}
        got_any = False
        for unified_pid, obd_cmd in cmd_map.items():
            try:
                val = self._query_pid(obd_cmd)
            except Exception as exc:
                logger.warning("OBD read error for %s: %s", obd_cmd, exc)
                val = None
            raw[unified_pid] = val
            if val is not None:
                got_any = True
        if got_any:
            return self.normalize_snapshot(
                raw,
                epoch=now,
                update_freshness=True,
                data_stale=False,
                connection_state="CONNECTED_FRESH",
            )
        return self.normalize_snapshot(
            raw,
            epoch=now,
            update_freshness=False,
            data_stale=True,
            connection_state="CONNECTED_STALE",
        )

    def read_dtcs_result(self) -> dict[str, Any]:
        """Read stored DTCs (Mode 03) and pending DTCs (Mode 07), preserving read status."""
        if not self.connected or not self._conn or not self._obd_mod:
            return {"status": "unavailable", "dtcs": [], "error": "OBD adapter not connected"}
        dtcs: list[dict[str, Any]] = []
        any_ok = False
        errors: list[str] = []
        for cmd_name, mode, status in (("GET_DTC", 0x03, "ACTIVE"), ("GET_CURRENT_DTC", 0x07, "PENDING")):
            try:
                resp = self._query_verified_command(cmd_name, mode=mode)
            except Exception as exc:
                errors.append(f"{cmd_name}: {exc}")
                continue
            if resp is None or resp.is_null():
                continue
            any_ok = True
            for item in resp.value or []:
                code = item[0] if isinstance(item, (tuple, list)) else str(item)
                dtcs.append({"code": str(code).upper(), "status": status})
        if errors and not any_ok:
            return {"status": "error", "dtcs": [], "error": "; ".join(errors)}
        if not any_ok:
            return {"status": "unavailable", "dtcs": [], "error": "ECU returned no supported DTC response"}
        return {"status": "ok", "dtcs": dtcs, "error": "; ".join(errors) if errors else None}

    def read_dtcs(self) -> list[dict[str, Any]]:
        """Read stored DTCs (Mode 03) and pending DTCs (Mode 07) through fail-closed gateway."""
        return list(self.read_dtcs_result()["dtcs"])
