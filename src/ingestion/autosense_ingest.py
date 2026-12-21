"""Resumable, idempotent ingestion adapter for AutoSense-Data (5th provider).

Preserves strict provenance, honest data semantics, and verified unit conversions:
  - Raw Excel files (MASTER_TRAIN_X.xlsx, MASTER_TEST_X.xlsx) contradict the README
    unit table. Cross-checking bundled FILE.cbf headers and physical distributions proved:
      * ECT, IAT, AAT are stored in degF -> converted to degC via (x - 32) * 5 / 9
      * MAP, BARO, FRP are stored in psi -> converted to kPa via x * 6.894757
      * MAF is stored in lb/s -> converted to g/s via x * 453.59237
      * VSS is stored in km/h (already scaled from integer mph * 1.609; rounded in Run 2)
      * VPWR (ECU control module voltage) is stored separately in autosense_aux_signals
        so it is NEVER conflated with obd_adapter_voltage_v.
  - No timestamps exist in the Excel files; timestamp_utc_us stays NULL (row order only).
  - The 3 no-DTC contiguous runs are NOT arbitrarily mapped to Rodius/308/Fiesta because
    the dataset omits per-row vehicle IDs.
  - DTC columns are stored as DTC-associated labels in autosense_dtc_labels (NOT as
    confirmed mechanical root-cause faults).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger("autosage.autosense_ingest")

ROOT = Path(__file__).resolve().parents[2]
AUTOSENSE_DIR = ROOT / "data" / "raw" / "autosense"
DEFAULT_DB = ROOT / "database" / "research" / "autosage_research.db"

PSI_TO_KPA = 6.894757293168361
LB_TO_G = 453.59237

DTC_COLS: tuple[str, ...] = (
    "P0000", "P0562", "P0113", "P0102", "P0403", "P0404", "P2562",
    "P0234", "P2015", "P2009", "P0107", "P0069", "P0089", "P0406",
)

# Exact 8 contiguous runs observed identically in both MASTER_TRAIN_X.xlsx and MASTER_TEST_X.xlsx
VEHICLE_BY_DTC_SIGNATURE: dict[tuple[str, ...], dict[str, Any]] = {
    ("P0403", "P0404", "P2015", "P2009"): {
        "source_vehicle_key": "autosense_kia_sportage_2017",
        "manufacturer": "Kia",
        "model": "Sportage 2.0L Diesel",
        "model_year": 2017,
    },
    ("P0113", "P0102", "P2562"): {
        "source_vehicle_key": "autosense_citroen_berlingo_2014",
        "manufacturer": "Citroen",
        "model": "Berlingo 1.6L Diesel",
        "model_year": 2014,
    },
    ("P0562",): {
        "source_vehicle_key": "autosense_peugeot_2008_2022",
        "manufacturer": "Peugeot",
        "model": "2008 1.5L Diesel",
        "model_year": 2022,
    },
    ("P0107", "P0069", "P0089"): {
        "source_vehicle_key": "autosense_chevrolet_captiva_2011",
        "manufacturer": "Chevrolet",
        "model": "Captiva 2.0L Diesel",
        "model_year": 2011,
    },
    ("P0113", "P0102", "P0234", "P0406"): {
        "source_vehicle_key": "autosense_peugeot_expert_2014",
        "manufacturer": "Peugeot",
        "model": "Expert 2.0L Diesel (idle-only log; README P1351 absent in XLSX)",
        "model_year": 2014,
    },
}


def f_to_c(val: float | None) -> float | None:
    return None if val is None else round((val - 32.0) * (5.0 / 9.0), 4)


def psi_to_kpa(val: float | None) -> float | None:
    return None if val is None else round(val * PSI_TO_KPA, 4)


def lbs_to_gps(val: float | None) -> float | None:
    return None if val is None else round(val * LB_TO_G, 4)


def _to_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def iter_xlsx_rows(xlsx_path: Path) -> Iterator[tuple[int, dict[str, str]]]:
    """Stream rows from sheet1.xml with bounded memory (stdlib only)."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(xlsx_path) as z:
        sst: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            sst_root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in sst_root.findall("m:si", ns):
                sst.append("".join(t.text or "" for t in si.findall(".//m:t", ns)))

        header_map: dict[str, str] = {}
        row_num = 0
        with z.open("xl/worksheets/sheet1.xml") as f:
            for _, elem in ET.iterparse(f, events=("end",)):
                if elem.tag == "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}row":
                    raw_cells: dict[str, str] = {}
                    for c in elem.findall("m:c", ns):
                        ref = c.attrib.get("r", "")
                        col = "".join(ch for ch in ref if ch.isalpha())
                        t = c.attrib.get("t", "")
                        v_el = c.find("m:v", ns)
                        is_el = c.find("m:is/m:t", ns)
                        if t == "s" and v_el is not None and v_el.text is not None:
                            raw_cells[col] = sst[int(v_el.text)]
                        elif t == "inlineStr" and is_el is not None:
                            raw_cells[col] = is_el.text or ""
                        elif v_el is not None and v_el.text is not None:
                            raw_cells[col] = v_el.text
                    if not header_map:
                        header_map = {col: name.strip() for col, name in raw_cells.items() if name and name.strip()}
                    else:
                        row_num += 1
                        record = {name: raw_cells.get(col, "") for col, name in header_map.items()}
                        yield row_num, record
                    elem.clear()


def ensure_autosense_schema(conn: sqlite3.Connection) -> None:
    """Create additive AutoSense tables without modifying existing provider schemas."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS autosense_aux_signals (
            source_id INTEGER NOT NULL,
            source_row INTEGER NOT NULL,
            session_id INTEGER NOT NULL,
            control_module_voltage_v REAL,
            barometric_pressure_kpa REAL,
            fuel_rail_pressure_kpa REAL,
            raw_imperial_json TEXT NOT NULL,
            PRIMARY KEY (source_id, source_row),
            FOREIGN KEY (source_id) REFERENCES source_files(source_id),
            FOREIGN KEY (session_id) REFERENCES recording_sessions(session_id)
        ) WITHOUT ROWID;

        CREATE TABLE IF NOT EXISTS autosense_dtc_labels (
            source_id INTEGER NOT NULL,
            source_row INTEGER NOT NULL,
            session_id INTEGER NOT NULL,
            vehicle_id INTEGER NOT NULL,
            official_split TEXT NOT NULL,
            contiguous_run_index INTEGER NOT NULL,
            operating_mode_code INTEGER,
            has_active_dtc INTEGER NOT NULL,
            dtc_signature TEXT NOT NULL,
            dtc_json TEXT NOT NULL,
            PRIMARY KEY (source_id, source_row),
            FOREIGN KEY (source_id) REFERENCES source_files(source_id),
            FOREIGN KEY (session_id) REFERENCES recording_sessions(session_id),
            FOREIGN KEY (vehicle_id) REFERENCES vehicles(vehicle_id)
        ) WITHOUT ROWID;
        """
    )
    conn.commit()


def _register_autosense_metadata(conn: sqlite3.Connection, data_dir: Path) -> dict[str, int]:
    """Register AutoSense dataset, source files, signal defs/mappings, and return source_ids."""
    conn.execute(
        """
        INSERT INTO datasets (dataset_id, description, license_status)
        VALUES (?, ?, ?)
        ON CONFLICT(dataset_id) DO UPDATE SET
            description = excluded.description,
            license_status = excluded.license_status
        """,
        (
            "AutoSense",
            "AutoSense-Data (Lounis, Mekki & Hadjab, Figshare 10.6084/m9.figshare.35212381.v1): 8 diesel vehicles via ANCEL ELITE 610 with manually documented DTC-associated labels. Units verified against bundled FILE.cbf headers (degF, psi, lb/s, km/h).",
            "CC BY 4.0 (per README.md & Figshare description; structured API license field null)",
        ),
    )

    files_spec = [
        ("data/raw/autosense/MASTER_TRAIN_X.xlsx", "xlsx", 118477, 0),
        ("data/raw/autosense/MASTER_TEST_X.xlsx", "xlsx", 33838, 0),
        ("data/raw/autosense/FILE.cbf", "cbf", 6012, 0),
    ]
    source_ids: dict[str, int] = {}
    for rel_path, fmt, prof_rows, ovl in files_spec:
        full = data_dir / Path(rel_path).name
        if not full.exists():
            continue
        conn.execute(
            """
            INSERT INTO source_files (dataset_id, source_path, file_format, profiled_rows, overlapping_capture)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(dataset_id, source_path) DO UPDATE SET
                profiled_rows = excluded.profiled_rows
            """,
            ("AutoSense", rel_path, fmt, prof_rows, ovl),
        )
        sid = conn.execute(
            "SELECT source_id FROM source_files WHERE dataset_id='AutoSense' AND source_path=?",
            (rel_path,),
        ).fetchone()[0]
        source_ids[Path(rel_path).name] = int(sid)

    # Extra canonical signal definitions (non-overlapping with obd_adapter_voltage_v!)
    for sig, unit in (
        ("control_module_voltage_v", "V"),
        ("barometric_pressure_kpa", "kPa"),
        ("fuel_rail_pressure_kpa", "kPa"),
    ):
        conn.execute(
            "INSERT OR IGNORE INTO signal_definitions (signal_name, canonical_unit) VALUES (?, ?)",
            (sig, unit),
        )

    mappings = [
        ("engine_rpm", "RPM", 1.0, "documented_cbf_verified"),
        ("vehicle_speed_kmh", "VSS", 1.0, "provisional_mph_scaled_to_kmh"),
        ("coolant_temp_c", "ECT", 5.0 / 9.0, "documented_degF_to_degC"),
        ("intake_air_temp_c", "IAT", 5.0 / 9.0, "documented_degF_to_degC"),
        ("outside_air_temp_c", "AAT", 5.0 / 9.0, "documented_degF_to_degC"),
        ("engine_load_pct", "LOAD_PCT", 1.0, "documented_cbf_verified"),
        ("maf_gps", "MAF", LB_TO_G, "documented_lbs_to_gps"),
        ("manifold_pressure_kpa", "MAP", PSI_TO_KPA, "documented_psi_to_kpa"),
        ("control_module_voltage_v", "VPWR", 1.0, "documented_cbf_verified"),
        ("barometric_pressure_kpa", "BARO", PSI_TO_KPA, "documented_psi_to_kpa"),
        ("fuel_rail_pressure_kpa", "FRP", PSI_TO_KPA, "documented_psi_to_kpa"),
    ]
    for sig, col, factor, status in mappings:
        conn.execute(
            """
            INSERT INTO signal_mappings
                (dataset_id, signal_name, source_column, total_source_rows, numeric_rows,
                 coverage_pct, source_min, source_max, conversion_factor, mapping_status)
            VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)
            ON CONFLICT(dataset_id, signal_name) DO UPDATE SET
                source_column = excluded.source_column,
                conversion_factor = excluded.conversion_factor,
                mapping_status = excluded.mapping_status
            """,
            ("AutoSense", sig, col, 152315, 152315, 100.0, factor, status),
        )
    conn.commit()
    return source_ids


def _get_or_create_vehicle_and_session(
    conn: sqlite3.Connection,
    run_idx: int,
    dtc_sig: tuple[str, ...],
    split_name: str,
    source_id: int,
) -> tuple[int, int]:
    meta = VEHICLE_BY_DTC_SIGNATURE.get(dtc_sig)
    if meta is None:
        v_key = f"autosense_nodtc_run_{run_idx}"
        mfr = "Unknown (one of SsangYong/Peugeot/Ford no-DTC diesel)"
        mdl = f"Unidentified no-DTC diesel vehicle run {run_idx}"
        yr = None
    else:
        v_key = meta["source_vehicle_key"]
        mfr = meta["manufacturer"]
        mdl = meta["model"]
        yr = meta["model_year"]

    conn.execute(
        """
        INSERT INTO vehicles (dataset_id, source_vehicle_key, manufacturer, model, model_year, fuel_type, powertrain_type)
        VALUES ('AutoSense', ?, ?, ?, ?, 'Diesel', 'ICE')
        ON CONFLICT(dataset_id, source_vehicle_key) DO NOTHING
        """,
        (v_key, mfr, mdl, yr),
    )
    vid = int(
        conn.execute(
            "SELECT vehicle_id FROM vehicles WHERE dataset_id='AutoSense' AND source_vehicle_key=?",
            (v_key,),
        ).fetchone()[0]
    )

    s_key = f"{v_key}_{split_name}"
    conn.execute(
        """
        INSERT INTO recording_sessions (dataset_id, vehicle_id, source_session_key, capture_type, start_timestamp_us, end_timestamp_us)
        VALUES ('AutoSense', ?, ?, ?, NULL, NULL)
        ON CONFLICT(dataset_id, source_session_key) DO NOTHING
        """,
        (vid, s_key, f"autosense_diesel_{split_name}"),
    )
    sid = int(
        conn.execute(
            "SELECT session_id FROM recording_sessions WHERE dataset_id='AutoSense' AND source_session_key=?",
            (s_key,),
        ).fetchone()[0]
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO session_sources (session_id, source_id, source_role)
        VALUES (?, ?, 'primary_telemetry')
        """,
        (sid, source_id),
    )
    return vid, sid


def ingest_autosense_file(
    conn: sqlite3.Connection,
    source_id: int,
    xlsx_path: Path,
    split_name: str,
    max_rows: int | None = None,
    batch_size: int = 4000,
) -> dict[str, Any]:
    rows_read = 0
    rows_inserted = 0
    prev_sig: tuple[str, ...] | None = None
    run_idx = 0
    cur_vid = 0
    cur_sid = 0

    tel_batch: list[tuple[Any, ...]] = []
    aux_batch: list[tuple[Any, ...]] = []
    dtc_batch: list[tuple[Any, ...]] = []

    def _flush() -> int:
        if not tel_batch:
            return 0
        cur_before = conn.total_changes
        conn.executemany(
            """
            INSERT OR IGNORE INTO telemetry (
                source_id, source_row, session_id,
                timestamp_utc_us, relative_time_ms, original_timestamp,
                engine_rpm, vehicle_speed_kmh, coolant_temp_c, intake_air_temp_c,
                outside_air_temp_c, engine_load_pct, maf_gps, manifold_pressure_kpa
            ) VALUES (?, ?, ?, NULL, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            tel_batch,
        )
        inserted = conn.total_changes - cur_before
        conn.executemany(
            """
            INSERT OR IGNORE INTO autosense_aux_signals (
                source_id, source_row, session_id,
                control_module_voltage_v, barometric_pressure_kpa, fuel_rail_pressure_kpa,
                raw_imperial_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            aux_batch,
        )
        conn.executemany(
            """
            INSERT OR IGNORE INTO autosense_dtc_labels (
                source_id, source_row, session_id, vehicle_id,
                official_split, contiguous_run_index, operating_mode_code,
                has_active_dtc, dtc_signature, dtc_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            dtc_batch,
        )
        tel_batch.clear()
        aux_batch.clear()
        dtc_batch.clear()
        return inserted

    try:
        for row_num, rec in iter_xlsx_rows(xlsx_path):
            if max_rows is not None and rows_read >= max_rows:
                break
            rows_read += 1

            dtc_flags = {c: (1 if (_to_float(rec.get(c)) or 0.0) > 0.0 else 0) for c in DTC_COLS}
            sig_tuple = tuple(c for c in DTC_COLS if dtc_flags[c] == 1)
            active_non_p0000 = [c for c in sig_tuple if c != "P0000"]
            has_active_dtc = 1 if active_non_p0000 else 0

            if sig_tuple != prev_sig:
                run_idx += 1
                prev_sig = sig_tuple
                cur_vid, cur_sid = _get_or_create_vehicle_and_session(
                    conn, run_idx, sig_tuple, split_name, source_id
                )

            rpm = _to_float(rec.get("RPM"))
            vss = _to_float(rec.get("VSS"))
            ect_f = _to_float(rec.get("ECT"))
            iat_f = _to_float(rec.get("IAT"))
            aat_f = _to_float(rec.get("AAT"))
            load = _to_float(rec.get("LOAD_PCT"))
            maf_lbs = _to_float(rec.get("MAF"))
            map_psi = _to_float(rec.get("MAP"))
            baro_psi = _to_float(rec.get("BARO"))
            frp_psi = _to_float(rec.get("FRP"))
            vpwr = _to_float(rec.get("VPWR"))
            mode_f = _to_float(rec.get("Mode"))

            tel_batch.append((
                source_id, row_num, cur_sid,
                rpm, vss, f_to_c(ect_f), f_to_c(iat_f),
                f_to_c(aat_f), load, lbs_to_gps(maf_lbs), psi_to_kpa(map_psi),
            ))
            raw_json = json.dumps({
                "ECT_degF": ect_f,
                "IAT_degF": iat_f,
                "AAT_degF": aat_f,
                "MAP_psi": map_psi,
                "BARO_psi": baro_psi,
                "FRP_psi": frp_psi,
                "MAF_lbs": maf_lbs,
                "VSS_kmh_from_mph": vss,
                "VPWR_v": vpwr,
            })
            aux_batch.append((
                source_id, row_num, cur_sid,
                vpwr, psi_to_kpa(baro_psi), psi_to_kpa(frp_psi),
                raw_json,
            ))
            dtc_batch.append((
                source_id, row_num, cur_sid, cur_vid,
                split_name, run_idx, int(mode_f) if mode_f is not None else None,
                has_active_dtc,
                ",".join(sig_tuple) if sig_tuple else "NONE",
                json.dumps(dtc_flags),
            ))

            if len(tel_batch) >= batch_size:
                rows_inserted += _flush()
                conn.commit()

        rows_inserted += _flush()
        status = "complete" if max_rows is None else "sampled"
        conn.execute(
            """
            INSERT INTO ingestion_progress
                (source_id, dataset_id, target_table, policy_version, rows_read,
                 rows_inserted, issues_logged, status, error_message, updated_at)
            VALUES (?, 'AutoSense', 'telemetry', 1, ?, ?, 0, ?, NULL, ?)
            ON CONFLICT(source_id) DO UPDATE SET
                rows_read = excluded.rows_read,
                rows_inserted = excluded.rows_inserted,
                status = excluded.status,
                updated_at = excluded.updated_at
            """,
            (source_id, rows_read, rows_inserted, status, datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    return {
        "file": xlsx_path.name,
        "source_id": source_id,
        "split": split_name,
        "rows_read": rows_read,
        "rows_inserted": rows_inserted,
        "contiguous_runs": run_idx,
        "status": "complete" if max_rows is None else "sampled",
    }


def ingest_autosense(
    conn: sqlite3.Connection,
    data_dir: Path = AUTOSENSE_DIR,
    max_rows_per_file: int | None = None,
) -> dict[str, Any]:
    ensure_autosense_schema(conn)
    source_ids = _register_autosense_metadata(conn, data_dir)
    results = []
    for fname, split_name in (
        ("MASTER_TRAIN_X.xlsx", "train"),
        ("MASTER_TEST_X.xlsx", "test"),
    ):
        fpath = data_dir / fname
        if fpath.exists() and fname in source_ids:
            results.append(
                ingest_autosense_file(
                    conn, source_ids[fname], fpath, split_name, max_rows=max_rows_per_file
                )
            )
    if "FILE.cbf" in source_ids:
        conn.execute(
            """
            INSERT INTO ingestion_progress
                (source_id, dataset_id, target_table, policy_version, rows_read,
                 rows_inserted, issues_logged, status, error_message, updated_at)
            VALUES (?, 'AutoSense', 'metadata_cbf_reference', 1, 6012, 0, 0, 'metadata_only', NULL, ?)
            ON CONFLICT(source_id) DO NOTHING
            """,
            (source_ids["FILE.cbf"], datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
    return {"dataset": "AutoSense", "results": results, "source_ids": source_ids}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    conn = sqlite3.connect(str(DEFAULT_DB))
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    try:
        out = ingest_autosense(conn)
        print(json.dumps(out, indent=2))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
