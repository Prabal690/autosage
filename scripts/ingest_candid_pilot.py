import csv
import sqlite3
import hashlib

from decimal import Decimal
from pathlib import Path

from inspect_can_frames import parse_can_frame


PROJECT_ROOT = Path(__file__).resolve().parent.parent

METADATA_DIR = PROJECT_ROOT / "data" / "metadata"

SCHEMA_FILE = (
    PROJECT_ROOT
    / "database"
    / "candid_schema.sql"
)

DATABASE_FILE = (
    PROJECT_ROOT
    / "database"
    / "research"
    / "candid_research.db"
)

CAN_FILE = (
    PROJECT_ROOT
    / "data"
    / "raw"
    / "candid"
    / "1"
    / "brakes"
    / "1_brakes_CAN.log"
)

CAPTURE_ID = "1_brakes_standard"

BATCH_SIZE = 5000


def read_csv(file_path):

    with file_path.open(
        encoding="utf-8",
        newline=""
    ) as file:

        return list(csv.DictReader(file))


def ingest_metadata(connection):

    vehicles = read_csv(
        METADATA_DIR / "candid_vehicles.csv"
    )

    captures = read_csv(
        METADATA_DIR / "candid_captures.csv"
    )

    interruptions = read_csv(
        METADATA_DIR / "candid_interruptions.csv"
    )

    connection.executemany(
        """
        INSERT INTO vehicles VALUES (
            :vehicle_id,
            :make,
            :model,
            :year,
            :fuel_type,
            :transmission,
            :start_type
        )
        ON CONFLICT(vehicle_id) DO NOTHING
        """,
        vehicles
    )

    connection.executemany(
        """
        INSERT INTO capture_sessions VALUES (
            :capture_id,
            :vehicle_id,
            :capture_type,
            :metadata_capture_type,
            :variant,
            :description,
            :duration_reported_seconds,
            :fuel_level_reported,
            :odometer_reported,
            :outside_temperature_c,
            :road_conditions,
            :source_file
        )
        ON CONFLICT(capture_id) DO NOTHING
        """,
        captures
    )

    interruption_records = []

    for row in interruptions:

        interruption_records.append(
            (
                row["interruption_id"],
                row["vehicle_id"],
                row["capture_type"],

                int(
                    Decimal(row["start_timestamp"])
                    * 1_000_000
                ),

                int(
                    Decimal(row["end_timestamp"])
                    * 1_000_000
                )
            )
        )

    connection.executemany(
        """
        INSERT INTO recording_interruptions
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(interruption_id) DO NOTHING
        """,
        interruption_records
    )

    print("Vehicle metadata imported.")
    print("Capture metadata imported.")
    print("Interruption metadata imported.")


def ingest_can_frames(connection):

    relative_path = CAN_FILE.relative_to(
        PROJECT_ROOT
    ).as_posix()

    # Identify the original file by its SHA-256 checksum.
    with CAN_FILE.open("rb") as file:

        checksum = hashlib.file_digest(
            file,
            "sha256"
        ).hexdigest()

    existing = connection.execute(
        """
        SELECT source_id, file_sha256
        FROM can_log_files
        WHERE relative_path = ?
        """,
        (relative_path,)
    ).fetchone()

    if existing:

        if existing[1] != checksum:

            raise ValueError(
                "Source file has changed since import."
            )

        print("CAN file already imported.")

        return existing[0]

    cursor = connection.execute(
        """
        INSERT INTO can_log_files (
            capture_id,
            relative_path,
            file_sha256
        )
        VALUES (?, ?, ?)
        """,
        (
            CAPTURE_ID,
            relative_path,
            checksum
        )
    )

    source_id = cursor.lastrowid

    batch = []

    total_frames = 0

    insert_query = """
        INSERT INTO can_frames VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?
        )
    """

    with CAN_FILE.open(
        encoding="utf-8"
    ) as file:

        for line_number, line in enumerate(
            file,
            start=1
        ):

            frame = parse_can_frame(
                line,
                line_number
            )

            batch.append(
                (
                    source_id,
                    frame["line_number"],
                    frame["timestamp_us"],
                    frame["interface"],
                    frame["can_id"],
                    int(frame["is_extended"]),
                    frame["data_length"],
                    frame["payload"]
                )
            )

            total_frames += 1

            if len(batch) >= BATCH_SIZE:

                connection.executemany(
                    insert_query,
                    batch
                )

                batch.clear()

        if batch:

            connection.executemany(
                insert_query,
                batch
            )

    print("CAN frames imported:", total_frames)

    return source_id


def main():

    DATABASE_FILE.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    connection = sqlite3.connect(
        DATABASE_FILE
    )

    try:

        connection.execute(
            "PRAGMA foreign_keys = ON"
        )

        connection.executescript(
            SCHEMA_FILE.read_text(
                encoding="utf-8"
            )
        )

        # A failed import rolls back the data transaction.
        with connection:

            ingest_metadata(connection)

            source_id = ingest_can_frames(
                connection
            )

            count, unique_ids = connection.execute(
                """
                SELECT
                    COUNT(*),
                    COUNT(DISTINCT can_id)
                FROM can_frames
                WHERE source_id = ?
                """,
                (source_id,)
            ).fetchone()

            if count != 193889:

                raise ValueError(
                    f"Unexpected frame count: {count}"
                )

        print("\n===== DATABASE VALIDATION =====")

        print("Stored CAN frames:", count)

        print("Unique CAN IDs:", unique_ids)

        print(
            "Database integrity:",
            connection.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0]
        )

        print(
            "Foreign-key violations:",
            len(
                connection.execute(
                    "PRAGMA foreign_key_check"
                ).fetchall()
            )
        )

        print("\nDatabase location:")

        print(DATABASE_FILE)

    finally:

        connection.close()


if __name__ == "__main__":
    main()