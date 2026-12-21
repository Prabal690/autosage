import re
from collections import Counter
from decimal import Decimal
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent

CAN_FILE = (
    PROJECT_ROOT
    / "data"
    / "raw"
    / "candid"
    / "1"
    / "brakes"
    / "1_brakes_CAN.log"
)


# Supported format:
# (timestamp) interface CAN_ID#payload

CAN_PATTERN = re.compile(
    r"\((\d+\.\d{1,6})\)\s+"
    r"(\S+)\s+"
    r"([0-9A-Fa-f]{3}|[0-9A-Fa-f]{8})"
    r"#([0-9A-Fa-f]*)"
)


def parse_can_frame(line, line_number):

    match = CAN_PATTERN.fullmatch(line.strip())

    if match is None:
        raise ValueError("Unsupported CAN frame format")

    timestamp = Decimal(match.group(1))

    interface = match.group(2)

    can_id_hex = match.group(3).upper()

    payload_hex = match.group(4).upper()

    can_id = int(can_id_hex, 16)

    payload = bytes.fromhex(payload_hex)

    is_extended = len(can_id_hex) == 8

    # Validate identifier size.
    if is_extended:

        if can_id > 0x1FFFFFFF:
            raise ValueError(
                "Invalid extended CAN identifier"
            )

    elif can_id > 0x7FF:

        raise ValueError(
            "Invalid standard CAN identifier"
        )

    # This initial parser supports classical CAN data frames.
    if len(payload) > 8:

        raise ValueError(
            "Unsupported payload length"
        )

    # Store timestamp as integer microseconds.
    timestamp_us = int(timestamp * 1_000_000)

    return {
        "line_number": line_number,
        "timestamp_us": timestamp_us,
        "interface": interface,
        "can_id": can_id,
        "can_id_hex": can_id_hex,
        "is_extended": is_extended,
        "payload_hex": payload_hex,
        "payload": payload,
        "data_length": len(payload)
    }


def main():

    total_frames = 0
    invalid_frames = 0
    out_of_order_frames = 0

    can_ids = set()

    payload_lengths = Counter()

    first_timestamp = None
    last_timestamp = None
    previous_timestamp = None

    with CAN_FILE.open(encoding="utf-8") as file:

        for line_number, line in enumerate(
            file,
            start=1
        ):

            try:

                frame = parse_can_frame(
                    line,
                    line_number
                )

            except ValueError as error:

                invalid_frames += 1

                if invalid_frames <= 5:
                    print(
                        f"Line {line_number}: {error}"
                    )

                continue

            total_frames += 1

            can_ids.add(frame["can_id"])

            payload_lengths[
                frame["data_length"]
            ] += 1

            timestamp = frame["timestamp_us"]

            if (
                previous_timestamp is not None
                and timestamp < previous_timestamp
            ):

                out_of_order_frames += 1

            previous_timestamp = timestamp

            if first_timestamp is None:

                first_timestamp = timestamp
                last_timestamp = timestamp

            else:

                first_timestamp = min(
                    first_timestamp,
                    timestamp
                )

                last_timestamp = max(
                    last_timestamp,
                    timestamp
                )

            if total_frames <= 3:

                print("\nParsed frame:")

                print("Timestamp:", frame["timestamp_us"])

                print("CAN ID:", frame["can_id_hex"])

                print("Decimal ID:", frame["can_id"])

                print("Payload:", frame["payload_hex"])

                print(
                    "Payload bytes:",
                    list(frame["payload"])
                )

    duration = 0

    if first_timestamp is not None:

        duration = (
            last_timestamp - first_timestamp
        ) / 1_000_000

    print("\n===== CAN FRAME ANALYSIS =====")

    print("Valid frames:", total_frames)

    print("Invalid frames:", invalid_frames)

    print("Unique CAN IDs:", len(can_ids))

    print("Out-of-order frames:", out_of_order_frames)

    print(f"Duration: {duration:.6f} seconds")

    print("\nPayload length distribution:")

    for length, count in sorted(
        payload_lengths.items()
    ):

        print(f"{length} bytes: {count} frames")


if __name__ == "__main__":
    main()