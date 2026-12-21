"""Diagnostic anomaly tests: warm-up suppression, lean RollingAnomalyDetector, and voltage triage."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.diagnostics.rolling_detector import RollingAnomalyDetector
from src.diagnostics.triage import SeverityTriage
from src.ingestion.replay_source import ReplaySource

VED_REPLAY = Path("data/runtime/replay_ved_apache2.csv")


def test_warmup_guard_suppresses_early_anomalies() -> None:
    if not VED_REPLAY.exists():
        pytest.skip("data/runtime/replay_ved_apache2.csv not generated")

    detector = RollingAnomalyDetector(powertrain_type="ICE")
    src = ReplaySource(csv_path=VED_REPLAY, seed=11, simulated_clock=True)
    src.connect()

    snap = src.read_snapshot()
    assert snap is not None
    assert snap["suppress_anomalies"] is True
    snap["ECT"] = 130.0  # Extreme reading still suppressed during 30s J1699 warm-up guard
    res = detector.evaluate(snap)
    assert res.suppressed is True
    assert res.is_anomaly is False


def test_engine_off_low_voltage_triggers_major_triage() -> None:
    detector = RollingAnomalyDetector(powertrain_type="ICE")
    triage = SeverityTriage()

    faulty_off = {
        "RPM": 0.0,
        "SPEED": 0.0,
        "ECT": 27.0,
        "MAF": 0.0,
        "MAP": 101.0,
        "IAT": 25.0,
        "SHRTFT1": 0.0,
        "LONGFT1": 0.5,
        "O2_B1S1": 0.45,
        "TP": 0.0,
        "LOAD_PCT": 0.0,
        "VPWR": 10.2,
        "FUEL_RATE": 0.0,
        "FRP": 280.0,
        "suppress_anomalies": False,
        "engine_state": "ENGINE_OFF",
        "operating_state": "ICE_STOPPED_OR_KEY_ON",
    }
    res = detector.evaluate(faulty_off)
    assert res.detector == "RollingEWMA+ZScore"
    assert res.is_anomaly is True
    assert res.top_pids[0]["pid"] == "VPWR"

    tri = triage.classify(faulty_off, res, top_pids=res.top_pids)
    assert tri.severity == "MAJOR"
    assert tri.pill_color == "red"
    assert tri.voice_alert is True


def test_coolant_overheat_and_maf_spike_flagged_with_attribution() -> None:
    detector = RollingAnomalyDetector(powertrain_type="ICE", z_threshold=3.5)
    triage = SeverityTriage()

    baseline = [
        {"RPM": 2100.0 + (i % 4) * 20, "SPEED": 70.0, "ECT": 89.0, "MAF": 12.0 + (i % 3) * 0.4, "VPWR": 14.0}
        for i in range(40)
    ]
    detector.fit_baseline(baseline)

    # 1. Coolant overheat
    hot = {"RPM": 2120.0, "SPEED": 70.0, "ECT": 116.5, "MAF": 12.2, "VPWR": 14.0, "suppress_anomalies": False}
    hot_res = detector.evaluate(hot)
    assert hot_res.is_anomaly is True
    assert hot_res.top_pids[0]["pid"] == "ECT"
    tri = triage.classify(hot, hot_res, top_pids=hot_res.top_pids)
    assert tri.severity == "MAJOR"
    assert tri.pill_color == "red"

    # 2. Extreme MAF spike
    spike = {"RPM": 2120.0, "SPEED": 70.0, "ECT": 89.2, "MAF": 195.0, "VPWR": 14.0, "suppress_anomalies": False}
    spike_res = detector.evaluate(spike)
    assert spike_res.is_anomaly is True
    assert spike_res.top_pids[0]["pid"] == "MAF"
