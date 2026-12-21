"""Lean NumPy-only streaming anomaly detector with cold-start awareness, persistence, and hysteresis.

Replaces t-SNE+DBSCAN, RF/SHAP, scikit-learn, and pandas in the embedded runtime.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from src.ingestion.adapter import classify_operating_state, load_pid_thresholds

MONITORED_PIDS: tuple[str, ...] = (
    "ECT",
    "VPWR",
    "SHRTFT1",
    "LONGFT1",
    "MAF",
    "MAP",
    "RPM",
    "LOAD_PCT",
    "IAT",
    "FUEL_RATE",
)


@dataclass
class RollingPIDStats:
    """Bounded-memory online EWMA + Welford variance tracker for one (context, PID) pair."""

    alpha: float = 0.08
    count: int = 0
    ewma: float = 0.0
    mean: float = 0.0
    m2: float = 0.0

    def update(self, x: float) -> None:
        self.count += 1
        if self.count == 1:
            self.ewma = x
            self.mean = x
            self.m2 = 0.0
            return
        self.ewma = self.alpha * x + (1.0 - self.alpha) * self.ewma
        delta = x - self.mean
        self.mean += delta / self.count
        delta2 = x - self.mean
        self.m2 += delta * delta2

    @property
    def std(self) -> float:
        if self.count < 2:
            return 0.0
        return math.sqrt(max(0.0, self.m2 / (self.count - 1)))

    def z_score(self, x: float, min_std: float = 1e-3) -> float:
        if self.count < 8:
            return 0.0
        denom = max(self.std, min_std)
        return (x - self.ewma) / denom


@dataclass
class StreamingDetectionResult:
    is_anomaly: bool
    suppressed: bool
    operating_state: str
    engine_state: str
    detector: str
    anomaly_score: float
    reason: str
    top_pids: list[dict[str, Any]] = field(default_factory=list)
    raw_candidate: bool = False
    cold_start_active: bool = False
    safety_override: bool = False


class RollingAnomalyDetector:
    """
    Pure Python + NumPy streaming anomaly detector:
      - Context-aware cold-start logic: ECT < 70°C during engine warm-up is normal, NOT a fault.
      - Operating-state-specific rolling EWMA + Welford z-score baselines.
      - Persistence + hysteresis for statistical deviations (eliminates single-tick noise bursts).
      - Immediate bypass of persistence for safety-critical thresholds (ECT > 110°C, critical VPWR, extreme fuel trim).
      - SAE J1699 30-second warm-up suppression after engine start.
    """

    def __init__(
        self,
        thresholds_path: str | Path = "config/pid_thresholds.yaml",
        powertrain_type: str = "ICE",
        z_threshold: float = 4.0,
        ewma_alpha: float = 0.08,
        persistence_ticks: int = 3,
        clear_hysteresis_ticks: int = 2,
        cold_start_ect_c: float = 70.0,
        cold_start_max_samples: int = 900,
    ) -> None:
        self.thresholds = load_pid_thresholds(thresholds_path)
        self.powertrain_type = powertrain_type
        self.z_threshold = float(z_threshold)
        self.ewma_alpha = float(ewma_alpha)
        self.persistence_ticks = max(1, int(persistence_ticks))
        self.clear_hysteresis_ticks = max(1, int(clear_hysteresis_ticks))
        self.cold_start_ect_c = float(cold_start_ect_c)
        self.cold_start_max_samples = int(cold_start_max_samples)

        self._stats: dict[tuple[str, str], RollingPIDStats] = {}
        self._warm_ticks: int = 0
        self._has_reached_operating_temp: bool = False
        self._consecutive_anom: int = 0
        self._consecutive_ok: int = 0
        self._alert_latched: bool = False

    def reset_session_state(self) -> None:
        """Reset cold-start and hysteresis state between independent driving sessions."""
        self._warm_ticks = 0
        self._has_reached_operating_temp = False
        self._consecutive_anom = 0
        self._consecutive_ok = 0
        self._alert_latched = False

    def _get_stats(self, context: str, pid: str) -> RollingPIDStats:
        key = (context, pid)
        st = self._stats.get(key)
        if st is None:
            st = RollingPIDStats(alpha=self.ewma_alpha)
            self._stats[key] = st
        return st

    def _min_std_for_pid(self, pid: str) -> float:
        return {
            "RPM": 120.0,
            "MAF": 2.5,
            "LOAD_PCT": 8.0,
            "MAP": 6.0,
            "ECT": 2.5,
            "IAT": 3.0,
            "FUEL_RATE": 0.8,
            "VPWR": 0.25,
            "SHRTFT1": 3.0,
            "LONGFT1": 2.5,
        }.get(pid, 0.5)

    def fit_baseline(self, snapshots: list[dict[str, Any]]) -> None:
        """Warm rolling baselines from normal historical snapshots (never imputes NULLs)."""
        for snap in snapshots:
            ctx = snap.get("operating_state") or classify_operating_state(
                snap.get("RPM"), snap.get("SPEED"), self.powertrain_type
            )
            for pid in MONITORED_PIDS:
                val = snap.get(pid)
                if val is None:
                    continue
                self._get_stats(ctx, pid).update(float(val))

    def _is_safety_critical(self, snap: dict[str, Any]) -> tuple[bool, list[str]]:
        msgs: list[str] = []
        ect = snap.get("ECT")
        if ect is not None and float(ect) > 110.0:
            msgs.append(f"Critical coolant overheat: ECT={float(ect):.1f}°C (>110°C)")
        vpwr = snap.get("VPWR")
        if vpwr is not None:
            vf = float(vpwr)
            if vf < 11.2:
                msgs.append(f"Critical low voltage: VPWR={vf:.2f}V (<11.2V)")
            elif vf > 15.6:
                msgs.append(f"Critical overvoltage: VPWR={vf:.2f}V (>15.6V)")
        for trim_pid in ("SHRTFT1", "LONGFT1"):
            tv = snap.get(trim_pid)
            if tv is not None and abs(float(tv)) >= 25.0:
                msgs.append(f"Extreme fuel trim: {trim_pid}={float(tv):+.1f}%")
        return (len(msgs) > 0, msgs)

    def evaluate(self, snap: dict[str, Any]) -> StreamingDetectionResult:
        engine_state = snap.get("engine_state") or (
            "ENGINE_OFF" if (snap.get("RPM") is not None and float(snap["RPM"]) <= 0.0) else "ENGINE_ON"
        )
        op_state = snap.get("operating_state") or classify_operating_state(
            snap.get("RPM"), snap.get("SPEED"), self.powertrain_type
        )

        if snap.get("suppress_anomalies"):
            return StreamingDetectionResult(
                is_anomaly=False,
                suppressed=True,
                operating_state=op_state,
                engine_state=engine_state,
                detector="WarmupGuard",
                anomaly_score=0.0,
                reason="SAE J1699 30s warm-up guard active",
            )

        # Update cold-start tracking cleanly for ICE engines
        ect_raw = snap.get("ECT")
        engine_off = op_state in {"ICE_STOPPED_OR_KEY_ON", "EV_STOPPED", "HYBRID_ENGINE_STOPPED"}
        if not engine_off:
            self._warm_ticks += 1
            if ect_raw is not None and float(ect_raw) >= self.cold_start_ect_c:
                self._has_reached_operating_temp = True
        cold_start_active = bool(
            not engine_off
            and not self._has_reached_operating_temp
            and ect_raw is not None
            and float(ect_raw) < self.cold_start_ect_c
            and self._warm_ticks <= self.cold_start_max_samples
        )

        safety_hit, safety_msgs = self._is_safety_critical(snap)
        pids_cfg = self.thresholds.get("pids", {})
        contributors: list[dict[str, Any]] = []
        reasons: list[str] = list(safety_msgs)
        max_score = 0.95 if safety_hit else 0.0

        for pid in MONITORED_PIDS:
            raw_val = snap.get(pid)
            if raw_val is None:
                continue
            v = float(raw_val)
            if engine_off and pid in {"ECT", "MAF", "LOAD_PCT", "RPM", "SPEED", "FUEL_RATE"}:
                continue

            meta = pids_cfg.get(pid, {})
            n_min = meta.get("normal_min")
            n_max = meta.get("normal_max")
            thresh_score = 0.0

            # Suppress benign cold-start low-ECT alerts while engine is legitimately warming up
            if pid == "ECT" and n_min is not None and v < float(n_min):
                if cold_start_active:
                    thresh_score = 0.0
                else:
                    # Only treat low ECT after sustained warm-up as a mild thermostat-open indicator
                    span = max(1.0, float(n_max or n_min) - float(n_min))
                    thresh_score = float(np.clip((float(n_min) - v) / span * 0.85, 0.0, 0.70))
                    reasons.append(f"ECT={v:.1f}°C below {n_min}°C after warm-up (possible open thermostat)")
            else:
                if n_min is not None and v < float(n_min):
                    # Normal idle/deceleration MAF can drop slightly below cruise floor; keep gentle
                    scale = 0.6 if pid in {"MAF", "MAP"} else 1.6
                    span = max(1.0, float(n_max or n_min) - float(n_min))
                    thresh_score = float(np.clip((float(n_min) - v) / span * scale, 0.0, 1.0))
                    if thresh_score >= 0.45:
                        reasons.append(f"{pid}={v:.2f} below {n_min}")
                elif n_max is not None and v > float(n_max):
                    span = max(1.0, float(n_max) - float(n_min or 0.0))
                    thresh_score = float(np.clip((v - float(n_max)) / span * 1.6, 0.0, 1.0))
                    if thresh_score >= 0.45:
                        reasons.append(f"{pid}={v:.2f} above {n_max}")

            st = self._get_stats(op_state, pid)
            z = st.z_score(v, min_std=self._min_std_for_pid(pid))
            abs_z = abs(z)
            # Suppress cold-start ECT z-score against warm baseline while climbing normally
            if pid == "ECT" and cold_start_active and v < float(n_max or 103.0):
                z_score_norm = 0.0
            else:
                z_score_norm = float(np.clip((abs_z - 2.5) / 5.0, 0.0, 1.0)) if st.count >= 8 else 0.0

            combined = max(thresh_score, z_score_norm)
            if combined >= 0.30 or (abs_z >= self.z_threshold and not (pid == "ECT" and cold_start_active)):
                direction = "high" if (z > 0 or (n_max is not None and v > float(n_max))) else "low"
                contributors.append(
                    {
                        "pid": pid,
                        "value": round(v, 3),
                        "baseline_ewma": round(st.ewma, 3) if st.count else round(v, 3),
                        "z_score": round(z, 2),
                        "abs_importance": round(combined, 4),
                        "direction": direction,
                    }
                )
            if abs_z >= self.z_threshold and thresh_score < 0.45 and not (pid == "ECT" and cold_start_active):
                reasons.append(f"{pid} z-score={z:+.2f} vs {op_state} baseline")

            if combined > max_score:
                max_score = combined

            # Update baseline only with nominal observations (prevents baseline poisoning)
            if thresh_score < 0.35 and abs_z < self.z_threshold and not (pid == "ECT" and cold_start_active):
                st.update(v)

        contributors.sort(key=lambda item: item["abs_importance"], reverse=True)
        raw_candidate = bool(safety_hit or max_score >= 0.45)

        # Persistence & hysteresis: safety-critical bypasses delay immediately
        if safety_hit:
            self._consecutive_anom = self.persistence_ticks
            self._consecutive_ok = 0
            self._alert_latched = True
            is_anom = True
        elif raw_candidate:
            self._consecutive_anom += 1
            self._consecutive_ok = 0
            if self._consecutive_anom >= self.persistence_ticks:
                self._alert_latched = True
            is_anom = self._alert_latched
        else:
            self._consecutive_anom = 0
            self._consecutive_ok += 1
            if self._consecutive_ok >= self.clear_hysteresis_ticks:
                self._alert_latched = False
            is_anom = self._alert_latched

        if safety_msgs:
            reason = "; ".join(reasons[:3])
        elif is_anom:
            reason = "; ".join(reasons[:3]) if reasons else "Sustained deviation vs rolling baseline"
        elif cold_start_active:
            reason = f"Cold-start warm-up active (ECT={float(ect_raw):.1f}°C < {self.cold_start_ect_c:.0f}°C)"
        else:
            reason = "Rolling EWMA/z-score nominal"

        return StreamingDetectionResult(
            is_anomaly=is_anom,
            suppressed=False,
            operating_state=op_state,
            engine_state=engine_state,
            detector="RollingEWMA+ZScore",
            anomaly_score=round(max_score, 4),
            reason=reason,
            top_pids=contributors[:5],
            raw_candidate=raw_candidate,
            cold_start_active=cold_start_active,
            safety_override=safety_hit,
        )
