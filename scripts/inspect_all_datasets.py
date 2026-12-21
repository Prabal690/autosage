import csv
import hashlib
import zipfile

from collections import Counter
from pathlib import Path

import py7zr


PROJECT_ROOT = Path(__file__).resolve().parent.parent

METADATA_DIR = PROJECT_ROOT / "data" / "metadata"

MANIFEST_FILE = METADATA_DIR / "dataset_manifest.csv"

ARCHIVE_MANIFEST = METADATA_DIR / "archive_members.csv"


# Include current and older dataset locations.
SOURCE_FOLDERS = [
    ("VED", "data/raw/ved"),
    ("CANdid", "data/raw/candid"),
    ("Opel_Peugeot", "data/raw/opel_peugeot"),
    ("Opel_Corsa_D", "data/raw/opel_corsa_d"),
    ("Opel_Peugeot", "data/opel_peugeot"),
    ("Opel_Corsa_D", "data/unverified"),
    ("Mixed", "vehicle gpt dataset")
]


LICENSE_STATUS = {
    "VED": "Apache-2.0 (upstream)",
    "CANdid": "CC BY 4.0",
    "Opel_Peugeot": "Unconfirmed",
    "Opel_Corsa_D": "Unconfirmed",
    "Unknown": "Requires review"
}


def identify_dataset(file_path, folder_source):

    name = file_path.name.lower()

    if name == "archive.zip":
        return "Opel_Peugeot"

    if name == "archive (1).zip":
        return "Opel_Corsa_D"

    if name.startswith("ved_"):
        return "VED"

    if (
        "candid" in name
        or any(
            "candid" in part.lower()
            for part in file_path.parts
        )
    ):
        return "CANdid"
    if folder_source != "Mixed":
        return folder_source

    return "Unknown"


def calculate_checksum(file_path):

    # SHA-256 identifies the exact contents of a file.
    with file_path.open("rb") as file:

        return hashlib.file_digest(
            file,
            "sha256"
        ).hexdigest()


def inspect_archive(file_path):

    members = []

    if file_path.suffix.lower() == ".zip":

        with zipfile.ZipFile(file_path) as archive:

            for member in archive.infolist():

                if not member.is_dir():

                    members.append({
                        "member_name": member.filename,
                        "uncompressed_bytes": member.file_size
                    })

    elif file_path.suffix.lower() == ".7z":

        with py7zr.SevenZipFile(
            file_path,
            mode="r"
        ) as archive:

            for member in archive.list():

                if not member.is_directory:

                    members.append({
                        "member_name": member.filename,
                        "uncompressed_bytes": member.uncompressed
                    })

    return members


def save_csv(path, records, fieldnames):

    path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    with path.open(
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


def main():

    METADATA_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    records = []

    archive_records = []

    inspected_archives = set()

    inspected_paths = set()

    dataset_counts = Counter()

    errors = []

    print("===== AUTOSAGE DATASET INVENTORY =====")


    for folder_source, relative_folder in SOURCE_FOLDERS:

        folder = PROJECT_ROOT / relative_folder

        if not folder.exists():
            continue

        print(f"\nInspecting: {relative_folder}")


        for file_path in sorted(folder.rglob("*")):

            if not file_path.is_file():
                continue

            resolved_path = file_path.resolve()

            if resolved_path in inspected_paths:
                continue

            inspected_paths.add(resolved_path)

            dataset = identify_dataset(
                file_path,
                folder_source
            )

            size_bytes = file_path.stat().st_size

            try:

                checksum = calculate_checksum(file_path)

            except OSError as error:

                errors.append({
                    "file": str(file_path),
                    "error": str(error)
                })

                checksum = ""

            record = {
                "dataset": dataset,

                "file_name": file_path.name,

                "file_type": file_path.suffix.lower(),

                "relative_path": file_path.relative_to(
                    PROJECT_ROOT
                ).as_posix(),

                "size_bytes": size_bytes,

                "sha256": checksum,

                "license_status": LICENSE_STATUS.get(
                    dataset,
                    "Requires review"
                )
            }

            records.append(record)

            dataset_counts[dataset] += 1


            # Inspect archives without extracting them.
            if (
                checksum
                and checksum not in inspected_archives
                and file_path.suffix.lower()
                in {".zip", ".7z"}
            ):

                print(
                    f"  Inspecting archive: {file_path.name}"
                )

                try:

                    members = inspect_archive(file_path)

                    for member in members:

                        archive_records.append({
                            "dataset": dataset,
                            "archive_path":
                                record["relative_path"],
                            "archive_sha256": checksum,
                            **member
                        })

                    inspected_archives.add(checksum)

                except Exception as error:

                    errors.append({
                        "file": str(file_path),
                        "error": str(error)
                    })


    # Identify duplicate file contents.
    checksum_counts = Counter(
        record["sha256"]
        for record in records
        if record["sha256"]
    )

    for record in records:

        checksum = record["sha256"]

        record["duplicate"] = (
            "YES"
            if checksum and checksum_counts[checksum] > 1
            else "NO"
        )


    save_csv(
        MANIFEST_FILE,
        records,
        [
            "dataset",
            "file_name",
            "file_type",
            "relative_path",
            "size_bytes",
            "sha256",
            "license_status",
            "duplicate"
        ]
    )

    save_csv(
        ARCHIVE_MANIFEST,
        archive_records,
        [
            "dataset",
            "archive_path",
            "archive_sha256",
            "member_name",
            "uncompressed_bytes"
        ]
    )


    total_size = sum(
        record["size_bytes"]
        for record in records
    )

    duplicate_count = sum(
        record["duplicate"] == "YES"
        for record in records
    )


    print("\n===== DATASET INVENTORY SUMMARY =====")

    for dataset, count in dataset_counts.items():

        print(f"{dataset}: {count} files")


    print("\nTotal files:", len(records))

    print(
        f"Total scanned size: "
        f"{total_size / (1024 ** 3):.2f} GiB"
    )

    print("Files belonging to duplicate groups:", duplicate_count)

    print("Unique archives inspected:", len(inspected_archives))

    print("Archive members:", len(archive_records))

    print("Errors:", len(errors))

    print("\nDataset manifest:")
    print(MANIFEST_FILE)

    print("\nArchive manifest:")
    print(ARCHIVE_MANIFEST)

    if errors:

        print("\nFiles requiring review:")

        for error in errors:

            print(error["file"], "-", error["error"])


if __name__ == "__main__":
    main()