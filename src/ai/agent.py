"""AutoSage Neurosymbolic Diagnostic Agent.

Core guarantees:
  1. Code computes, model narrates — verified FactsPayload built by deterministic SQL + rule engine.
  2. Severe conditions (overheat, oil pressure, brake/ABS, critical voltage) return fixed
     non-model safety warnings (SLM never rewrites safety warnings).
  3. Exact DTC lookup + SQLite FTS5 retrieval first; thinking_mode defaults OFF unless explicitly requested.
  4. Post-generation numeric consistency guard rejects any ungrounded number in SLM replies and
     falls back cleanly to deterministic templates.
  5. Works completely offline with no model loaded.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from src.ai.belief_state import BeliefState, BeliefStateTracker
from src.ai.model_manager import ModelManager
from src.ai.tools import DiagnosticToolkit
from src.diagnostics.rule_engine import (
    FactsPayload,
    evaluate_rules,
    render_template_from_facts,
    validate_and_render_structured,
    verify_numbers_in_text,
)
from src.ingestion.adapter import load_pid_thresholds
from src.storage.db import Database
from src.storage.rag_indexer import RAGIndexer

ABSTENTION_MESSAGE = "Insufficient sensor data to confirm a fault. Recommend a physical inspection."

SYSTEM_PROMPT_NARRATOR = """You are AutoSage, an offline automotive diagnostic narrator.
Your ONLY job is to phrase the verified JSON Facts Payload below into a short, clear,
plain-language explanation with three sections:
- Verdict
- Evidence (quote exact numbers ONLY from the JSON)
- Next Step

STRICT RULES:
1. NEVER invent, estimate, or round numbers that do not appear in the Facts Payload.
2. NEVER issue vehicle-control commands (do not claim to clear codes or adjust hardware).
3. NEVER claim a vehicle is safe to drive based on incomplete telemetry.
4. If the Facts Payload has no hypotheses and no active DTCs, reply exactly:
"Insufficient sensor data to confirm a fault. Recommend a physical inspection."
"""


class VehicleGPTAgent:
    """Rule-engine-first diagnostic agent with FTS5 retrieval, fixed severe warnings, and number guard."""

    def __init__(
        self,
        db: Database,
        indexer: RAGIndexer,
        model_manager: ModelManager,
        thresholds_path: str = "config/pid_thresholds.yaml",
        rag_similarity_threshold: float = 0.25,
        session_id: Optional[str] = None,
    ) -> None:
        self.db = db
        self.indexer = indexer
        self.model_manager = model_manager
        self.session_id = session_id
        self.toolkit = DiagnosticToolkit(db, session_id=session_id)
        self.belief_tracker = BeliefStateTracker(self.toolkit)
        self.thresholds = load_pid_thresholds(thresholds_path)
        self.rag_similarity_threshold = rag_similarity_threshold

    def set_session_id(self, session_id: Optional[str]) -> None:
        self.session_id = session_id
        self.toolkit.session_id = session_id

    @staticmethod
    def _backing_sensors(
        snap: dict[str, Any],
        anomalies: list[dict[str, Any]],
        dtc_entry: Optional[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        priority_pids: list[str] = []
        if anomalies:
            for p in anomalies[0].get("top_pids", [])[:3]:
                priority_pids.append(p["pid"])
        if dtc_entry:
            for p in dtc_entry.get("related_pids", []):
                if p not in priority_pids:
                    priority_pids.append(p)
        for p in ("ECT", "VPWR", "RPM", "SHRTFT1", "MAF"):
            if p not in priority_pids:
                priority_pids.append(p)

        out = []
        for pid in priority_pids[:3]:
            if pid in snap and snap[pid] is not None:
                out.append({"pid": pid, "value": snap[pid]})
        return out

    def _match_kb_dtc(self, query: str, belief: BeliefState) -> Optional[dict[str, Any]]:
        # 1. Explicit code mentioned in user query (exact lookup)
        for code in belief.explicit_dtc_codes:
            entry = self.indexer.lookup_dtc(code)
            if entry:
                return entry
        # 2. Active DTC stored in SQLite (exact lookup)
        for dtc in belief.active_dtcs:
            entry = self.indexer.lookup_dtc(str(dtc.get("code", "")))
            if entry:
                return entry
        # 3. Direct critical sensor threshold match
        ect = belief.sensor_slots.get("ECT")
        if ect is not None and float(ect) > 110.0:
            return self.indexer.lookup_dtc("P0217")
        vpwr = belief.sensor_slots.get("VPWR")
        if vpwr is not None and float(vpwr) < 11.2:
            return self.indexer.lookup_dtc("P0562")
        return None

    def _check_and_render(
        self,
        facts: FactsPayload,
        user_query: str,
        thinking_mode: bool = False,
    ) -> tuple[str, dict[str, Any], bool]:
        """Run SLM narration over FactsPayload, enforce numeric consistency guard, fallback cleanly."""
        template_text = render_template_from_facts(facts)
        prompt = (
            f"User Question: {user_query}\n"
            f"Verified Facts Payload:\n{json.dumps(facts.to_prompt_dict(), indent=2)}\n"
            "Return ONLY a JSON object with keys: {\"verdict\": str, \"evidence\": [str], \"next_step\": str}. "
            "Use exact numbers, signs, and units from the Facts Payload only."
        )
        llm_out = self.model_manager.generate(
            system_prompt=SYSTEM_PROMPT_NARRATOR,
            user_prompt=prompt,
            thinking_mode=thinking_mode,
            max_tokens=256,
            fallback_renderer=lambda: template_text,
        )
        candidate = (llm_out.get("text") or "").strip()
        if not candidate:
            return template_text, llm_out, True

        ok, rendered, errors = validate_and_render_structured(candidate, facts)
        if not ok:
            llm_out["number_guard_rejected"] = errors
            return template_text, llm_out, True

        return rendered, llm_out, False

    def diagnose(
        self,
        user_query: str,
        conversation_context: str = "",
        skip_clarification: bool = False,
        thinking_mode: Optional[bool] = None,
        session_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Run rule-engine-first diagnostic pipeline scoped to one diagnostic session."""
        target_session = session_id if session_id is not None else self.session_id
        belief = self.belief_tracker.build_belief_state(
            user_query=user_query,
            conversation_context=conversation_context,
            skip_clarification=skip_clarification,
            session_id=target_session,
        )

        live_info = self.toolkit.get_live_snapshot(session_id=target_session)
        snap = live_info.get("snapshot", {}) if live_info.get("available") else {}

        if belief.pending_question:
            return {
                "mode": "CLARIFICATION",
                "abstained": False,
                "needs_clarification": True,
                "answer": belief.pending_question,
                "severity": "NORMAL",
                "session_id": target_session,
                "backing_sensors": self._backing_sensors(snap, belief.recent_anomalies, None),
                "belief_state": belief.to_dict(),
                "thinking_mode": False,
                "number_guard_fallback": False,
            }

        # Deterministic SQL trends for the most relevant PID (scoped to the same session)
        trends: dict[str, dict[str, Any]] = {}
        target_trend_pid = (
            belief.recent_anomalies[0]["top_pids"][0]["pid"]
            if belief.recent_anomalies and belief.recent_anomalies[0].get("top_pids")
            else ("ECT" if belief.domain == "Engine" else "VPWR" if belief.domain == "Electrical" else "SHRTFT1")
        )
        try:
            trends[target_trend_pid] = self.toolkit.get_sensor_trend(
                target_trend_pid, days=14, session_id=target_session
            )
        except Exception:
            pass

        dtc_match = self._match_kb_dtc(user_query, belief)
        # Retrieve matching SQLite FTS5 excerpts
        fts_hits = self.indexer.search(user_query, top_k=3)
        top_sim = fts_hits[0]["similarity"] if fts_hits else 0.0

        # Ensure explicit queried DTC is included in facts even if not yet active in SQLite
        effective_dtcs = list(belief.active_dtcs)
        if dtc_match and not any(str(d.get("code", "")).upper() == dtc_match["code"] for d in effective_dtcs):
            effective_dtcs.append(dtc_match)

        # Deterministic rule engine computes hypotheses & fixed severe warnings
        facts = evaluate_rules(
            snapshot=snap,
            active_dtcs=effective_dtcs,
            recent_anomalies=belief.recent_anomalies,
            trends=trends,
            kb_excerpts=fts_hits,
        )

        dtc_meta = {
            "dtc_source": dtc_match.get("source") if dtc_match else None,
            "verification_status": dtc_match.get("verification_status") if dtc_match else None,
        }

        # 1. FIXED NON-MODEL SEVERE WARNING PATH (Principle 6)
        if facts.fixed_warning:
            return {
                "mode": "FIXED_SAFETY_WARNING",
                "abstained": False,
                "needs_clarification": False,
                "answer": render_template_from_facts(facts),
                "severity": "MAJOR",
                "session_id": target_session,
                "dtc_code": dtc_match["code"] if dtc_match else None,
                **dtc_meta,
                "backing_sensors": self._backing_sensors(snap, belief.recent_anomalies, dtc_match),
                "belief_state": belief.to_dict(),
                "facts": facts.to_prompt_dict(),
                "thinking_mode": False,
                "number_guard_fallback": False,
            }

        # 2. ABSTENTION GUARDRAIL (nominal sensors, no DTCs, no hypotheses, low FTS relevance)
        if not facts.hypotheses and not belief.active_dtcs and not belief.recent_anomalies:
            q_low = user_query.lower()
            is_status_check = any(k in q_low for k in ("status", "health", "check", "how is", "everything ok", "telemetry"))
            if not is_status_check:
                return {
                    "mode": "ABSTAINED",
                    "abstained": True,
                    "needs_clarification": False,
                    "answer": ABSTENTION_MESSAGE,
                    "severity": "LIMITED" if facts.data_stale else "NORMAL",
                    "session_id": target_session,
                    "backing_sensors": self._backing_sensors(snap, [], None),
                    "belief_state": belief.to_dict(),
                    "top_similarity": top_sim,
                    "thinking_mode": False,
                    "number_guard_fallback": False,
                }

        # 3. KNOWLEDGE BASE / FTS5 NARRATION PATH (thinking_mode defaults FALSE)
        think = False if thinking_mode is None else bool(thinking_mode)
        mode_name = "KNOWLEDGE_BASE" if dtc_match is not None else "AI_RETRIEVAL"
        answer_text, llm_out, fell_back = self._check_and_render(facts, user_query, thinking_mode=think)
        return {
            "mode": mode_name,
            "abstained": False,
            "needs_clarification": False,
            "answer": answer_text,
            "severity": "LIMITED" if (facts.data_stale and facts.severity == "NORMAL") else facts.severity,
            "session_id": target_session,
            "dtc_code": dtc_match["code"] if dtc_match else None,
            **dtc_meta,
            "backing_sensors": self._backing_sensors(snap, belief.recent_anomalies, dtc_match),
            "belief_state": belief.to_dict(),
            "facts": facts.to_prompt_dict(),
            "top_similarity": top_sim,
            "thinking_mode": think,
            "number_guard_fallback": fell_back,
            "llm_meta": llm_out,
        }
