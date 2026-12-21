import csv
import json
from decimal import Decimal
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent

INPUT_FILE = (
    PROJECT_ROOT
    / "data"
    / "raw"
    / "candid"
    / "interrupts.json"
)

OUTPUT_FILE = (
    PROJECT_ROOT
    / "data"
    / "metadata"
    / "candid_interruptions.csv"
)


def main():

    with INPUT_FILE.open(
        encoding="utf-8"
    ) as file:

        interruptions = json.load(
            file,
            parse_float=Decimal
        )

    records = []
    total_duration = Decimal("0")

    for vehicle_id, intervals in interruptions.items():

        for index, interval in enumerate(
            intervals,
            start=1
        ):

            start_time, end_time = interval

            duration = end_time - start_time

            if duration < 0:
                raise ValueError(
                    "Invalid interruption interval"
                )

            record = {
                "interruption_id":
                    f"{vehicle_id}_{index}",

                "vehicle_id": vehicle_id,

                "capture_type": "driving",

                "start_timestamp": str(start_time),

                "end_timestamp": str(end_time),

                "duration_seconds": str(duration),

                "event_type": "recording_interruption"
            }

            records.append(record)

            total_duration += duration

    OUTPUT_FILE.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    fieldnames = [
        "interruption_id",
        "vehicle_id",
        "capture_type",
        "start_timestamp",
        "end_timestamp",
        "duration_seconds",
        "event_type"
    ]

    with OUTPUT_FILE.open(
        "w",
        newline="",
        encoding="utf-8"
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames
        )

        writer.writeheader()
        writer.writerows(records)

    print("===== CANdid INTERRUPTION ANALYSIS =====")

    print("Total vehicles:", len(interruptions))

    print("Total interruptions:", len(records))

    print(
        f"Total duration: {total_duration:.6f} seconds"
    )

    print("\nOutput file:")
    print(OUTPUT_FILE)


if __name__ == "__main__":
    main()