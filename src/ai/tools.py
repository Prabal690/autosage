"""Deterministic Python/SQLite neurosymbolic tools for VehicleGPT."""

from __future__ import annotations

from typing import Any

from src.storage.db import Database


class DiagnosticToolkit:
    """
    Exposes deterministic SQLite-backed tools so the SLM never performs raw math
    or time-series aggregation itself:
      - get_live_snapshot()
      - get_sensor_trend(pid, days)
      - get_active_dtcs()
      - get_recent_anomalies(limit)
    """

    def __init__(self, db: Database) -> None:
        self.db = db

    def get_live_snapshot(self) -> dict[str, Any]:
        snap = self.db.get_latest_telemetry()
        if not snap:
            return {"available": False, "message": "No telemetry snapshots recorded yet."}
        return {"available": True, "snapshot": snap}

    def get_sensor_trend(self, pid: str, days: int = 14) -> dict[str, Any]:
        return self.db.get_sensor_trend(pid=pid, days=days)

    def get_active_dtcs(self) -> list[dict[str, Any]]:
        return self.db.get_active_dtcs()

    def get_recent_anomalies(self, limit: int = 5) -> list[dict[str, Any]]:
        return self.db.get_recent_anomalies(limit=limit)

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
