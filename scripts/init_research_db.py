import csv
import sqlite3

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

DB_PATH = (
    ROOT
    / "database"
    / "research"
    / "autosage_research.db"
)

SCHEMA_PATH = (
    ROOT
    / "database"
    / "schema"
    / "research_schema.sql"
)

REGISTRY_PATH = (
    ROOT
    / "data"
    / "metadata"
    / "signal_registry.csv"
)

FILE_PROFILE_PATH = (
    ROOT
    / "data"
    / "metadata"
    / "inspection"
    / "file_profiles.csv"
)


DATASETS = [

    (
        "VED",
        "Vehicle Energy Dataset",
        "Apache-2.0 upstream",
    ),

    (
        "Opel_Peugeot",
        "Driving style and vehicle telemetry",
        "Unconfirmed",
    ),

    (
        "Opel_Corsa_D",
        "Opel Corsa D CAN and OBD data",
        "Unconfirmed",
    ),

    (
        "CANdid",
        "Multi-vehicle CAN communication dataset",
        "CC BY 4.0",
    ),
]


def optional_float(value):

    if value is None or value.strip() == "":
        return None

    return float(value)


def optional_int(value):

    if value is None or value.strip() == "":
        return None

    return int(float(value))


def register_datasets(connection):

    connection.executemany(
        """
        INSERT OR IGNORE INTO datasets (
            dataset_id,
            description,
            license_status
        )
        VALUES (?, ?, ?)
        """,
        DATASETS,
    )


def register_source_files(connection):

    with FILE_PROFILE_PATH.open(
        encoding="utf-8",
        newline="",
    ) as file:

        reader = csv.DictReader(file)

        records = []

        for row in reader:

            if row["status"] != "success":
                continue

            overlap = (
                row.get("overlapping_capture", "")
                .lower() == "true"
            )

            records.append((

                row["dataset"],
                row["source"],
                row["format"],

                optional_int(row["rows"]),

                int(overlap),

            ))

    connection.executemany(
        """
        INSERT OR IGNORE INTO source_files (

            dataset_id,
            source_path,
            file_format,
            profiled_rows,
            overlapping_capture

        )
        VALUES (?, ?, ?, ?, ?)
        """,
        records,
    )


def register_signals(connection):

    with REGISTRY_PATH.open(
        encoding="utf-8",
        newline="",
    ) as file:

        reader = csv.DictReader(file)

        rows = list(reader)

    for row in rows:

        connection.execute(
            """
            INSERT OR IGNORE INTO signal_definitions (
                signal_name,
                canonical_unit
            )
            VALUES (?, ?)
            """,
            (
                row["canonical_signal"],
                row["canonical_unit"],
            ),
        )

        connection.execute(
            """
            INSERT OR IGNORE INTO signal_mappings (

                dataset_id,
                signal_name,
                source_column,

                total_source_rows,
                numeric_rows,
                coverage_pct,

                source_min,
                source_max,

                conversion_factor,
                mapping_status

            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (

                row["dataset"],
                row["canonical_signal"],
                row["source_column"] or None,

                optional_int(row["total_source_rows"]),
                optional_int(row["numeric_rows"]),
                optional_float(
                    row["numeric_coverage_pct"]
                ),

                optional_float(row["source_min"]),
                optional_float(row["source_max"]),

                optional_float(
                    row["conversion_factor"]
                ),

                row["mapping_status"],

            ),
        )


def main():

    print("===== AUTOSAGE DATABASE INITIALIZATION =====")

    DB_PATH.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    schema = SCHEMA_PATH.read_text(
        encoding="utf-8"
    )

    connection = sqlite3.connect(DB_PATH)

    try:

        connection.execute(
            "PRAGMA foreign_keys = ON"
        )

        version = connection.execute(
            "PRAGMA user_version"
        ).fetchone()[0]

        if version not in (0, 1):

            raise RuntimeError(
                f"Unsupported database version: {version}"
            )

        connection.executescript(
            "BEGIN;\n" + schema
        )

        register_datasets(connection)

        register_source_files(connection)

        register_signals(connection)

        connection.execute(
            "PRAGMA user_version = 1"
        )

        violations = connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

        if violations:

            raise RuntimeError(
                f"Foreign key violations: {violations}"
            )

        connection.commit()

        print("\nDatabase created successfully.")

        tables = connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
            AND name NOT LIKE 'sqlite_%'
            ORDER BY name
            """
        ).fetchall()

        print("\n===== DATABASE TABLES =====")

        for (table,) in tables:

            safe_table = table.replace('"', '""')

            count = connection.execute(
                f'SELECT COUNT(*) FROM "{safe_table}"'
            ).fetchone()[0]

            print(f"{table:<28} {count:,}")

        integrity = connection.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]

        print(f"\nDatabase integrity: {integrity}")

        print(f"Database location:\n{DB_PATH}")

    except Exception:

        connection.rollback()

        raise

    finally:

        connection.close()


if __name__ == "__main__":

    main()