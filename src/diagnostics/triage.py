"""Aviation-style Minor (Amber) vs Major (Red) severity triage classifier."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from src.ingestion.adapter import load_pid_thresholds


class _DetectionLike(Protocol):
    is_anomaly: bool
    detector: str
    anomaly_score: float


@dataclass
class TriageResult:
    severity: str       # NORMAL | LIMITED | INSUFFICIENT | MINOR | MAJOR
    pill_color: str     # green | slate | amber | red
    summary: str
    voice_alert: bool
    reasons: list[str]
    display_status: str = "No anomaly detected in available readings"
    sensors_present: int = 0
    sensors_expected: int = 0
    missing_core_sensors: list[str] | None = None


CORE_DIAGNOSTIC_SENSORS: tuple[str, ...] = (
    "RPM", "SPEED", "ECT", "IAT", "MAP", "MAF", "LOAD_PCT", "VPWR", "SHRTFT1", "LONGFT1",
)


class SeverityTriage:
    """
    Classifies vehicle state using aviation-inspired Minor (Amber) vs Major (Red) triage:
      - NORMAL (Green): Nominal telemetry and no active faults.
      - MINOR (Amber): Log silently, safe to postpone, update dashboard pill.
      - MAJOR (Red): Critical safety/damage risk (e.g. ECT > 110C, critical voltage,
        extreme fuel trims, major DTC, or severe anomaly score). Triggers proactive TTS alert.
    """

    def __init__(self, thresholds_path: str | Path = "config/pid_thresholds.yaml") -> None:
        self.thresholds = load_pid_thresholds(thresholds_path)

    def classify(
        self,
        snapshot: dict[str, Any],
        detection: _DetectionLike,
        active_dtcs: list[dict[str, Any]] | None = None,
        top_pids: list[dict[str, Any]] | None = None,
        *,
        data_stale: bool = False,
        connection_state: str | None = None,
    ) -> TriageResult:
        triage_cfg = self.thresholds.get("triage", {})
        major_cfg = triage_cfg.get("major_triggers", {})
        minor_cfg = triage_cfg.get("minor_triggers", {})

        is_stale = bool(data_stale or snapshot.get("data_stale"))
        conn = connection_state or snapshot.get("connection_state")

        major_reasons: list[str] = []
        minor_reasons: list[str] = []

        # Do not evaluate expired/stale sensor values as current evidence
        if not is_stale and conn != "DISCONNECTED":
            ect = snapshot.get("ECT")
            if ect is not None:
                ect_f = float(ect)
                if ect_f > float(major_cfg.get("ect_overheat_c", 110.0)):
                    major_reasons.append(f"Critical coolant overheat: ECT {ect_f:.1f}°C (>110°C)")
                elif ect_f > float(minor_cfg.get("ect_elevated_c", 105.0)):
                    minor_reasons.append(f"Elevated coolant temperature: ECT {ect_f:.1f}°C")

            vpwr = snapshot.get("VPWR")
            if vpwr is not None:
                v_f = float(vpwr)
                if v_f < float(major_cfg.get("voltage_critical_low", 11.2)):
                    major_reasons.append(f"Critical low voltage: VPWR {v_f:.2f}V (<11.2V)")
                elif v_f > float(major_cfg.get("voltage_critical_high", 15.6)):
                    major_reasons.append(f"Critical overvoltage: VPWR {v_f:.2f}V (>15.6V)")
                elif v_f < float(minor_cfg.get("voltage_low", 11.8)):
                    minor_reasons.append(f"Low battery voltage: VPWR {v_f:.2f}V")

            for trim_pid in ("SHRTFT1", "LONGFT1"):
                val = snapshot.get(trim_pid)
                if val is not None:
                    abs_t = abs(float(val))
                    if abs_t >= float(major_cfg.get("fuel_trim_critical_abs", 25.0)):
                        major_reasons.append(f"Extreme fuel trim {trim_pid}: {float(val):+.1f}%")
                    elif abs_t >= float(minor_cfg.get("fuel_trim_elevated_abs", 15.0)):
                        minor_reasons.append(f"Elevated fuel trim {trim_pid}: {float(val):+.1f}%")

        for dtc in active_dtcs or []:
            sev = str(dtc.get("severity", "MINOR")).upper()
            code = dtc.get("code", "UNKNOWN")
            if sev == "MAJOR":
                major_reasons.append(f"Major DTC {code}: {dtc.get('meaning', '')}".strip())
            else:
                minor_reasons.append(f"DTC {code}: {dtc.get('meaning', '')}".strip())

        if detection.is_anomaly and not is_stale and conn != "DISCONNECTED":
            top_str = ", ".join(p["pid"] for p in (top_pids or [])[:3])
            score = detection.anomaly_score
            if score >= float(major_cfg.get("severe_anomaly_score", 0.85)):
                major_reasons.append(
                    f"Severe {detection.detector} anomaly (score={score:.2f}"
                    + (f", drivers: {top_str})" if top_str else ")")
                )
            else:
                minor_reasons.append(
                    f"{detection.detector} anomaly (score={score:.2f}"
                    + (f", drivers: {top_str})" if top_str else ")")
                )

        present_core = [p for p in CORE_DIAGNOSTIC_SENSORS if snapshot.get(p) is not None]
        missing_core = [p for p in CORE_DIAGNOSTIC_SENSORS if snapshot.get(p) is None]
        n_present = len(present_core)
        n_expected = len(CORE_DIAGNOSTIC_SENSORS)

        if major_reasons:
            return TriageResult(
                severity="MAJOR",
                pill_color="red",
                summary=major_reasons[0],
                voice_alert=True,
                reasons=major_reasons + minor_reasons,
                display_status="Anomaly detected — review critical warning",
                sensors_present=n_present,
                sensors_expected=n_expected,
                missing_core_sensors=missing_core,
            )

        if minor_reasons:
            return TriageResult(
                severity="MINOR",
                pill_color="amber",
                summary=minor_reasons[0],
                voice_alert=False,
                reasons=minor_reasons,
                display_status="Anomaly detected in available readings",
                sensors_present=n_present,
                sensors_expected=n_expected,
                missing_core_sensors=missing_core,
            )

        if conn == "DISCONNECTED":
            return TriageResult(
                severity="DISCONNECTED",
                pill_color="slate",
                summary="Source disconnected — no live telemetry available",
                voice_alert=False,
                reasons=[],
                display_status="Disconnected",
                sensors_present=0,
                sensors_expected=n_expected,
                missing_core_sensors=list(CORE_DIAGNOSTIC_SENSORS),
            )

        if is_stale:
            return TriageResult(
                severity="STALE",
                pill_color="slate",
                summary="Telemetry is stale — expired readings are excluded from current evidence",
                voice_alert=False,
                reasons=[],
                display_status="Connected — stale telemetry",
                sensors_present=n_present,
                sensors_expected=n_expected,
                missing_core_sensors=missing_core,
            )

        if n_present < 2:
            return TriageResult(
                severity="INSUFFICIENT",
                pill_color="slate",
                summary=f"Insufficient data ({n_present}/{n_expected} core sensors available) — diagnostic evidence unavailable",
                voice_alert=False,
                reasons=[],
                display_status="Insufficient data",
                sensors_present=n_present,
                sensors_expected=n_expected,
                missing_core_sensors=missing_core,
            )

        # Do NOT display green NORMAL when critical core sensors (e.g. ECT, VPWR) are absent
        if missing_core:
            missing_preview = ", ".join(missing_core[:4]) + ("..." if len(missing_core) > 4 else "")
            return TriageResult(
                severity="LIMITED",
                pill_color="slate",
                summary=f"No anomaly detected in available readings ({n_present}/{n_expected} core sensors; missing: {missing_preview})",
                voice_alert=False,
                reasons=[],
                display_status="Limited telemetry — no anomaly in available readings",
                sensors_present=n_present,
                sensors_expected=n_expected,
                missing_core_sensors=missing_core,
            )

        return TriageResult(
            severity="NORMAL",
            pill_color="green",
            summary=f"No anomaly detected in available readings ({n_present}/{n_expected} core sensors present)",
            voice_alert=False,
            reasons=[],
            display_status="No anomaly detected in available readings",
            sensors_present=n_present,
            sensors_expected=n_expected,
            missing_core_sensors=[],
        )
