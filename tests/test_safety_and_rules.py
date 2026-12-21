"""Phase G & H safety tests: OBD allow-list, CAN listen-only, operating-state, number guard, severe warnings."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.ai.agent import VehicleGPTAgent
from src.ai.model_manager import ModelManager
from src.diagnostics.rolling_detector import RollingAnomalyDetector
from src.diagnostics.rule_engine import (
    evaluate_rules,
    render_template_from_facts,
    verify_numbers_in_text,
)
from src.ingestion.adapter import ALLOWED_OBD_MODES, classify_operating_state, is_obd_mode_allowed
from src.ingestion.can_source import SocketCANSource
from src.ingestion.obd_source import OBDSource, validate_obd_command, validate_obd_mode
from src.storage.db import Database
from src.storage.rag_indexer import RAGIndexer


def test_obd_readonly_mode_allowlist_and_rejection() -> None:
    assert ALLOWED_OBD_MODES == frozenset({0x01, 0x02, 0x03, 0x07, 0x09})
    for allowed in (0x01, 0x02, 0x03, 0x07, 0x09):
        assert is_obd_mode_allowed(allowed) is True
        validate_obd_mode(allowed)

    for forbidden in (0x04, 0x05, 0x06, 0x08, 0x0A, 0x2E, 0x31):
        assert is_obd_mode_allowed(forbidden) is False
        with pytest.raises(PermissionError):
            validate_obd_mode(forbidden)

    for bad_cmd in ("CLEAR_DTC", "ATZ", "AT SP 6", "RESET_ECU", "ACTUATOR_TEST"):
        with pytest.raises(PermissionError):
            validate_obd_command(bad_cmd)

    src = OBDSource()
    assert src.read_only is True
    with pytest.raises(PermissionError):
        src.clear_dtcs()
    with pytest.raises(PermissionError):
        src.execute_command("CLEAR_DTC", mode=0x04)


def test_can_listen_only_and_no_synthetic_defaults() -> None:
    can = SocketCANSource(interface="vcan0")
    assert can.read_only is True
    assert can.listen_only is True
    assert all(v is None for v in can._state.values())

    with pytest.raises(PermissionError):
        can.send(b"\x01\x02")
    with pytest.raises(PermissionError):
        can.transmit(0x7DF, b"\x02\x04\x00\x00\x00\x00\x00\x00")


def test_powertrain_aware_operating_state() -> None:
    # Hybrid/EV moving at RPM=0 MUST NOT be labeled engine-off/ignition-off
    assert classify_operating_state(0.0, 45.0, "HEV") == "HYBRID_EV_DRIVE"
    assert classify_operating_state(0.0, 30.0, "PHEV") == "HYBRID_EV_DRIVE"
    assert classify_operating_state(0.0, 50.0, "EV") == "EV_DRIVE"
    assert classify_operating_state(0.0, 0.0, "ICE") == "ICE_STOPPED_OR_KEY_ON"
    assert classify_operating_state(780.0, 0.0, "ICE") == "ICE_IDLE"
    assert classify_operating_state(2100.0, 85.0, "ICE") == "ICE_CRUISE"


def test_number_guard_rejects_ungrounded_numbers(tmp_path: Path) -> None:
    facts = evaluate_rules(
        snapshot={"RPM": 820.0, "ECT": 89.0, "SHRTFT1": 18.5, "LONGFT1": 16.0, "operating_state": "ICE_IDLE"},
        active_dtcs=[{"code": "P0171", "meaning": "System Too Lean (Bank 1)", "severity": "MINOR"}],
        recent_anomalies=[],
    )
    ok_good, bad_good = verify_numbers_in_text("P0171 lean bank 1: SHRTFT1 is 18.5% and ECT is 89.0°C.", facts)
    assert ok_good is True and bad_good == []

    ok_bad, bad_nums = verify_numbers_in_text("Cylinder pressure dropped to 42.7 psi and repair costs 650 dollars.", facts)
    assert ok_bad is False
    assert any("42.7" in e for e in bad_nums) and any("650" in e for e in bad_nums)

    # End-to-end agent falls back to template when SLM hallucinates a number
    db = Database(tmp_path / "guard.db")
    indexer = RAGIndexer(db)
    indexer.build_index()
    db.insert_telemetry({"RPM": 820.0, "ECT": 89.0, "SHRTFT1": 18.5, "LONGFT1": 16.0, "VPWR": 14.0})
    db.record_dtc("P0171", status="ACTIVE", meaning="System Too Lean (Bank 1)", domain="Powertrain", severity="MINOR")

    def hallucinating_slm(_sys: str, _usr: str, _think: bool, _params: dict) -> str:
        return "Likely bad injector costing 780 dollars with 42.7 psi drop."

    mm = ModelManager(profile_override="eco", custom_llm_fn=hallucinating_slm)
    agent = VehicleGPTAgent(db=db, indexer=indexer, model_manager=mm)
    res = agent.diagnose("Why is my idle rough?")
    assert res["number_guard_fallback"] is True
    assert "780" not in res["answer"]
    assert "Verdict:" in res["answer"]
    db.close()


def test_fixed_severe_warnings_bypass_slm(tmp_path: Path) -> None:
    db = Database(tmp_path / "severe.db")
    indexer = RAGIndexer(db)
    indexer.build_index()
    slm_called = False

    def spy_slm(_sys: str, _usr: str, _think: bool, _params: dict) -> str:
        nonlocal slm_called
        slm_called = True
        return "should never be called"

    mm = ModelManager(profile_override="eco", custom_llm_fn=spy_slm)
    agent = VehicleGPTAgent(db=db, indexer=indexer, model_manager=mm)

    for code, expected_word in (("P0217", "coolant"), ("P0520", "oil pressure"), ("C0035", "brake")):
        db.clear_active_dtcs()
        db.insert_telemetry({"RPM": 1800.0, "SPEED": 50.0, "ECT": 92.0, "VPWR": 14.0})
        db.record_dtc(code, status="ACTIVE", meaning=f"Test {code}", domain="Engine", severity="MAJOR")
        res = agent.diagnose(f"Alert {code}")
        assert res["mode"] == "FIXED_SAFETY_WARNING"
        assert res["severity"] == "MAJOR"
        assert expected_word in res["answer"].lower()
        assert slm_called is False
    db.close()


def test_rolling_detector_warm_start_and_overheat() -> None:
    det = RollingAnomalyDetector(powertrain_type="ICE", z_threshold=3.5)
    base = [
        {"RPM": 2100.0 + (i % 5) * 15, "SPEED": 70.0, "ECT": 89.0 + (i % 3) * 0.4, "MAF": 12.0, "VPWR": 14.0}
        for i in range(40)
    ]
    det.fit_baseline(base)

    ok_res = det.evaluate({"RPM": 2120.0, "SPEED": 70.0, "ECT": 89.5, "MAF": 12.1, "VPWR": 14.0})
    assert ok_res.is_anomaly is False

    hot_res = det.evaluate({"RPM": 2120.0, "SPEED": 70.0, "ECT": 116.5, "MAF": 12.1, "VPWR": 14.0})
    assert hot_res.is_anomaly is True
    assert hot_res.top_pids[0]["pid"] == "ECT"
