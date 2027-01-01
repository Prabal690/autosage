"""Sensor-first proactive slot-filling and Belief-State Table."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from src.ai.tools import DiagnosticToolkit

DOMAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Engine": ("coolant", "overheat", "ect", "temp", "temperature", "maf", "idle", "knock", "misfire", "steam"),
    "Powertrain": ("fuel", "trim", "lean", "rich", "acceleration", "hesitation", "throttle", "stall", "gear", "transmission", "rpm"),
    "Chassis": ("brake", "pedal", "abs", "steering", "pull", "vibration", "wheel", "squeal", "grind"),
    "Electrical": ("battery", "voltage", "alternator", "vpwr", "crank", "start", "dim", "light", "can"),
    "HVAC": ("ac", "a/c", "heater", "blower", "cabin", "defrost", "vent", "climate"),
    "Body": ("gas cap", "fuel cap", "evap", "door", "window", "wiper", "odor"),
}

DOMAIN_SENSOR_SLOTS: dict[str, tuple[str, ...]] = {
    "Engine": ("ECT", "RPM", "MAF", "MAP", "IAT", "LOAD_PCT"),
    "Powertrain": ("SHRTFT1", "LONGFT1", "FRP", "MAF", "TP", "RPM", "SPEED"),
    "Chassis": ("SPEED", "RPM", "VPWR"),
    "Electrical": ("VPWR", "RPM"),
    "HVAC": ("ECT", "IAT", "VPWR"),
    "Body": ("FUEL_RATE", "SHRTFT1"),
}

DOMAIN_NON_SENSOR_SLOTS: dict[str, list[dict[str, str]]] = {
    "Engine": [
        {
            "slot": "coolant_visual_or_odor",
            "question": "Do you notice steam, sweet coolant odor, or a wet puddle under the front of the car?",
            "pattern": r"(steam|sweet|odor|smell|puddle|leak|no leak|dry|none)",
        },
    ],
    "Powertrain": [
        {
            "slot": "drivability_feel",
            "question": "Does the engine hesitate, surge, or slip specifically during acceleration?",
            "pattern": r"(hesitat|surg|slip|rough|jerking|stumble|smooth|normal)",
        },
    ],
    "Chassis": [
        {
            "slot": "brake_pedal_and_noise",
            "question": "How does the brake pedal feel (spongy, hard, pulsing) and do you hear grinding or squealing?",
            "pattern": r"(spongy|soft|hard|puls|grind|squeal|pull|vibrat|normal)",
        },
    ],
    "Electrical": [
        {
            "slot": "cranking_and_lights",
            "question": "Is the engine cranking slowly or are headlights/dash lights dimming?",
            "pattern": r"(slow crank|no crank|dim|flicker|click|normal|fine)",
        },
    ],
    "HVAC": [
        {
            "slot": "cabin_airflow_temp",
            "question": "Is the blower fan running normally and is the vent air lukewarm, hot, or cold?",
            "pattern": r"(lukewarm|warm|hot|cold|no air|blower|weak)",
        },
    ],
    "Body": [
        {
            "slot": "fuel_cap_check",
            "question": "Was the fuel cap recently removed or left loose?",
            "pattern": r"(loose|cap|tight|refuel|click)",
        },
    ],
}


@dataclass
class BeliefState:
    domain: str
    sensor_slots: dict[str, Any] = field(default_factory=dict)
    non_sensor_slots: dict[str, Optional[str]] = field(default_factory=dict)
    active_dtcs: list[dict[str, Any]] = field(default_factory=list)
    recent_anomalies: list[dict[str, Any]] = field(default_factory=list)
    pending_question: Optional[str] = None
    explicit_dtc_codes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "sensor_slots": self.sensor_slots,
            "non_sensor_slots": self.non_sensor_slots,
            "active_dtcs": [d.get("code") for d in self.active_dtcs],
            "recent_anomalies_count": len(self.recent_anomalies),
            "pending_question": self.pending_question,
            "explicit_dtc_codes": self.explicit_dtc_codes,
        }


class BeliefStateTracker:
    """Builds a sensor-first Belief-State Table before invoking reasoning."""

    def __init__(self, toolkit: DiagnosticToolkit) -> None:
        self.toolkit = toolkit

    def classify_domain(self, query: str, active_dtcs: list[dict[str, Any]], anomalies: list[dict[str, Any]]) -> str:
        q_low = query.lower()
        scores = {d: 0 for d in DOMAIN_KEYWORDS}
        for domain, kws in DOMAIN_KEYWORDS.items():
            for kw in kws:
                if kw in q_low:
                    scores[domain] += 2

        for dtc in active_dtcs:
            d = dtc.get("domain")
            if d in scores:
                scores[d] += 3

        for anom in anomalies[:2]:
            for p in anom.get("top_pids", []):
                pid = p.get("pid", "")
                if pid in {"ECT", "MAF", "LOAD_PCT"}:
                    scores["Engine"] += 1
                elif pid in {"SHRTFT1", "LONGFT1", "FRP", "TP"}:
                    scores["Powertrain"] += 1
                elif pid == "VPWR":
                    scores["Electrical"] += 2

        best_domain, best_score = max(scores.items(), key=lambda kv: kv[1])
        return best_domain if best_score > 0 else "Engine"

    def build_belief_state(
        self,
        user_query: str,
        conversation_context: str = "",
        skip_clarification: bool = False,
        session_id: Optional[str] = None,
    ) -> BeliefState:
        live = self.toolkit.get_live_snapshot(session_id=session_id)
        snap = live.get("snapshot", {}) if live.get("available") else {}
        active_dtcs = self.toolkit.get_active_dtcs(session_id=session_id)
        recent_anomalies = self.toolkit.get_recent_anomalies(limit=5, session_id=session_id)
        explicit_codes = [c.upper() for c in re.findall(r"\b[PCBU]\d{4}\b", user_query, flags=re.IGNORECASE)]

        domain = self.classify_domain(user_query, active_dtcs, recent_anomalies)

        # 1. Silently auto-fill all sensor-observable slots from SQLite first
        sensor_slots: dict[str, Any] = {}
        for pid in DOMAIN_SENSOR_SLOTS.get(domain, ("ECT", "RPM", "VPWR")):
            sensor_slots[pid] = snap.get(pid)

        # 2. Extract any non-sensor observations already stated by the user
        combined_text = f"{conversation_context}\n{user_query}".lower()
        non_sensor_slots: dict[str, Optional[str]] = {}
        missing_questions: list[str] = []
        for spec in DOMAIN_NON_SENSOR_SLOTS.get(domain, []):
            m = re.search(spec["pattern"], combined_text)
            if m:
                non_sensor_slots[spec["slot"]] = m.group(0)
            else:
                non_sensor_slots[spec["slot"]] = None
                missing_questions.append(spec["question"])

        # 3. Determine whether a critical non-sensor slot must be clarified.
        # Do NOT interrupt with a question if sensor evidence/DTC already explains the issue
        # OR if the query asks a general status/sensor question.
        has_sensor_evidence = bool(active_dtcs or explicit_codes or recent_anomalies)
        asks_non_sensor_symptom = any(
            w in user_query.lower()
            for w in ("brake", "pedal", "noise", "sound", "smell", "feel", "shaking", "pulling", "heater", "ac", "a/c")
        )
        pending_question: Optional[str] = None
        if not skip_clarification and not has_sensor_evidence and asks_non_sensor_symptom and missing_questions:
            pending_question = missing_questions[0]

        return BeliefState(
            domain=domain,
            sensor_slots=sensor_slots,
            non_sensor_slots=non_sensor_slots,
            active_dtcs=active_dtcs,
            recent_anomalies=recent_anomalies,
            pending_question=pending_question,
            explicit_dtc_codes=explicit_codes,
        )
