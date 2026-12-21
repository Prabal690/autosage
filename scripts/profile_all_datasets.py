import json
import math
import re
import tempfile
import zipfile
import xml.etree.ElementTree as ET

from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
import py7zr


# ==========================================================
# CONFIGURATION
# ==========================================================

ROOT = Path(__file__).resolve().parents[1]

OUTPUT = ROOT / "data" / "metadata" / "inspection"

OUTPUT.mkdir(parents=True, exist_ok=True)

CHUNK_SIZE = 50_000

VED_DIR = ROOT / "data" / "raw" / "ved"

CANDID_DIR = ROOT / "data" / "raw" / "candid"

OPEL_DIR = ROOT / "data" / "opel_peugeot" / "archive"

CORSA_ARCHIVE = ROOT / "data" / "unverified" / "archive (1).zip"


FILE_REPORT = []
COLUMN_REPORT = []
CATEGORY_REPORT = []
CAN_REPORT = []
DOCUMENT_REPORT = []


CATEGORICAL_COLUMNS = {
    "roadsurface",
    "traffic",
    "drivingstyle",
    "action",
    "vehicle type",
    "enginetype",
    "engine_status",
    "obd_status",
}


# Classical CAN frame format.
CAN_PATTERN = re.compile(
    rb"^\((\d+)\.(\d{1,6})\)\s+(\S+)\s+"
    rb"([0-9A-Fa-f]{3}|[0-9A-Fa-f]{8})"
    rb"#([0-9A-Fa-f]*)$"
)


# ==========================================================
# REPORT EXPORT
# ==========================================================

def save_reports():

    reports = {
        "file_profiles.csv": FILE_REPORT,
        "column_profiles.csv": COLUMN_REPORT,
        "category_profiles.csv": CATEGORY_REPORT,
        "can_id_profiles.csv": CAN_REPORT,
        "document_profiles.csv": DOCUMENT_REPORT,
    }

    for filename, records in reports.items():

        if records:
            pd.DataFrame(records).to_csv(
                OUTPUT / filename,
                index=False,
            )


# ==========================================================
# NUMERICAL STATISTICS
# ==========================================================

def new_statistics():

    return {
        "rows": 0,
        "missing": 0,
        "numeric": 0,
        "text": 0,
        "non_finite": 0,
        "min": float("inf"),
        "max": float("-inf"),
        "mean": 0.0,
        "m2": 0.0,
    }


def update_statistics(stats, series, decimal_comma=False):

    stats["rows"] += len(series)
    stats["missing"] += int(series.isna().sum())

    values = series.astype("string")

    if decimal_comma:

        values = values.str.replace(
            ",",
            ".",
            regex=False,
        )

    numeric = pd.to_numeric(
        values,
        errors="coerce",
    )

    array = numeric.to_numpy(
        dtype="float64",
        na_value=np.nan,
    )

    finite_mask = np.isfinite(array)

    finite = array[finite_mask]

    stats["text"] += int(
        (series.notna() & numeric.isna()).sum()
    )

    stats["non_finite"] += int(
        np.isinf(array).sum()
    )

    n = len(finite)

    if n == 0:
        return

    # Combine chunk statistics without storing all values.
    old_n = stats["numeric"]

    chunk_mean = float(finite.mean())

    chunk_m2 = float(
        np.sum((finite - chunk_mean) ** 2)
    )

    total_n = old_n + n

    delta = chunk_mean - stats["mean"]

    stats["m2"] += (
        chunk_m2
        + delta ** 2 * old_n * n / total_n
    )

    stats["mean"] += delta * n / total_n

    stats["numeric"] = total_n

    stats["min"] = min(
        stats["min"],
        float(finite.min()),
    )

    stats["max"] = max(
        stats["max"],
        float(finite.max()),
    )


# ==========================================================
# TABULAR DATA INSPECTION
# ==========================================================

def inspect_table(dataset, source, chunks):

    statistics = {}
    categories = {}

    total_rows = 0

    for chunk in chunks:

        total_rows += len(chunk)

        for column in chunk.columns:

            column = str(column)

            series = chunk[column]

            if column not in statistics:

                statistics[column] = new_statistics()

            update_statistics(
                statistics[column],
                series,
                decimal_comma=(dataset == "Opel_Peugeot"),
            )

            if column.lower() in CATEGORICAL_COLUMNS:

                if column not in categories:
                    categories[column] = Counter()

                counts = (
                    series.dropna()
                    .astype(str)
                    .value_counts()
                )

                categories[column].update(
                    counts.to_dict()
                )

    # Generate one profile per column.
    for column, stats in statistics.items():

        n = stats["numeric"]

        if n > 0 and stats["text"] == 0:
            inferred_type = "numeric"

        elif n > 0 and stats["text"] > 0:
            inferred_type = "mixed"

        elif stats["text"] > 0:
            inferred_type = "text"

        else:
            inferred_type = "empty_or_non_finite"

        COLUMN_REPORT.append({

            "dataset": dataset,
            "source": source,
            "column": column,
            "inferred_type": inferred_type,

            "rows": stats["rows"],
            "missing_count": stats["missing"],

            "missing_percent": (
                round(
                    stats["missing"] / stats["rows"] * 100,
                    4,
                )
                if stats["rows"] else None
            ),

            "numeric_count": n,
            "text_count": stats["text"],
            "non_finite_count": stats["non_finite"],

            "min": stats["min"] if n else None,
            "max": stats["max"] if n else None,
            "mean": stats["mean"] if n else None,

            "std": (
                math.sqrt(max(0.0, stats["m2"]) / (n - 1))
                if n > 1 else None
            ),
        })

    for column, counts in categories.items():

        for category, count in counts.items():

            CATEGORY_REPORT.append({
                "dataset": dataset,
                "source": source,
                "column": column,
                "category": category,
                "count": count,
                "percentage": round(
                    count / total_rows * 100,
                    4,
                ) if total_rows else None,
            })

    return {
        "rows": total_rows,
        "columns": len(statistics),
        "missing_cells": sum(
            stats["missing"]
            for stats in statistics.values()
        ),
    }


# ==========================================================
# CAN LOG INSPECTION
# ==========================================================

def inspect_can(path, source):

    valid_frames = 0
    invalid_frames = 0
    out_of_order = 0

    min_timestamp = None
    max_timestamp = None
    previous_timestamp = None

    can_ids = Counter()
    payload_lengths = Counter()

    with path.open("rb") as file:

        for line in file:

            match = CAN_PATTERN.fullmatch(
                line.strip()
            )

            if match is None:

                invalid_frames += 1
                continue

            seconds, fraction, interface, can_id, payload = (
                match.groups()
            )

            numeric_id = int(can_id, 16)

            if (
                len(payload) % 2 != 0
                or len(payload) > 16
                or numeric_id > 0x1FFFFFFF
                or (len(can_id) == 3 and numeric_id > 0x7FF)
            ):

                invalid_frames += 1
                continue

            # Exact timestamp in integer microseconds.
            timestamp = (
                int(seconds) * 1_000_000
                + int(fraction.ljust(6, b"0"))
            )

            if min_timestamp is None:

                min_timestamp = timestamp
                max_timestamp = timestamp

            min_timestamp = min(
                min_timestamp,
                timestamp,
            )

            max_timestamp = max(
                max_timestamp,
                timestamp,
            )

            if (
                previous_timestamp is not None
                and timestamp < previous_timestamp
            ):

                out_of_order += 1

            previous_timestamp = timestamp

            can_ids[
                (
                    interface.decode(),
                    can_id.decode().upper(),
                )
            ] += 1

            payload_lengths[len(payload) // 2] += 1

            valid_frames += 1

    duration = (
        (max_timestamp - min_timestamp) / 1_000_000
        if valid_frames else 0
    )

    for (interface, can_id), count in can_ids.items():

        CAN_REPORT.append({
            "dataset": "CANdid",
            "source": source,
            "interface": interface,
            "can_id_hex": can_id,
            "can_id_decimal": int(can_id, 16),
            "frame_count": count,
            "average_frames_per_second": (
                round(count / duration, 4)
                if duration > 0 else None
            ),
        })

    return {

        "rows": valid_frames + invalid_frames,

        "valid_frames": valid_frames,
        "invalid_or_unsupported_frames": invalid_frames,

        "unique_interface_can_ids": len(can_ids),

        "out_of_order_frames": out_of_order,

        "duration_seconds": duration,

        "payload_length_distribution": json.dumps(
            dict(sorted(payload_lengths.items()))
        ),

        # Continuous captures may overlap other logs.
        "overlapping_capture": (
            "continuous" in path.name.lower()
        ),
    }


# ==========================================================
# METADATA AND DOCUMENT INSPECTION
# ==========================================================

def inspect_document(dataset, source, handle, extension):

    content = (
        handle.read_bytes()
        if isinstance(handle, Path)
        else handle.read()
    )

    text = content.decode("utf-8-sig")

    result = {
        "dataset": dataset,
        "source": source,
        "format": extension,
        "size_bytes": len(content),
    }

    if extension == ".json":

        obj = json.loads(text)

        result["json_type"] = type(obj).__name__

        if isinstance(obj, dict):

            result["record_count"] = len(obj)

            result["top_level_keys"] = json.dumps(
                list(obj.keys())
            )

        elif isinstance(obj, list):

            result["record_count"] = len(obj)

    elif extension == ".xml":

        tree = ET.fromstring(text)

        result["root_element"] = tree.tag

        result["element_count"] = sum(
            1 for _ in tree.iter()
        )

    else:

        result["line_count"] = len(text.splitlines())

    DOCUMENT_REPORT.append(result)

    return {}


# ==========================================================
# AUTOMATIC FILE TYPE SELECTION
# ==========================================================

def inspect_file(dataset, source, handle, filename):

    print(f"Inspecting [{dataset}] {source}", flush=True)

    extension = Path(filename).suffix.lower()

    name = filename.lower()

    record = {
        "dataset": dataset,
        "source": source,
        "format": extension,
    }

    try:

        if extension == ".csv":

            chunks = pd.read_csv(
                handle,
                sep=";" if dataset == "Opel_Peugeot" else ",",
                dtype="string",
                chunksize=CHUNK_SIZE,
                on_bad_lines="error",
            )

            record.update(
                inspect_table(dataset, source, chunks)
            )

        elif extension == ".xlsx":

            sheets = pd.read_excel(
                handle,
                sheet_name=None,
                dtype="string",
            )

            sheet_rows = 0

            for sheet_name, df in sheets.items():

                inspect_table(
                    dataset,
                    f"{source}::{sheet_name}",
                    [df],
                )

                sheet_rows += len(df)

            record["rows"] = sheet_rows

            record["sheets"] = len(sheets)

        elif extension == ".log" and "_can" in name:

            record.update(
                inspect_can(handle, source)
            )

        elif extension == ".log" and "_gps" in name:

            chunks = pd.read_csv(
                handle,
                header=None,
                names=[
                    "timestamp_s",
                    "latitude_deg",
                    "longitude_deg",
                    "altitude_m",
                ],
                dtype="string",
                chunksize=CHUNK_SIZE,
            )

            record.update(
                inspect_table(dataset, source, chunks)
            )

        elif extension == ".log" and "_annot" in name:

            chunks = pd.read_csv(
                handle,
                header=None,
                names=["timestamp_s", "action"],
                dtype="string",
                chunksize=CHUNK_SIZE,
            )

            record.update(
                inspect_table(dataset, source, chunks)
            )

        elif extension in {".json", ".md", ".xml", ".txt"}:

            record.update(
                inspect_document(
                    dataset,
                    source,
                    handle,
                    extension,
                )
            )

        else:

            record["status"] = "unsupported"

            FILE_REPORT.append(record)

            return

        record["status"] = "success"

    except Exception as error:

        record["status"] = "error"

        record["error"] = str(error)

        print(f"  ERROR: {error}")

    FILE_REPORT.append(record)


# ==========================================================
# OPEL / PEUGEOT
# ==========================================================

def inspect_opel_peugeot():

    for path in sorted(OPEL_DIR.glob("*.csv")):

        inspect_file(
            "Opel_Peugeot",
            path.relative_to(ROOT).as_posix(),
            path,
            path.name,
        )


# ==========================================================
# VED
# ==========================================================

def inspect_ved():

    for path in sorted(VED_DIR.glob("*.xlsx")):

        inspect_file(
            "VED",
            path.relative_to(ROOT).as_posix(),
            path,
            path.name,
        )

    for archive_path in sorted(VED_DIR.glob("*.7z")):

        print(f"\nExtracting temporarily: {archive_path.name}")

        # Only one archive is extracted at a time.
        # Temporary copies are automatically removed.
        with tempfile.TemporaryDirectory(
            prefix="ved_",
            dir=OUTPUT,
        ) as temporary_directory:

            with py7zr.SevenZipFile(
                archive_path,
                mode="r",
            ) as archive:

                members = [
                    member.filename
                    for member in archive.list()
                    if not member.is_directory
                ]

                # Accept the expected flat VED CSV filenames.
                for member in members:

                    if not re.fullmatch(
                        r"VED_[A-Za-z0-9_]+\.csv",
                        member,
                    ):

                        raise ValueError(
                            f"Unexpected archive member: {member}"
                        )

                archive.extractall(
                    path=temporary_directory
                )

            for member in sorted(members):

                path = Path(temporary_directory) / member

                source = (
                    f"{archive_path.relative_to(ROOT).as_posix()}"
                    f"!{member}"
                )

                inspect_file(
                    "VED",
                    source,
                    path,
                    path.name,
                )


# ==========================================================
# OPEL CORSA D
# ==========================================================

def inspect_corsa():

    with zipfile.ZipFile(CORSA_ARCHIVE) as archive:

        for member in archive.infolist():

            if member.is_dir():
                continue

            source = (
                f"{CORSA_ARCHIVE.relative_to(ROOT).as_posix()}"
                f"!{member.filename}"
            )

            # Read directly from ZIP without permanently
            # extracting its contents.
            with archive.open(member) as file:

                inspect_file(
                    "Opel_Corsa_D",
                    source,
                    file,
                    Path(member.filename).name,
                )


# ==========================================================
# CANDID
# ==========================================================

def inspect_candid():

    for path in sorted(CANDID_DIR.rglob("*")):

        if not path.is_file():
            continue

        inspect_file(
            "CANdid",
            path.relative_to(ROOT).as_posix(),
            path,
            path.name,
        )


# ==========================================================
# MAIN PROGRAM
# ==========================================================

def main():

    print("===== AUTOSAGE UNIFIED DATA PROFILER =====")

    required_sources = [
        VED_DIR,
        CANDID_DIR,
        OPEL_DIR,
        CORSA_ARCHIVE,
    ]

    for source in required_sources:

        if not source.exists():

            raise FileNotFoundError(
                f"Required dataset not found: {source}"
            )

    providers = [

        ("Opel_Peugeot", inspect_opel_peugeot),
        ("VED", inspect_ved),
        ("Opel_Corsa_D", inspect_corsa),
        ("CANdid", inspect_candid),

    ]

    for dataset, inspector in providers:

        print(f"\n===== {dataset} =====")

        try:

            inspector()

        except Exception as error:

            FILE_REPORT.append({
                "dataset": dataset,
                "source": "provider_inspection",
                "status": "error",
                "error": str(error),
            })

            print(f"Provider error: {error}")

        finally:

            # Preserve completed reports after each provider.
            save_reports()

    summary = pd.DataFrame(FILE_REPORT)

    print("\n===== FINAL INSPECTION SUMMARY =====")

    print(
        summary.groupby(
            ["dataset", "status"]
        ).size().to_string()
    )

    print(f"\nRecords in file report: {len(FILE_REPORT)}")

    print(f"Column profiles: {len(COLUMN_REPORT)}")

    print(f"Category profiles: {len(CATEGORY_REPORT)}")

    print(f"CAN ID profiles: {len(CAN_REPORT)}")

    print(f"Document profiles: {len(DOCUMENT_REPORT)}")

    print(f"\nReports saved in:\n{OUTPUT}")


if __name__ == "__main__":

    main()