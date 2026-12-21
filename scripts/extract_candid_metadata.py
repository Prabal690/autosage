import csv
import json
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent

METADATA_DIR = PROJECT_ROOT / "data" / "metadata"

MANIFEST_FILE = METADATA_DIR / "candid_manifest.csv"

VEHICLES_FILE = METADATA_DIR / "candid_vehicles.csv"

CAPTURES_FILE = METADATA_DIR / "candid_captures.csv"


def save_csv(file_path, records):

    if not records:
        raise ValueError("No records available to save.")

    fieldnames = list(records[0].keys())

    with file_path.open(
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

    vehicles = {}
    captures = []
    errors = []

    with MANIFEST_FILE.open(
        encoding="utf-8",
        newline=""
    ) as file:

        manifest = csv.DictReader(file)

        for row in manifest:

            if row["file_type"] != "meta":
                continue

            metadata_path = (
                PROJECT_ROOT / row["relative_path"]
            )

            try:

                with metadata_path.open(
                    encoding="utf-8"
                ) as metadata_file:

                    metadata = json.load(metadata_file)

                car = metadata.get("Car Info", {})
                weather = metadata.get("Weather Info", {})

                vehicle_id = str(row["vehicle_id"])

                # Verify that the metadata UID agrees
                # with the vehicle directory.
                metadata_uid = str(car.get("UID", ""))

                if metadata_uid != vehicle_id:
                    raise ValueError(
                        "Vehicle UID mismatch"
                    )

                vehicle = {
                    "vehicle_id": vehicle_id,
                    "make": car.get("Make"),
                    "model": car.get("Model"),
                    "year": car.get("Year"),
                    "fuel_type": car.get("Fuel Type"),
                    "transmission": car.get("Transmission"),
                    "start_type": car.get("Start Type")
                }

                # Store one record per vehicle.
                if vehicle_id not in vehicles:
                    vehicles[vehicle_id] = vehicle

                elif vehicles[vehicle_id] != vehicle:
                    raise ValueError(
                        "Conflicting static vehicle metadata"
                    )

                capture = {
                    "capture_id": (
                        f"{vehicle_id}_"
                        f"{row['capture_type']}_"
                        f"{row['variant']}"
                    ),
                    "vehicle_id": vehicle_id,
                    "capture_type": row["capture_type"],
                    "metadata_capture_type":
                        metadata.get("Capture Type"),
                    "variant": row["variant"],
                    "description":
                        metadata.get("Capture Description"),
                    "duration_reported_seconds":
                        metadata.get(
                            "Capture Duration (seconds)"
                        ),
                    "fuel_level_reported":
                        car.get("Fuel Level (Approx.)"),
                    "odometer_reported":
                        car.get("Odometer (m)"),
                    "outside_temperature_c":
                        weather.get("Temperature (C)"),
                    "road_conditions":
                        weather.get("Road Conditions"),
                    "source_file": row["relative_path"]
                }

                captures.append(capture)

            except (OSError, ValueError, TypeError) as error:

                errors.append({
                    "file": row["relative_path"],
                    "error": str(error)
                })

    # Sort the vehicles by their numerical identifiers.
    vehicle_records = sorted(
        vehicles.values(),
        key=lambda vehicle: int(vehicle["vehicle_id"])
    )

    save_csv(VEHICLES_FILE, vehicle_records)

    save_csv(CAPTURES_FILE, captures)

    print("\n===== CANdid METADATA EXTRACTION =====")

    print("Unique vehicles:", len(vehicle_records))
    print("Capture metadata records:", len(captures))
    print("Errors:", len(errors))

    print("\nVehicle metadata:")
    print(VEHICLES_FILE)

    print("\nCapture metadata:")
    print(CAPTURES_FILE)

    if errors:
        print("\nFiles requiring review:")

        for error in errors:
            print(error["file"], "-", error["error"])


if __name__ == "__main__":
    main()