import csv
import json
import re
import sqlite3
import zipfile

from pathlib import Path

import pandas as pd


# ==================================================
# CONFIGURATION
# ==================================================

ROOT = Path(__file__).resolve().parents[1]

DB_PATH = (
    ROOT / "database" / "research"
    / "autosage_research.db"
)

SCHEMA_PATH = (
    ROOT / "database" / "schema"
    / "research_schema.sql"
)

METADATA_DIR = ROOT / "data" / "metadata"

VED_DIR = ROOT / "data" / "raw" / "ved"

CORSA_ARCHIVE = (
    ROOT / "data" / "unverified"
    / "archive (1).zip"
)


# ==================================================
# HELPER FUNCTIONS
# ==================================================

def clean(value):

    if value is None or pd.isna(value):
        return None

    value = str(value).strip()

    return value if value else None


def read_csv_records(path):

    with path.open(
        encoding="utf-8",
        newline="",
    ) as file:

        return list(csv.DictReader(file))


def get_source_id(connection, dataset, source_path):

    result = connection.execute(

        """
        SELECT source_id
        FROM source_files
        WHERE dataset_id = ?
          AND source_path = ?
        """,

        (dataset, source_path),

    ).fetchone()

    return result[0] if result else None


def register_vehicle(
    connection,
    dataset,
    vehicle_key,
    manufacturer=None,
    model=None,
    year=None,
    fuel_type=None,
    powertrain=None,
):

    connection.execute(

        """
        INSERT OR IGNORE INTO vehicles (

            dataset_id,
            source_vehicle_key,
            manufacturer,
            model,
            model_year,
            fuel_type,
            powertrain_type

        )

        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,

        (
            dataset,
            str(vehicle_key),
            manufacturer,
            model,
            year,
            fuel_type,
            powertrain,
        ),

    )

    result = connection.execute(

        """
        SELECT vehicle_id
        FROM vehicles
        WHERE dataset_id = ?
          AND source_vehicle_key = ?
        """,

        (dataset, str(vehicle_key)),

    ).fetchone()

    return result[0]


def register_session(
    connection,
    dataset,
    vehicle_id,
    session_key,
    capture_type,
):

    connection.execute(

        """
        INSERT OR IGNORE INTO recording_sessions (

            dataset_id,
            vehicle_id,
            source_session_key,
            capture_type

        )

        VALUES (?, ?, ?, ?)
        """,

        (
            dataset,
            vehicle_id,
            session_key,
            capture_type,
        ),

    )

    result = connection.execute(

        """
        SELECT session_id, vehicle_id
        FROM recording_sessions
        WHERE dataset_id = ?
          AND source_session_key = ?
        """,

        (dataset, session_key),

    ).fetchone()

    if result[1] != vehicle_id:

        raise ValueError(
            f"Conflicting vehicle for session {session_key}"
        )

    return result[0]


def link_source(
    connection,
    session_id,
    source_id,
    role,
):

    if source_id is None:
        raise ValueError("Source file is not registered")

    connection.execute(

        """
        INSERT OR IGNORE INTO session_sources (

            session_id,
            source_id,
            source_role

        )

        VALUES (?, ?, ?)
        """,

        (session_id, source_id, role),

    )


# ==================================================
# CANDID METADATA
# ==================================================

def register_candid(connection):

    print("\n===== CANDID =====")

    vehicles = read_csv_records(
        METADATA_DIR / "candid_vehicles.csv"
    )

    captures = read_csv_records(
        METADATA_DIR / "candid_captures.csv"
    )

    vehicle_lookup = {}

    # Register all vehicle identities.
    for row in vehicles:

        source_vehicle_key = row["vehicle_id"]

        vehicle_id = register_vehicle(

            connection,

            dataset="CANdid",

            vehicle_key=source_vehicle_key,

            manufacturer=clean(row["make"]),

            model=clean(row["model"]),

            year=(
                int(row["year"])
                if clean(row["year"])
                else None
            ),

            fuel_type=clean(row["fuel_type"]),

        )

        vehicle_lookup[
            source_vehicle_key
        ] = vehicle_id

    # Register recording sessions.
    for row in captures:

        source_vehicle_key = row["vehicle_id"]

        capture_id = row["capture_id"]

        capture_type = row["capture_type"]

        variant = row["variant"]

        session_id = register_session(

            connection,

            dataset="CANdid",

            vehicle_id=vehicle_lookup[
                source_vehicle_key
            ],

            session_key=capture_id,

            capture_type=capture_type,

        )

        metadata_path = row["source_file"]

        metadata_source_id = get_source_id(

            connection,
            "CANdid",
            metadata_path,

        )

        link_source(

            connection,
            session_id,
            metadata_source_id,
            "capture_metadata",

        )

        # Preserve the complete original JSON metadata.
        with (ROOT / metadata_path).open(
            encoding="utf-8-sig"
        ) as file:

            metadata = json.load(file)

        connection.execute(

            """
            INSERT OR IGNORE INTO session_metadata (
                session_id,
                source_id,
                metadata_json
            )
            VALUES (?, ?, ?)
            """,

            (
                session_id,
                metadata_source_id,
                json.dumps(
                    metadata,
                    ensure_ascii=False,
                ),
            ),

        )

        folder = Path(metadata_path).parent

        prefix = (
            f"{source_vehicle_key}_{capture_type}"
        )

        suffix = (
            ""
            if variant == "standard"
            else f"_{variant}"
        )

        # Locate CAN, GPS and event annotations.
        file_types = [

            ("CAN", "primary_can"),

            ("GPS", "gps"),

            ("annot", "annotation"),

        ]

        for file_type, role in file_types:

            filename = (
                f"{prefix}_{file_type}"
                f"{suffix}.log"
            )

            source_path = (
                folder / filename
            ).as_posix()

            source_id = get_source_id(

                connection,
                "CANdid",
                source_path,

            )

            if source_id is not None:

                link_source(

                    connection,
                    session_id,
                    source_id,
                    role,

                )

            elif file_type == "CAN":

                raise FileNotFoundError(
                    source_path
                )

        # Continuous captures are overlapping subsets.
        # Vehicle 2's continuous recording is from pt2.
        if (
            capture_type == "driving"
            and variant in {"standard", "pt2"}
        ):

            continuous_path = (

                folder
                / f"{prefix}_CAN_continuous.log"

            ).as_posix()

            source_id = get_source_id(

                connection,
                "CANdid",
                continuous_path,

            )

            if source_id is not None:

                link_source(

                    connection,
                    session_id,
                    source_id,
                    "overlapping_can",

                )

    print(f"Vehicles registered: {len(vehicles)}")

    print(f"Sessions registered: {len(captures)}")


# ==================================================
# VED STATIC VEHICLE METADATA
# ==================================================

def register_ved(connection):

    print("\n===== VED =====")

    registered_keys = set()

    for path in sorted(VED_DIR.glob("*.xlsx")):

        source_path = path.relative_to(
            ROOT
        ).as_posix()

        source_id = get_source_id(

            connection,
            "VED",
            source_path,

        )

        if source_id is None:

            raise ValueError(
                f"Unregistered source: {source_path}"
            )

        sheets = pd.read_excel(

            path,
            sheet_name=None,
            dtype="string",

        )

        for sheet_name, dataframe in sheets.items():

            for row_number, (_, row) in enumerate(

                dataframe.iterrows(),
                start=2,

            ):

                vehicle_key = clean(row["VehId"])

                if vehicle_key is None:

                    raise ValueError(
                        "Missing VED vehicle identifier"
                    )

                # The worksheets use different columns
                # for the powertrain category.
                powertrain = (
                    clean(row.get("Vehicle Type"))
                    or clean(row.get("EngineType"))
                )

                vehicle_id = register_vehicle(

                    connection,

                    dataset="VED",

                    vehicle_key=vehicle_key,

                    powertrain=powertrain,

                )

                registered_keys.add(vehicle_key)

                # Retain every static metadata feature.
                metadata = {

                    str(column): clean(value)

                    for column, value in row.items()

                }

                connection.execute(

                    """
                    INSERT OR IGNORE INTO vehicle_metadata (

                        vehicle_id,
                        source_id,
                        sheet_name,
                        source_row,
                        metadata_json

                    )
                    VALUES (?, ?, ?, ?, ?)
                    """,

                    (

                        vehicle_id,
                        source_id,
                        sheet_name,
                        row_number,

                        json.dumps(
                            metadata,
                            ensure_ascii=False,
                        ),

                    ),

                )

    print(
        f"Unique vehicle IDs: {len(registered_keys)}"
    )

    print(
        "VED trip sessions will be registered "
        "during telemetry ingestion."
    )


# ==================================================
# OPEL / PEUGEOT METADATA
# ==================================================

def register_opel_peugeot(connection):

    print("\n===== OPEL / PEUGEOT =====")

    sources = connection.execute(

        """
        SELECT source_id, source_path
        FROM source_files
        WHERE dataset_id = 'Opel_Peugeot'
          AND file_format = '.csv'
        """

    ).fetchall()

    for source_id, source_path in sources:

        filename = Path(source_path).stem

        match = re.fullmatch(

            r"(opel_corsa|peugeot_207)_(\d+)",

            filename.lower(),

        )

        if not match:

            raise ValueError(
                f"Unexpected recording: {filename}"
            )

        vehicle_key, recording_number = match.groups()

        if vehicle_key == "opel_corsa":

            manufacturer = "Opel"
            model = "Corsa"

        else:

            manufacturer = "Peugeot"
            model = "207"

        vehicle_id = register_vehicle(

            connection,

            dataset="Opel_Peugeot",

            vehicle_key=vehicle_key,

            manufacturer=manufacturer,

            model=model,

        )

        session_id = register_session(

            connection,

            dataset="Opel_Peugeot",

            vehicle_id=vehicle_id,

            session_key=filename,

            capture_type="driving",

        )

        link_source(

            connection,
            session_id,
            source_id,
            "primary_telemetry",

        )

    print(f"Recordings registered: {len(sources)}")


# ==================================================
# OPEL CORSA D METADATA
# ==================================================

def register_corsa_d(connection):

    print("\n===== OPEL CORSA D =====")

    vehicle_id = register_vehicle(

        connection,

        dataset="Opel_Corsa_D",

        vehicle_key="corsa_d_2012",

        manufacturer="Opel",

        model="Corsa D",

        year=2012,

        fuel_type="Petrol",

    )

    source_path = (

        CORSA_ARCHIVE.relative_to(ROOT).as_posix()
        + "!dataset.csv"

    )

    source_id = get_source_id(

        connection,

        "Opel_Corsa_D",

        source_path,

    )

    if source_id is None:

        raise ValueError(
            "Corsa primary data source not registered"
        )

    segments = set()

    # Read only session-identification columns.
    with zipfile.ZipFile(CORSA_ARCHIVE) as archive:

        with archive.open("dataset.csv") as file:

            chunks = pd.read_csv(

                file,

                usecols=[
                    "segment_id",
                    "segment_file",
                ],

                dtype="string",

                chunksize=100_000,

            )

            for chunk in chunks:

                if chunk.isna().any().any():

                    raise ValueError(
                        "Missing Corsa segment identifier"
                    )

                unique_pairs = chunk.drop_duplicates()

                for segment_id, segment_file in (
                    unique_pairs.itertuples(
                        index=False,
                        name=None,
                    )
                ):

                    segments.add((

                        str(segment_id),

                        str(segment_file),

                    ))

    # A refueling segment may contain multiple files.
    # Preserve both identifiers.
    for segment_id, segment_file in sorted(segments):

        session_key = (
            f"segment:{segment_id}:{segment_file}"
        )

        session_id = register_session(

            connection,

            dataset="Opel_Corsa_D",

            vehicle_id=vehicle_id,

            session_key=session_key,

            capture_type="obd_recording",

        )

        link_source(

            connection,

            session_id,

            source_id,

            "primary_telemetry",

        )

    print(

        f"Unique segment IDs: "

        f"{len({segment_id for segment_id, _ in segments})}"

    )

    print(

        f"Recording sessions registered: {len(segments)}"

    )

    print(
        "Reverse-engineering sessions will be "
        "registered using their original identifiers."
    )


# ==================================================
# VALIDATION AND SUMMARY
# ==================================================

def print_summary(connection):

    print("\n===== VEHICLE SUMMARY =====")

    results = connection.execute(

        """
        SELECT
            dataset_id,
            COUNT(*) AS vehicle_count
        FROM vehicles
        GROUP BY dataset_id
        ORDER BY dataset_id
        """

    ).fetchall()

    for dataset, count in results:

        print(f"{dataset:<20} {count:,}")

    print("\n===== SESSION SUMMARY =====")

    results = connection.execute(

        """
        SELECT
            dataset_id,
            COUNT(*) AS session_count
        FROM recording_sessions
        GROUP BY dataset_id
        ORDER BY dataset_id
        """

    ).fetchall()

    for dataset, count in results:

        print(f"{dataset:<20} {count:,}")

    print("\n===== SOURCE ROLES =====")

    results = connection.execute(

        """
        SELECT
            source_role,
            COUNT(*)
        FROM session_sources
        GROUP BY source_role
        ORDER BY source_role
        """

    ).fetchall()

    for role, count in results:

        print(f"{role:<25} {count:,}")


# ==================================================
# MAIN PROGRAM
# ==================================================

def main():

    if not DB_PATH.exists():

        raise FileNotFoundError(DB_PATH)

    connection = sqlite3.connect(DB_PATH)

    try:

        connection.execute(
            "PRAGMA foreign_keys = ON"
        )

        connection.executescript(

            "BEGIN;\n"

            + SCHEMA_PATH.read_text(

                encoding="utf-8"

            )

        )

        register_candid(connection)

        register_ved(connection)

        register_opel_peugeot(connection)

        register_corsa_d(connection)

        violations = connection.execute(

            "PRAGMA foreign_key_check"

        ).fetchall()

        if violations:

            raise RuntimeError(violations)

        connection.commit()

        print_summary(connection)

        integrity = connection.execute(

            "PRAGMA integrity_check"

        ).fetchone()[0]

        print(f"\nDatabase integrity: {integrity}")

        print("\nMetadata registration completed.")

    except Exception:

        connection.rollback()

        raise

    finally:

        connection.close()


if __name__ == "__main__":

    main()