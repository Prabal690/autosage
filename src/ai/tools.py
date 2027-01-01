"""Deterministic Python/SQLite neurosymbolic tools for AutoSage."""

from __future__ import annotations

from typing import Any, Optional

from src.storage.db import Database


class DiagnosticToolkit:
    """
    Exposes deterministic SQLite-backed tools scoped to a diagnostic session:
      - get_live_snapshot(session_id)
      - get_sensor_trend(pid, days, session_id)
      - get_active_dtcs(session_id)
      - get_recent_anomalies(limit, session_id)
    """

    def __init__(self, db: Database, session_id: Optional[str] = None) -> None:
        self.db = db
        self.session_id = session_id

    def _sid(self, session_id: Optional[str]) -> Optional[str]:
        return session_id if session_id is not None else self.session_id

    def get_live_snapshot(self, session_id: Optional[str] = None) -> dict[str, Any]:
        snap = self.db.get_latest_telemetry(session_id=self._sid(session_id))
        if not snap:
            return {"available": False, "message": "No telemetry snapshots recorded yet."}
        return {"available": True, "snapshot": snap}

    def get_sensor_trend(
        self,
        pid: str,
        days: int = 14,
        session_id: Optional[str] = None,
    ) -> dict[str, Any]:
        return self.db.get_sensor_trend(pid=pid, days=days, session_id=self._sid(session_id))

    def get_active_dtcs(self, session_id: Optional[str] = None) -> list[dict[str, Any]]:
        return self.db.get_active_dtcs(session_id=self._sid(session_id))

    def get_recent_anomalies(self, limit: int = 5, session_id: Optional[str] = None) -> list[dict[str, Any]]:
        return self.db.get_recent_anomalies(limit=limit, session_id=self._sid(session_id))

    def execute(self, tool_name: str, **kwargs: Any) -> Any:
        dispatch = {
            "get_live_snapshot": self.get_live_snapshot,
            "get_sensor_trend": self.get_sensor_trend,
            "get_active_dtcs": self.get_active_dtcs,
            "get_recent_anomalies": self.get_recent_anomalies,
        }
        if tool_name not in dispatch:
            raise ValueError(f"Unknown diagnostic tool '{tool_name}'")
        return dispatch[tool_name](**kwargs)
