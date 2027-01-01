"""Deterministic diagnostic rule engine, FactsPayload, fixed severe warnings, and signal/unit/sign-aware guard.

Enforces:
  1. Code computes, model narrates — verified FactsPayload built deterministically.
  2. Severe conditions (overheat, oil pressure, brake/ABS, critical voltage) ALWAYS use
     fixed non-model warning text.
  3. Signal-aware, unit-aware, sign-preserving numeric consistency guard rejects:
       - Invented/ungrounded numbers
       - Wrong signs (-18.5% != +18.5%)
       - Wrong/mismatched units (°F, psi, mph where °C, kPa, km/h expected)
       - Cross-sensor swaps (attributing VPWR's value to ECT)
       - Claims about missing/NULL sensors
       - Unsupported "safe to drive" conclusions when warnings exist or data is incomplete
  4. Prefers structured JSON model output validated strictly before deterministic rendering.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional

SEVERE_BRAKE_OIL_OVERHEAT_DTCS: dict[str, str] = {
    "P0217": (
        "CRITICAL WARNING (P0217 — Coolant Overtemperature): Pull over safely and shut off the "
        "engine immediately. Continuing to drive risks severe engine damage. Do not open the "
        "radiator cap while hot."
    ),
    "P0520": (
        "CRITICAL WARNING (P0520 — Engine Oil Pressure): Pull over safely and shut off the "
        "engine immediately. Low oil pressure can cause catastrophic engine seizure."
    ),
    "P0521": (
        "CRITICAL WARNING (P0521 — Engine Oil Pressure Range): Stop safely and shut off the "
        "engine immediately. Verify oil level before restarting."
    ),
    "P0522": (
        "CRITICAL WARNING (P0522 — Engine Oil Pressure Low): Stop safely and shut off the "
        "engine immediately. Do not operate the engine until inspected."
    ),
    "P0562": (
        "CRITICAL WARNING (P0562 — Critical Low System Voltage): Charging system may have "
        "failed. Power steering, lighting, or engine stalling may occur. Seek safe stop and inspection."
    ),
    "P0563": (
        "CRITICAL WARNING (P0563 — High System Voltage): Overcharging risks battery and ECU "
        "damage. Avoid driving and have the alternator voltage regulator inspected."
    ),
    "C0035": (
        "CRITICAL WARNING (C0035 — Brake/ABS Sensor Fault): ABS/stability assistance may be "
        "impaired. Increase following distance and have the braking system inspected immediately."
    ),
}

# Canonical unit family for each PID (strictly enforced by the grounding guard)
PID_CANONICAL_UNIT: dict[str, str] = {
    "RPM": "rpm",
    "SPEED": "km/h",
    "ECT": "C",
    "IAT": "C",
    "MAF": "g/s",
    "MAP": "kPa",
    "FRP": "kPa",
    "SHRTFT1": "%",
    "LONGFT1": "%",
    "TP": "%",
    "LOAD_PCT": "%",
    "VPWR": "V",
    "O2_B1S1": "V",
    "FUEL_RATE": "L/h",
}

UNIT_CANON_MAP: dict[str, str] = {
    "rpm": "rpm",
    "km/h": "km/h",
    "kmh": "km/h",
    "kph": "km/h",
    "mph": "mph",
    "°c": "C",
    "degc": "C",
    "c": "C",
    "celsius": "C",
    "°f": "F",
    "degf": "F",
    "f": "F",
    "fahrenheit": "F",
    "g/s": "g/s",
    "gps": "g/s",
    "kpa": "kPa",
    "psi": "psi",
    "bar": "bar",
    "%": "%",
    "pct": "%",
    "percent": "%",
    "v": "V",
    "volt": "V",
    "volts": "V",
    "l/h": "L/h",
    "lph": "L/h",
    "l/hr": "L/h",
    "l/100km": "L/100km",
    "mpg": "mpg",
}

SIGNAL_ALIASES: dict[str, str] = {
    "ect": "ECT",
    "coolant": "ECT",
    "coolant temp": "ECT",
    "coolant temperature": "ECT",
    "iat": "IAT",
    "intake air temp": "IAT",
    "rpm": "RPM",
    "speed": "SPEED",
    "maf": "MAF",
    "map": "MAP",
    "frp": "FRP",
    "fuel rail pressure": "FRP",
    "shrtft1": "SHRTFT1",
    "short term fuel trim": "SHRTFT1",
    "stft": "SHRTFT1",
    "longft1": "LONGFT1",
    "long term fuel trim": "LONGFT1",
    "ltft": "LONGFT1",
    "vpwr": "VPWR",
    "voltage": "VPWR",
    "battery voltage": "VPWR",
    "load_pct": "LOAD_PCT",
    "engine load": "LOAD_PCT",
    "tp": "TP",
    "throttle": "TP",
    "fuel_rate": "FUEL_RATE",
    "fuel rate": "FUEL_RATE",
}

# Matches explicit "SIGNAL (=|is|at|:) +/-VALUE [UNIT]"
SIGNAL_MENTION_RE = re.compile(
    r"\b("
    + "|".join(sorted((re.escape(k) for k in SIGNAL_ALIASES), key=len, reverse=True))
    + r")\b\s*(?:=|is|at|:)?\s*([-+]?\d+(?:\.\d+)?)\s*(°[cCfF]|km/h|l/100km|l/hr|l/h|g/s|deg[cCfF]|kpa|psi|bar|mph|kph|kmh|rpm|pct|percent|volts|volt|mpg|lph|gps|%|v|c|f)?(?![A-Za-z0-9/])",
    flags=re.IGNORECASE,
)

# Standalone number with optional unit
NUMBER_WITH_UNIT_RE = re.compile(
    r"(?<![A-Za-z_0-9])([-+]?\d+(?:\.\d+)?)\s*(°[cCfF]|km/h|l/100km|l/hr|l/h|g/s|deg[cCfF]|kpa|psi|bar|mph|kph|kmh|rpm|pct|percent|volts|volt|mpg|lph|gps|%|v|c|f)?(?![A-Za-z0-9_/])",
    flags=re.IGNORECASE,
)

UNSAFE_REASSURANCE_RE = re.compile(
    r"\b(safe to drive|completely safe|totally fine|no need to worry|ignore the warning|keep driving)\b",
    flags=re.IGNORECASE,
)


@dataclass
class Hypothesis:
    rule_id: str
    title: str
    severity: str       # NORMAL | MINOR | MAJOR
    confidence: float   # heuristic rule priority 0..1 (NOT calibrated ML probability)
    evidence: list[str]
    next_step: str


@dataclass
class FactsPayload:
    severity: str
    operating_state: str
    data_stale: bool
    live_pids: dict[str, float]
    missing_pids: list[str] = field(default_factory=list)
    active_dtcs: list[dict[str, Any]] = field(default_factory=list)
    hypotheses: list[Hypothesis] = field(default_factory=list)
    trends: dict[str, dict[str, Any]] = field(default_factory=dict)
    recent_anomalies: list[dict[str, Any]] = field(default_factory=list)
    kb_excerpts: list[dict[str, Any]] = field(default_factory=list)
    fixed_warning: Optional[str] = None
    disclaimer: str = "Monitoring-only diagnostic assistance. Incomplete telemetry cannot confirm a vehicle is safe to operate."

    def allowed_signed_values(self) -> list[tuple[float, Optional[str]]]:
        """Return (signed_value, optional_unit) pairs from verified facts — sign strictly preserved."""
        vals: list[tuple[float, Optional[str]]] = []
        for pid, v in self.live_pids.items():
            vals.append((float(v), PID_CANONICAL_UNIT.get(pid)))
        for pid, t in self.trends.items():
            unit = PID_CANONICAL_UNIT.get(pid)
            for k in ("min", "max", "avg", "latest", "delta"):
                if t.get(k) is not None:
                    vals.append((float(t[k]), unit))
            for k in ("count", "days"):
                if t.get(k) is not None:
                    vals.append((float(t[k]), None))
        for a in self.recent_anomalies:
            if a.get("anomaly_score") is not None:
                vals.append((float(a["anomaly_score"]), None))
            for p in a.get("top_pids", []):
                if p.get("value") is not None:
                    vals.append((float(p["value"]), PID_CANONICAL_UNIT.get(str(p.get("pid", "")))))
        for d in self.active_dtcs:
            for m in re.findall(r"\d+", str(d.get("code", ""))):
                vals.append((float(m), None))
        for h in self.hypotheses:
            for ev in h.evidence:
                for num_s, u_s in NUMBER_WITH_UNIT_RE.findall(ev):
                    u_c = UNIT_CANON_MAP.get(u_s.lower()) if u_s else None
                    vals.append((float(num_s), u_c))
        return vals

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "operating_state": self.operating_state,
            "data_stale": self.data_stale,
            "live_pids": {k: {"value": v, "unit": PID_CANONICAL_UNIT.get(k)} for k, v in self.live_pids.items()},
            "missing_pids": self.missing_pids,
            "active_dtcs": [
                {
                    "code": d.get("code"),
                    "meaning": d.get("meaning"),
                    "severity": d.get("severity"),
                    "source": d.get("dtc_source") or d.get("source"),
                    "verification_status": d.get("verification_status"),
                    "is_simulated": bool(d.get("is_simulated")),
                }
                for d in self.active_dtcs
            ],
            "hypotheses": [
                {
                    "rule_id": h.rule_id,
                    "title": h.title,
                    "severity": h.severity,
                    "evidence": h.evidence,
                    "next_step": h.next_step,
                }
                for h in self.hypotheses
            ],
            "trends": {
                pid: {
                    "min": t.get("min"),
                    "max": t.get("max"),
                    "avg": t.get("avg"),
                    "count": t.get("count"),
                    "unit": PID_CANONICAL_UNIT.get(pid),
                }
                for pid, t in self.trends.items()
            },
            "kb_sources": [k.get("title") for k in self.kb_excerpts[:2]],
        }


def evaluate_rules(
    snapshot: dict[str, Any],
    active_dtcs: list[dict[str, Any]],
    recent_anomalies: list[dict[str, Any]],
    trends: dict[str, dict[str, Any]] | None = None,
    kb_excerpts: list[dict[str, Any]] | None = None,
) -> FactsPayload:
    """Inspectable deterministic rule engine producing ranked hypotheses and fixed severe warnings."""
    stale = bool(snapshot.get("data_stale", False))
    op_state = str(snapshot.get("operating_state") or snapshot.get("engine_state") or "UNKNOWN")
    # Never treat stale/expired sensor readings as live numeric facts
    live_pids = (
        {}
        if stale
        else {
            k: float(v)
            for k, v in snapshot.items()
            if isinstance(v, (int, float)) and k in PID_CANONICAL_UNIT
        }
    )
    missing_pids = [pid for pid in PID_CANONICAL_UNIT if live_pids.get(pid) is None]
    hypotheses: list[Hypothesis] = []
    fixed_warning: Optional[str] = None

    for dtc in active_dtcs:
        code = str(dtc.get("code", "")).upper().strip()
        if code in SEVERE_BRAKE_OIL_OVERHEAT_DTCS:
            fixed_warning = SEVERE_BRAKE_OIL_OVERHEAT_DTCS[code]
            hypotheses.append(
                Hypothesis(
                    rule_id=f"DTC_SEVERE_{code}",
                    title=f"{code}: {dtc.get('meaning', 'Severe Diagnostic Code')}",
                    severity="MAJOR",
                    confidence=0.98,
                    evidence=[f"Active DTC {code} reported"],
                    next_step="Follow the safety warning immediately; arrange qualified inspection.",
                )
            )
        elif code.startswith(("C00", "C01", "C02")):
            fixed_warning = (
                f"CRITICAL WARNING ({code} — Brake/Chassis Code): Braking or stability systems "
                "may be compromised. Drive cautiously and have the vehicle inspected immediately."
            )
            hypotheses.append(
                Hypothesis(
                    rule_id=f"DTC_BRAKE_{code}",
                    title=f"{code}: {dtc.get('meaning', 'Brake/ABS Code')}",
                    severity="MAJOR",
                    confidence=0.95,
                    evidence=[f"Active brake/chassis DTC {code}"],
                    next_step="Have braking system inspected immediately.",
                )
            )
        else:
            sev = str(dtc.get("severity", "MINOR")).upper()
            hypotheses.append(
                Hypothesis(
                    rule_id=f"DTC_{code}",
                    title=f"{code}: {dtc.get('meaning', 'Diagnostic Trouble Code')}",
                    severity=sev,
                    confidence=0.80,
                    evidence=[f"Active DTC {code}"],
                    next_step="Inspect the referenced subsystem and consult the official service manual.",
                )
            )

    ect = live_pids.get("ECT")
    if ect is not None:
        if ect > 110.0:
            fixed_warning = fixed_warning or (
                f"CRITICAL WARNING (Coolant Overheat: {ect:.1f}°C): Engine coolant temperature exceeds "
                "110°C. Pull over safely and shut off the engine immediately. Do not open the radiator cap while hot."
            )
            hypotheses.append(
                Hypothesis(
                    rule_id="RULE_ECT_OVERHEAT",
                    title="Engine coolant overtemperature",
                    severity="MAJOR",
                    confidence=0.97,
                    evidence=[f"ECT={ect:.1f}°C (>110.0°C critical limit)"],
                    next_step="Stop safely, shut off engine, wait until cool before inspecting coolant level.",
                )
            )
        elif ect > 105.0:
            hypotheses.append(
                Hypothesis(
                    rule_id="RULE_ECT_ELEVATED",
                    title="Elevated engine coolant temperature",
                    severity="MINOR",
                    confidence=0.72,
                    evidence=[f"ECT={ect:.1f}°C (>105.0°C warning limit)"],
                    next_step="Monitor temperature closely; check cooling fan operation and coolant level when cool.",
                )
            )

    vpwr = live_pids.get("VPWR")
    if vpwr is not None:
        if vpwr < 11.2:
            fixed_warning = fixed_warning or (
                f"CRITICAL WARNING (Critical Low Voltage: {vpwr:.2f}V): System voltage is below 11.2V. "
                "Electrical/charging failure may cause stalling. Pull over safely and arrange inspection."
            )
            hypotheses.append(
                Hypothesis(
                    rule_id="RULE_VPWR_CRITICAL_LOW",
                    title="Critical low system/adapter voltage",
                    severity="MAJOR",
                    confidence=0.93,
                    evidence=[f"VPWR={vpwr:.2f}V (<11.2V critical limit)"],
                    next_step="Inspect drive belt, alternator output, and 12V battery state.",
                )
            )
        elif vpwr > 15.6:
            fixed_warning = fixed_warning or (
                f"CRITICAL WARNING (Critical Overvoltage: {vpwr:.2f}V): System voltage exceeds 15.6V. "
                "Risk of battery/ECU damage. Stop safely and inspect alternator regulator."
            )
            hypotheses.append(
                Hypothesis(
                    rule_id="RULE_VPWR_CRITICAL_HIGH",
                    title="Critical overvoltage condition",
                    severity="MAJOR",
                    confidence=0.93,
                    evidence=[f"VPWR={vpwr:.2f}V (>15.6V critical limit)"],
                    next_step="Inspect alternator voltage regulator immediately.",
                )
            )
        elif vpwr < 11.8:
            hypotheses.append(
                Hypothesis(
                    rule_id="RULE_VPWR_LOW",
                    title="Low resting or charging voltage",
                    severity="MINOR",
                    confidence=0.68,
                    evidence=[f"VPWR={vpwr:.2f}V (<11.8V threshold)"],
                    next_step="Test 12V battery health and charging voltage under load.",
                )
            )

    for trim_pid in ("SHRTFT1", "LONGFT1"):
        tv = live_pids.get(trim_pid)
        if tv is None:
            continue
        if abs(tv) >= 25.0:
            side = "lean" if tv > 0 else "rich"
            hypotheses.append(
                Hypothesis(
                    rule_id=f"RULE_{trim_pid}_EXTREME",
                    title=f"Severe {side} fuel trim ({trim_pid})",
                    severity="MAJOR",
                    confidence=0.82,
                    evidence=[f"{trim_pid}={tv:+.1f}% (|trim|>=25%)"],
                    next_step="Inspect intake vacuum leaks, MAF sensor, fuel pressure, and injectors.",
                )
            )
        elif abs(tv) >= 15.0:
            side = "lean" if tv > 0 else "rich"
            hypotheses.append(
                Hypothesis(
                    rule_id=f"RULE_{trim_pid}_ELEVATED",
                    title=f"Elevated {side} fuel trim ({trim_pid})",
                    severity="MINOR",
                    confidence=0.65,
                    evidence=[f"{trim_pid}={tv:+.1f}% (|trim|>=15%)"],
                    next_step="Check intake hoses for leaks and inspect MAF/fuel trims over time.",
                )
            )

    if recent_anomalies and not hypotheses:
        a0 = recent_anomalies[0]
        top_str = ", ".join(f"{p['pid']}={p.get('value')}" for p in a0.get("top_pids", [])[:3])
        hypotheses.append(
            Hypothesis(
                rule_id="RULE_STATISTICAL_ANOMALY",
                title="Unusual sensor pattern vs rolling baseline",
                severity=str(a0.get("severity", "MINOR")),
                confidence=0.55,
                evidence=[f"detector={a0.get('detector')}, score={a0.get('anomaly_score')}, {top_str}"],
                next_step="Treat as an anomaly indicator only; verify sensor values and inspect physically if symptoms persist.",
            )
        )

    hypotheses.sort(key=lambda h: ({"MAJOR": 2, "MINOR": 1, "NORMAL": 0}.get(h.severity, 0), h.confidence), reverse=True)
    overall_sev = hypotheses[0].severity if hypotheses else "NORMAL"
    if fixed_warning:
        overall_sev = "MAJOR"

    return FactsPayload(
        severity=overall_sev,
        operating_state=op_state,
        data_stale=stale,
        live_pids=live_pids,
        missing_pids=missing_pids,
        active_dtcs=active_dtcs,
        hypotheses=hypotheses,
        trends=trends or {},
        recent_anomalies=recent_anomalies,
        kb_excerpts=kb_excerpts or [],
        fixed_warning=fixed_warning,
    )


def render_template_from_facts(facts: FactsPayload) -> str:
    """Deterministic zero-model explanation built strictly from verified FactsPayload."""
    if facts.fixed_warning:
        ev = "; ".join(facts.hypotheses[0].evidence) if facts.hypotheses else "Critical threshold breached"
        return f"{facts.fixed_warning}\nEvidence: {ev}\nNext Step: Arrange qualified mechanical inspection."

    if not facts.hypotheses:
        if facts.data_stale:
            return "Telemetry is stale or unavailable. Cannot assess current vehicle condition."
        return (
            "Insufficient sensor data to confirm a fault. Recommend a physical inspection.\n"
            f"Operating state: {facts.operating_state}. {facts.disclaimer}"
        )

    top = facts.hypotheses[0]
    ev_text = "; ".join(top.evidence)
    return (
        f"Verdict: {top.title} (Severity: {top.severity}).\n"
        f"Evidence: {ev_text}.\n"
        f"Next Step: {top.next_step}\n"
        f"Note: {facts.disclaimer}"
    )


def _match_signed_value(val: float, allowed: list[tuple[float, Optional[str]]], unit: Optional[str], tol: float = 0.15) -> bool:
    for a_val, a_unit in allowed:
        if abs(val - a_val) > tol:  # SIGN STRICTLY PRESERVED (no abs(val) == abs(a_val))!
            continue
        if unit is not None and a_unit is not None and unit != a_unit:
            continue
        return True
    return False


def verify_numbers_in_text(text: str, facts: FactsPayload, tol: float = 0.15) -> tuple[bool, list[str]]:
    """
    Signal-aware, unit-aware, sign-preserving grounding guard.
    Rejects:
      - Invented numbers
      - Wrong signs (-18.5 vs +18.5)
      - Wrong/mismatched units (°F, psi, mph, etc.)
      - Cross-sensor swaps (attributing VPWR's value to ECT)
      - Claims about missing/NULL sensors
      - Unsupported "safe to drive" reassurances
    """
    errors: list[str] = []

    # 1. Reject unsafe reassurance when severity != NORMAL or sensors are missing/stale
    if (facts.severity != "NORMAL" or facts.data_stale or facts.missing_pids) and UNSAFE_REASSURANCE_RE.search(text):
        errors.append("unsupported_safety_reassurance")

    # 2. Check explicit signal attributions (catches cross-sensor swaps, missing sensors, wrong sign, wrong unit)
    for m in SIGNAL_MENTION_RE.finditer(text):
        alias_raw, num_str, unit_raw = m.groups()
        pid = SIGNAL_ALIASES[alias_raw.lower()]
        val = float(num_str)
        unit_canon = UNIT_CANON_MAP.get(unit_raw.lower()) if unit_raw else None
        expected_unit = PID_CANONICAL_UNIT.get(pid)

        if pid not in facts.live_pids:
            errors.append(f"missing_sensor:{pid}={num_str}")
            continue
        if unit_canon is not None and expected_unit is not None and unit_canon != expected_unit:
            errors.append(f"wrong_unit:{pid}={num_str}{unit_raw}(expected_{expected_unit})")
            continue
        live_val = float(facts.live_pids[pid])
        trend = facts.trends.get(pid, {})
        trend_vals = [float(trend[k]) for k in ("min", "max", "avg", "latest", "delta") if trend.get(k) is not None]
        if abs(val - live_val) > tol and not any(abs(val - tv) <= tol for tv in trend_vals):
            errors.append(f"cross_sensor_or_wrong_value:{pid}={num_str}(actual={live_val})")

    # 3. Check ALL standalone numeric literals for sign & unit fidelity
    allowed_signed = facts.allowed_signed_values()
    # Allow tiny structural list ordinals 1..3 only if no unit is attached
    for num_str, unit_raw in NUMBER_WITH_UNIT_RE.findall(text):
        val = float(num_str)
        unit_canon = UNIT_CANON_MAP.get(unit_raw.lower()) if unit_raw else None
        if unit_canon is None and val in (1.0, 2.0, 3.0) and not num_str.startswith(("+", "-")):
            continue
        if not _match_signed_value(val, allowed_signed, unit_canon, tol=tol):
            tag = f"{num_str}{unit_raw or ''}"
            if tag not in errors:
                errors.append(f"ungrounded:{tag}")

    return (len(errors) == 0, errors)


def validate_and_render_structured(raw_text: str, facts: FactsPayload) -> tuple[bool, str, list[str]]:
    """
    Prefer structured JSON model output ({"verdict", "evidence", "next_step"}) validated
    strictly against FactsPayload, then rendered deterministically. Falls back to raw text
    validation if non-JSON.
    """
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(cleaned[start : end + 1])
            if isinstance(obj, dict) and {"verdict", "next_step"}.issubset(obj.keys()):
                verdict = str(obj["verdict"]).strip()
                ev_list = obj.get("evidence", [])
                if not isinstance(ev_list, list):
                    ev_list = [str(ev_list)]
                next_step = str(obj["next_step"]).strip()
                combined = f"{verdict} " + " ".join(str(e) for e in ev_list) + f" {next_step}"
                ok, errs = verify_numbers_in_text(combined, facts)
                if not ok:
                    return False, render_template_from_facts(facts), errs
                ev_line = "; ".join(str(e).strip() for e in ev_list if str(e).strip()) or "See verified telemetry."
                rendered = f"Verdict: {verdict}\nEvidence: {ev_line}\nNext Step: {next_step}"
                return True, rendered, []
        except json.JSONDecodeError:
            pass

    ok, errs = verify_numbers_in_text(cleaned, facts)
    if not ok or not cleaned:
        return False, render_template_from_facts(facts), errs or ["empty_output"]
    return True, cleaned, []
