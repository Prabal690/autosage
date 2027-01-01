"""1 Hz CSV Replay Source with Gaussian Perturbation and Lorenz Attractor Live Fault Injector."""

from __future__ import annotations

import csv
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import numpy as np

from src.ingestion.adapter import IngestionAdapter, clamp_pid
from src.storage.db import UNIFIED_PIDS, utc_now_iso

FAULT_TARGETS: dict[str, tuple[str, ...]] = {
    "coolant": ("ECT",),
    "fuel": ("MAP", "IAT", "MAF", "FRP"),
    "throttle": ("LOAD_PCT", "RPM", "TP"),
    "voltage": ("VPWR",),
}


@dataclass
class ActiveFault:
    fault_type: str
    intensity: float = 1.5  # d_a in {0.5, 1.5, 3.0}
    remaining_ticks: int = 30
    lorenz_state: tuple[float, float, float] = (1.0, 1.0, 1.0)
    target_pids: tuple[str, ...] = ()


class ReplaySource(IngestionAdapter):
    """
    Replays an OBD-II CSV log at 1 Hz (or simulated 1s step increments)
    and supports real-time synthetic fault injection for demo & testing.
    """

    def __init__(
        self,
        csv_path: str | Path | None = None,
        thresholds_path: str | Path = "config/pid_thresholds.yaml",
        seed: Optional[int] = None,
        simulated_clock: bool = True,
    ) -> None:
        super().__init__(thresholds_path=thresholds_path)
        if csv_path is None:
            ved_sample = Path("data/runtime/replay_ved_apache2.csv")
            real_sample = Path("data/real_replay_sample.csv")
            if ved_sample.exists():
                self.csv_path = ved_sample
            elif real_sample.exists():
                self.csv_path = real_sample
            else:
                self.csv_path = Path("data/sample_replay.csv")
        else:
            self.csv_path = Path(csv_path)
        self.rng = np.random.default_rng(seed)
        self.simulated_clock = simulated_clock
        self._rows: list[dict[str, Any]] = []
        self._cursor = 0
        self._sim_epoch = time.time()
        self._active_fault: Optional[ActiveFault] = None
        self._synthetic_dtcs: list[dict[str, Any]] = []

    def connect(self) -> bool:
        if not self.csv_path.exists():
            raise FileNotFoundError(f"Replay CSV not found: {self.csv_path}")
        with self.csv_path.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            self._rows = []
            for row in reader:
                parsed: dict[str, Any] = {}
                for pid in UNIFIED_PIDS:
                    raw_val = row.get(pid)
                    if raw_val not in (None, ""):
                        parsed[pid] = float(raw_val)
                self._rows.append(parsed)
        if not self._rows:
            raise ValueError(f"Replay CSV is empty: {self.csv_path}")
        self._cursor = 0
        self._sim_epoch = time.time()
        self.connected = True
        return True

    def disconnect(self) -> None:
        self.connected = False

    def reset_session_state(self) -> None:
        super().reset_session_state()
        self._active_fault = None
        self._synthetic_dtcs = []
        self._cursor = 0
        self._sim_epoch = time.time()

    def inject_fault(
        self,
        fault_type: str,
        intensity: float = 1.5,
        duration_ticks: int = 30,
    ) -> dict[str, Any]:
        """
        Trigger synthetic fault injection into the live replay stream.

        Args:
            fault_type: 'coolant' | 'fuel' | 'throttle' | 'lorenz' | 'voltage' | 'clear'
            intensity: finite float in [0.1, 5.0]
            duration_ticks: integer in [1, 600]
        """
        ft = str(fault_type).lower().strip()
        if ft in {"clear", "none", "reset"}:
            self._active_fault = None
            self._synthetic_dtcs = []
            return {"status": "cleared", "active_fault": None}

        if isinstance(intensity, bool) or not isinstance(intensity, (int, float)) or not math.isfinite(float(intensity)):
            raise ValueError("intensity must be a finite number between 0.1 and 5.0.")
        d_a = float(intensity)
        if not (0.1 <= d_a <= 5.0):
            raise ValueError(f"intensity={d_a} out of allowed range [0.1, 5.0].")

        if isinstance(duration_ticks, bool) or not isinstance(duration_ticks, int):
            raise ValueError("duration_ticks must be an integer between 1 and 600.")
        if not (1 <= duration_ticks <= 600):
            raise ValueError(f"duration_ticks={duration_ticks} out of allowed range [1, 600].")

        if ft == "lorenz":
            random_targets = tuple(
                self.rng.choice(["RPM", "SPEED", "MAF", "MAP", "LOAD_PCT", "TP"], size=3, replace=False).tolist()
            )
            self._active_fault = ActiveFault(
                fault_type="lorenz",
                intensity=d_a,
                remaining_ticks=duration_ticks,
                lorenz_state=(1.0, 1.0, 1.0),
                target_pids=random_targets,
            )
            self._synthetic_dtcs = [
                {"code": "P0300", "status": "ACTIVE", "is_simulated": True},
            ]
        elif ft in FAULT_TARGETS:
            self._active_fault = ActiveFault(
                fault_type=ft,
                intensity=d_a,
                remaining_ticks=duration_ticks,
                target_pids=FAULT_TARGETS[ft],
            )
            dtc_map = {
                "coolant": "P0217",
                "fuel": "P0171",
                "throttle": "P0505",
                "voltage": "P0562",
            }
            self._synthetic_dtcs = [{"code": dtc_map[ft], "status": "ACTIVE", "is_simulated": True}]
        else:
            raise ValueError(
                f"Unknown fault_type '{fault_type}'. Expected coolant, fuel, throttle, lorenz, voltage, or clear."
            )

        return {
            "status": "injected",
            "fault_type": self._active_fault.fault_type,
            "intensity": self._active_fault.intensity,
            "duration_ticks": self._active_fault.remaining_ticks,
            "target_pids": list(self._active_fault.target_pids),
        }

    def get_active_fault(self) -> Optional[dict[str, Any]]:
        if not self._active_fault:
            return None
        return {
            "fault_type": self._active_fault.fault_type,
            "intensity": self._active_fault.intensity,
            "remaining_ticks": self._active_fault.remaining_ticks,
            "target_pids": list(self._active_fault.target_pids),
        }

    def _apply_gaussian_perturbation(self, row: dict[str, Any], fault: ActiveFault) -> dict[str, Any]:
        """
        Apply x_anom = x_orig * (1 + N(0, d_a)), clamped to physical bounds.
        For 'coolant', bias upward on overheating ticks if random draw is near zero
        while preserving Gaussian perturbation dynamics; for 'voltage', pull low.
        """
        out = dict(row)
        d_a = fault.intensity
        for pid in fault.target_pids:
            orig = out.get(pid)
            if orig is None:
                continue
            eps = float(self.rng.normal(0.0, d_a))
            # Ensure non-degenerate perturbation on target subsystems
            if fault.fault_type == "coolant" and pid == "ECT":
                # Keep Gaussian scale while ensuring overheat trajectory (>110 C)
                eps = abs(eps) * 0.45 + 0.30
            elif fault.fault_type == "voltage" and pid == "VPWR":
                eps = -(abs(eps) * 0.15 + 0.22)
            elif abs(eps) < 0.15:
                eps = 0.25 if eps >= 0 else -0.25

            perturbed = float(orig) * (1.0 + eps)
            out[pid] = clamp_pid(pid, perturbed, self.thresholds)
        return out

    def _apply_lorenz_perturbation(self, row: dict[str, Any], fault: ActiveFault) -> dict[str, Any]:
        """
        Integrate Lorenz Attractor (sigma=10, beta=2.65, rho=28, dt=0.01)
        and apply chaotic scaling to selected PIDs.
        """
        sigma, beta, rho, dt = 10.0, 2.65, 28.0, 0.01
        x, y, z = fault.lorenz_state
        for _ in range(5):
            dx = sigma * (y - x)
            dy = x * (rho - z) - y
            dz = x * y - beta * z
            x += dx * dt
            y += dy * dt
            z += dz * dt
        fault.lorenz_state = (x, y, z)

        out = dict(row)
        lorenz_vec = [x / 20.0, y / 25.0, (z - 25.0) / 25.0]
        for idx, pid in enumerate(fault.target_pids):
            orig = out.get(pid)
            if orig is None:
                continue
            factor = 1.0 + lorenz_vec[idx % 3] * 0.65
            out[pid] = clamp_pid(pid, float(orig) * factor, self.thresholds)
        return out

    def read_snapshot(self) -> Optional[dict[str, Any]]:
        if not self.connected:
            self.connect()

        base = dict(self._rows[self._cursor % len(self._rows)])
        self._cursor += 1

        if self.simulated_clock:
            epoch = self._sim_epoch
            self._sim_epoch += 1.0
        else:
            epoch = time.time()

        base["timestamp"] = utc_now_iso()
        base["epoch"] = epoch

        tick_synthetic_dtcs: list[dict[str, Any]] = []
        if self._active_fault and self._active_fault.remaining_ticks > 0:
            fault = self._active_fault
            tick_synthetic_dtcs = list(self._synthetic_dtcs)
            if fault.fault_type == "lorenz":
                base = self._apply_lorenz_perturbation(base, fault)
            else:
                base = self._apply_gaussian_perturbation(base, fault)
            base["is_injected"] = True
            base["fault_tag"] = fault.fault_type
            fault.remaining_ticks -= 1
            if fault.remaining_ticks <= 0:
                self._active_fault = None
                self._synthetic_dtcs = []
        else:
            base["is_injected"] = False
            base["fault_tag"] = None
            if self._active_fault is None and self._synthetic_dtcs:
                self._synthetic_dtcs = []

        snap = self.normalize_snapshot(
            base,
            epoch=epoch,
            update_freshness=True,
            data_stale=False,
            connection_state="CONNECTED_FRESH",
        )
        snap["synthetic_dtcs"] = tick_synthetic_dtcs
        return snap

    def read_dtcs(self) -> list[dict[str, Any]]:
        return list(self._synthetic_dtcs)

    def read_dtcs_result(self) -> dict[str, Any]:
        return {"status": "ok", "dtcs": list(self._synthetic_dtcs), "error": None}
