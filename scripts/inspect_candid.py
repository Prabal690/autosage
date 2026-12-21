import csv
import re
from collections import Counter
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent

DATASET_DIR = PROJECT_ROOT / "data" / "raw" / "candid"

OUTPUT_DIR = PROJECT_ROOT / "data" / "metadata"

OUTPUT_FILE = OUTPUT_DIR / "candid_manifest.csv"


def classify_file(filename):
    """
    Identify the file type and recording variant.
    """

    pattern = r"_(CAN|GPS|annot|meta)(?:_([^\.]+))?\.(log|json)$"

    match = re.search(pattern, filename, re.IGNORECASE)

    if match is None:
        return "unknown", "unknown"

    file_type = match.group(1).lower()
    variant = match.group(2) or "standard"

    return file_type, variant


def main():

    if not DATASET_DIR.is_dir():
        raise FileNotFoundError(
            f"Dataset not found: {DATASET_DIR}"
        )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    records = []
    file_counts = Counter()
    vehicle_ids = set()
    capture_groups = set()

    total_size = 0

    for file in sorted(DATASET_DIR.rglob("*")):

        if not file.is_file():
            continue

        relative_path = file.relative_to(DATASET_DIR)

        if len(relative_path.parts) < 3:
            continue

        vehicle_id = relative_path.parts[0]
        capture_type = relative_path.parts[1]

        file_type, variant = classify_file(file.name)

        size_bytes = file.stat().st_size

        record = {
            "vehicle_id": vehicle_id,
            "capture_type": capture_type,
            "file_name": file.name,
            "file_type": file_type,
            "variant": variant,
            "size_bytes": size_bytes,
            "relative_path": file.relative_to(
                PROJECT_ROOT
            ).as_posix()
        }

        records.append(record)

        vehicle_ids.add(vehicle_id)

        capture_groups.add(
            (vehicle_id, capture_type)
        )

        file_counts[file_type] += 1

        total_size += size_bytes

    fieldnames = [
        "vehicle_id",
        "capture_type",
        "file_name",
        "file_type",
        "variant",
        "size_bytes",
        "relative_path"
    ]

    with OUTPUT_FILE.open(
        "w",
        newline="",
        encoding="utf-8"
    ) as output:

        writer = csv.DictWriter(
            output,
            fieldnames=fieldnames
        )

        writer.writeheader()
        writer.writerows(records)

    print("\n===== CANdid DATASET INVENTORY =====")

    print("Vehicles:", len(vehicle_ids))
    print("Capture folders:", len(capture_groups))
    print("Total files:", len(records))

    size_gib = total_size / (1024 ** 3)

    print(f"Dataset size: {size_gib:.2f} GiB")

    print("\nFile types:")

    for file_type, count in file_counts.items():
        print(f"{file_type}: {count}")

    print("\nManifest saved at:")
    print(OUTPUT_FILE)


if __name__ == "__main__":
    main()