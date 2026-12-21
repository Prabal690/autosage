"""End-to-end API, WebSocket, settings, UI, and resource-adaptation tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.ai.model_manager import ModelManager
from src.main import create_app

VED_REPLAY = Path("data/runtime/replay_ved_apache2.csv")


def test_e2e_5_section_dashboard_settings_and_fixed_warning(tmp_path: Path) -> None:
    if not VED_REPLAY.exists():
        pytest.skip("data/runtime/replay_ved_apache2.csv not generated")

    app = create_app(
        mode="replay",
        profile_override="eco",
        db_path=tmp_path / "e2e.db",
        csv_path=VED_REPLAY,
        enable_background_loop=False,
    )

    with TestClient(app) as client:
        r_html = client.get("/")
        assert r_html.status_code == 200
        assert "Live Dashboard" in r_html.text
        assert "Diagnostic Assistant" in r_html.text
        assert "Historical Analytics" in r_html.text
        assert "Anomaly Log" in r_html.text
        assert "Settings &amp; System" in r_html.text
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/static/styles.css").status_code == 200

        # System metrics & 5-profile runtime control
        r_m = client.get("/api/system/metrics")
        assert r_m.status_code == 200
        m = r_m.json()
        assert m["profile"] == "eco"
        assert m["context_length"] == 2048
        assert m["read_only"] is True
        assert set(m["available_profiles"]) >= {"minimal", "eco", "balanced", "performance", "headless"}

        # Switch to minimal (template-only) and verify safe fallback
        r_sw = client.post("/api/settings", json={"profile": "minimal", "paused": True})
        assert r_sw.status_code == 200
        assert r_sw.json()["profile"] == "minimal"
        assert r_sw.json()["paused"] is True
        assert r_sw.json()["slm_enabled"] is False

        # Invalid profile rejected cleanly with HTTP 400
        assert client.post("/api/settings", json={"profile": "nonexistent_tier"}).status_code == 400

        # Restore stream
        assert client.post("/api/settings", json={"profile": "eco", "paused": False}).status_code == 200

        # WebSocket telemetry delivery
        with client.websocket_connect("/ws") as ws:
            ws_msg = ws.receive_json()
            assert ws_msg["type"] == "telemetry"
            assert "RPM" in ws_msg["snapshot"]

        # Severe DTC emits fixed non-model safety warning
        app.state.vgpt.db.record_dtc(
            "P0217", status="ACTIVE", meaning="Engine Coolant Overtemperature Condition", domain="Engine", severity="MAJOR"
        )
        app.state.vgpt.process_one_tick()
        r_chat = client.post("/api/chat", json={"query": "Coolant warning fired, what should I do?"})
        assert r_chat.status_code == 200
        diag = r_chat.json()
        assert diag["mode"] == "FIXED_SAFETY_WARNING"
        assert diag["severity"] == "MAJOR"
        assert diag["dtc_code"] == "P0217"

        r_trend = client.get("/api/trends?pid=MAF&days=14")
        assert r_trend.status_code == 200
        assert r_trend.json()["count"] > 40


def test_resource_manager_5_profiles_and_graceful_fallback() -> None:
    assert ModelManager(ram_gb_override=1.0).profile.name == "minimal"
    assert ModelManager(ram_gb_override=2.0).profile.name == "eco"
    assert ModelManager(ram_gb_override=4.0).profile.name == "balanced"
    assert ModelManager(ram_gb_override=16.0).profile.name == "performance"
    hl = ModelManager(profile_override="headless")
    assert hl.profile.name == "headless" and hl.profile.ui_enabled is False

    # Minimal profile never loads SLM and gracefully renders deterministic template
    mm_min = ModelManager(profile_override="minimal")
    out = mm_min.generate("sys", "usr", fallback_renderer=lambda: "TEMPLATE_OK")
    assert out["backend"] == "offline_template"
    assert out["text"] == "TEMPLATE_OK"
