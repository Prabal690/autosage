"""Regression & adversarial tests for the final AutoSage engineering correction pass."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.diagnostics.rolling_detector import RollingAnomalyDetector
from src.diagnostics.rule_engine import (
    evaluate_rules,
    validate_and_render_structured,
    verify_numbers_in_text,
)
from src.ingestion.obd_source import OBDSource, validate_obd_command
from src.ingestion.research_ingest import DEFAULT_DB, generate_coverage_report, open_research_db


# ======================================================================
# 1 & 2. Dataset coverage & data lineage regressions
# ======================================================================
def test_candid_gps_pt_interruption_lineage_and_10_vehicle_can() -> None:
    if not DEFAULT_DB.exists():
        pytest.skip("autosage_research.db not present")
    con = open_research_db(DEFAULT_DB)
    try:
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []

        # Vehicle 2 GPS_pt1, GPS_pt2, GPS_pt3 MUST all be ingested with exact profiled row counts
        gps_pt = dict(
            con.execute(
                """
                SELECT sf.source_path, COUNT(g.source_row)
                FROM source_files sf
                LEFT JOIN gps_readings g ON g.source_id = sf.source_id
                WHERE sf.source_id IN (131, 132, 133)
                GROUP BY sf.source_path
                """
            ).fetchall()
        )
        assert gps_pt["data/raw/candid/2/driving/2_driving_GPS_pt1.log"] == 1828
        assert gps_pt["data/raw/candid/2/driving/2_driving_GPS_pt2.log"] == 1157
        assert gps_pt["data/raw/candid/2/driving/2_driving_GPS_pt3.log"] == 855

        # Interruptions MUST reference candid_interruptions.csv (NOT a CAN log!)
        intr_sources = con.execute(
            """
            SELECT DISTINCT sf.source_path
            FROM recording_interruptions ri
            JOIN source_files sf ON sf.source_id = ri.source_id
            """
        ).fetchall()
        assert intr_sources == [("data/metadata/candid_interruptions.csv",)]

        # Every interruption timestamp must fall inside its assigned session's verified [start, end]
        bad_ts = con.execute(
            """
            SELECT COUNT(*)
            FROM recording_interruptions ri
            JOIN recording_sessions rs ON rs.session_id = ri.session_id
            WHERE rs.start_timestamp_us IS NULL
               OR rs.end_timestamp_us IS NULL
               OR ri.start_timestamp_us < rs.start_timestamp_us
               OR ri.end_timestamp_us > rs.end_timestamp_us
            """
        ).fetchone()[0]
        assert bad_ts == 0

        # ALL 10 CANdid vehicles MUST have primary CAN frames
        veh_with_can = con.execute(
            """
            SELECT COUNT(DISTINCT v.source_vehicle_key)
            FROM vehicles v
            JOIN recording_sessions rs ON rs.vehicle_id = v.vehicle_id
            JOIN can_frames c ON c.session_id = rs.session_id
            WHERE v.dataset_id = 'CANdid'
            """
        ).fetchone()[0]
        assert veh_with_can == 10

        # Regenerate coverage report cleanly (classifies .xml as metadata_or_doc -> 0 failed, 0 excluded)
        cov = generate_coverage_report(con)
        assert cov["counts_by_class"].get("failed", 0) == 0
        assert cov["counts_by_class"].get("excluded_or_pending", 0) == 0
    finally:
        con.close()


# ======================================================================
# 3. Cold-start, persistence & hysteresis regressions
# ======================================================================
def test_cold_start_and_persistence_hysteresis() -> None:
    det = RollingAnomalyDetector(powertrain_type="ICE", persistence_ticks=3, clear_hysteresis_ticks=2)
    base = [{"RPM": 2000.0, "SPEED": 60.0, "ECT": 89.0, "MAF": 14.0, "VPWR": 14.0} for _ in range(30)]
    det.fit_baseline(base)

    # Fresh cold-start session: ECT climbing 20->55 C must NOT alert
    det.reset_session_state()
    for t in range(10):
        res = det.evaluate({"RPM": 1200.0, "SPEED": 25.0, "ECT": 20.0 + t * 3.0, "MAF": 9.0, "VPWR": 14.0})
        assert res.cold_start_active is True
        assert res.is_anomaly is False

    # Single noisy non-critical spike must NOT alert immediately (requires persistence=3)
    det._has_reached_operating_temp = True
    r1 = det.evaluate({"RPM": 2000.0, "SPEED": 60.0, "ECT": 89.0, "MAF": 60.0, "VPWR": 14.0})
    assert r1.raw_candidate is True and r1.is_anomaly is False
    r2 = det.evaluate({"RPM": 2000.0, "SPEED": 60.0, "ECT": 89.0, "MAF": 60.0, "VPWR": 14.0})
    assert r2.is_anomaly is False
    r3 = det.evaluate({"RPM": 2000.0, "SPEED": 60.0, "ECT": 89.0, "MAF": 60.0, "VPWR": 14.0})
    assert r3.is_anomaly is True

    # Safety-critical ECT > 110 C bypasses persistence immediately on tick 1
    det.reset_session_state()
    crit = det.evaluate({"RPM": 2000.0, "SPEED": 60.0, "ECT": 115.0, "MAF": 14.0, "VPWR": 14.0})
    assert crit.safety_override is True and crit.is_anomaly is True


# ======================================================================
# 4. Adversarial AI grounding tests (unit, sign, swap, missing, conclusion)
# ======================================================================
def test_adversarial_ai_grounding_rejects_bad_claims() -> None:
    facts = evaluate_rules(
        snapshot={"RPM": 820.0, "ECT": 89.0, "SHRTFT1": 18.5, "VPWR": 14.0, "operating_state": "ICE_IDLE"},
        active_dtcs=[{"code": "P0171", "meaning": "System Too Lean (Bank 1)", "severity": "MINOR"}],
        recent_anomalies=[],
    )

    # Wrong unit (°F instead of °C)
    ok_u, errs_u = verify_numbers_in_text("Coolant temp is 89.0°F.", facts)
    assert ok_u is False and any("wrong_unit" in e for e in errs_u)

    # Wrong sign (-18.5% instead of +18.5%)
    ok_s, errs_s = verify_numbers_in_text("SHRTFT1 is -18.5%.", facts)
    assert ok_s is False and errs_s

    # Cross-sensor swap (attributing VPWR's 14.0 value to ECT)
    ok_x, errs_x = verify_numbers_in_text("ECT is 14.0°C.", facts)
    assert ok_x is False and any("cross_sensor_or_wrong_value" in e for e in errs_x)

    # Missing sensor claim (MAP is None / absent)
    ok_m, errs_m = verify_numbers_in_text("MAP is 35.0 kPa.", facts)
    assert ok_m is False and any("missing_sensor" in e for e in errs_m)

    # Unsupported safety reassurance
    ok_r, errs_r = verify_numbers_in_text("Everything is safe to drive, no need to worry.", facts)
    assert ok_r is False and "unsupported_safety_reassurance" in errs_r

    # Structured JSON valid path renders cleanly
    valid_json = '{"verdict": "Lean trim detected (P0171).", "evidence": ["SHRTFT1=18.5%", "ECT=89.0°C"], "next_step": "Inspect intake hoses."}'
    ok_j, rendered, errs_j = validate_and_render_structured(valid_json, facts)
    assert ok_j is True and errs_j == [] and rendered.startswith("Verdict:")

    # Structured JSON with bad sign falls back deterministically
    bad_json = '{"verdict": "Rich trim.", "evidence": ["SHRTFT1=-18.5%"], "next_step": "Check injectors."}'
    ok_bj, rendered_bj, errs_bj = validate_and_render_structured(bad_json, facts)
    assert ok_bj is False and errs_bj and "Verdict:" in rendered_bj


# ======================================================================
# 5. Fail-closed OBD command/mode audit tests
# ======================================================================
def test_obd_fail_closed_rejects_unknown_mismatch_and_non_int_mode() -> None:
    for bad in ("UNKNOWN_PID", "READ_SECRET", "WRITE_MEM", "ATRV", "MODE_04", ""):
        with pytest.raises(PermissionError):
            validate_obd_command(bad)

    # Valid command name with mismatched mode MUST fail closed
    with pytest.raises(PermissionError):
        validate_obd_command("RPM", mode=0x03)

    # Fake python-OBD command object returning forbidden mode 0x04 under name "RPM" MUST fail closed
    src = OBDSource()
    src.connected = True
    src._obd_mod = SimpleNamespace(commands=SimpleNamespace(RPM=SimpleNamespace(mode=0x04)))
    src._conn = SimpleNamespace(supports=lambda _c: True, query=lambda _c: pytest.fail("query must not be called"))
    with pytest.raises(PermissionError):
        src.execute_command("RPM", mode=0x01)

    # Fake python-OBD command object with missing/non-int mode MUST fail closed
    src._obd_mod = SimpleNamespace(commands=SimpleNamespace(RPM=SimpleNamespace(mode=None)))
    with pytest.raises(PermissionError):
        src.execute_command("RPM", mode=0x01)
