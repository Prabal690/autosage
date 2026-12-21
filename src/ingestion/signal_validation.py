import csv
import json
import math
import re

from pathlib import Path


# ==================================================
# PROJECT CONFIGURATION
# ==================================================

ROOT = Path(__file__).resolve().parents[2]

REGISTRY_PATH = (
    ROOT / "data" / "metadata"
    / "signal_registry.csv"
)

POLICY_PATH = (
    ROOT / "config"
    / "normalization_policy.json"
)

REPORT_PATH = (
    ROOT / "data" / "metadata"
    / "normalization_review.csv"
)


MISSING_VALUES = {

    "",
    "...",
    "none",
    "null",
    "nan",
    "na",
    "n/a",
    "<na>",

}


# Standardize different textual representations of units.
UNIT_ALIASES = {

    "rpm": "rpm",

    "revolutions_per_minute": "rpm",

    "km/h": "km/h",

    "kilometer_per_hour": "km/h",

    "degc": "degC",

    "degree_celsius": "degC",

    "°c": "degC",

    "celsius": "degC",

    "gps": "g/s",

    "g/s": "g/s",

    "gram_per_second": "g/s",

    "kpa": "kPa",

    "kilopascal": "kPa",

    "%": "%",

    "percent": "%",

    "v": "V",

    "volt": "V",

    "a": "A",

    "ampere": "A",

    "l/h": "L/h",

    "ml/min": "mL/min",

    "l/100km": "L/100km",

    "m/s2": "m/s2",

    "m/s^2": "m/s2",

    "hz": "Hz",

}


# Accept integers, decimals and scientific notation,
# optionally followed by a measurement unit.
NUMBER_PATTERN = re.compile(

    r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)"
    r"(?:[eE][+-]?\d+)?)"
    r"\s*(.*?)$"

)


# ==================================================
# BASIC DATA QUALITY CONSTRAINTS
# ==================================================

NON_NEGATIVE_SIGNALS = {

    "engine_rpm",

    "vehicle_speed_kmh",

    "maf_gps",

    "manifold_pressure_kpa",

    "fuel_rate_lph",

    "fuel_economy_l_per_100km",

    "obd_adapter_voltage_v",

    "hv_battery_voltage_v",

    "engine_vibration_frequency_hz",

}


BOUNDED_PERCENTAGES = {

    "engine_load_pct",

    "fuel_level_pct",

    "throttle_position_pct",

    "hv_battery_soc_pct",

}


# ==================================================
# NUMERICAL AND UNIT PARSING
# ==================================================

def parse_numeric(
    raw_value,
    expected_unit=None,
    decimal_comma=False,
):

    if raw_value is None:

        return None, "missing"

    if isinstance(raw_value, bool):

        return None, "invalid_numeric"

    text = str(raw_value).strip()

    if text.lower() in MISSING_VALUES:

        return None, "missing"

    if text.lower() in {

        "inf",
        "-inf",
        "+inf",
        "infinity",
        "-infinity",
        "+infinity",

    }:

        return None, "non_finite"

    if decimal_comma:

        text = text.replace(",", ".")

    match = NUMBER_PATTERN.fullmatch(text)

    if not match:

        return None, "invalid_numeric"

    number_text, supplied_unit = match.groups()

    value = float(number_text)

    if not math.isfinite(value):

        return None, "non_finite"

    supplied_unit = supplied_unit.strip().lower()

    # If the source includes a unit, verify it.
    if supplied_unit:

        converted_unit = UNIT_ALIASES.get(

            supplied_unit

        )

        if converted_unit is None:

            return None, "unknown_unit"

        if expected_unit is not None:

            expected_unit = UNIT_ALIASES.get(

                expected_unit.lower(),

                expected_unit,

            )

            if converted_unit != expected_unit:

                return None, "unit_mismatch"

    return value, "ok"


# ==================================================
# BUILD AN INDIVIDUAL NORMALIZATION RULE
# ==================================================

def build_rule(row):

    dataset = row["dataset"]

    signal = row["canonical_signal"]

    source_column = row["source_column"]

    original_status = row["mapping_status"]

    canonical_unit = row["canonical_unit"]

    rule = {

        "source_column": source_column or None,

        "canonical_unit": canonical_unit,

        "source_unit": canonical_unit,

        "action": "provisional",

        "conversion_factor": 1.0,

        "decimal_comma": (
            dataset == "Opel_Peugeot"
        ),

        "minimum": None,

        "maximum": None,

        "review_values": [],

        "reason": "Requires source verification",

        "original_mapping_status": original_status,

    }

    # Signals that do not exist or are not yet decoded.
    if original_status in {

        "absent",
        "not_decoded",
        "column_not_found",

    }:

        rule["action"] = "unavailable"

        rule["reason"] = original_status

        return rule

    # VED column names and documentation specify units.
    if dataset == "VED":

        rule["action"] = "documented"

        rule["reason"] = (

            "Unit specified in VED documentation "
            "and source column"

        )

    # Corsa documentation supports related OBD fields,
    # but primary-data provenance still needs verification.
    elif dataset == "Opel_Corsa_D":

        rule["action"] = "provisional"

        rule["reason"] = (

            "Supported by the archive's related OBD "
            "signal dictionary; primary-data verification pending"

        )

    elif dataset == "Opel_Peugeot":

        if signal in {

            "engine_rpm",

            "fuel_economy_l_per_100km",

        }:

            rule["action"] = "documented"

            rule["reason"] = (

                "RPM expressed in source name; fuel economy "
                "unit supported by published dataset analysis"

            )

        else:

            rule["reason"] = (

                "OBD signal interpretation plausible; "
                "specific source unit requires confirmation"

            )

    # Absolute load is NOT the same as calculated engine load.
    # It must not be automatically capped at 100%.
    if signal == "absolute_load_pct":

        rule["action"] = "hold"

        rule["reason"] = (

            "Investigate extreme observed absolute-load values"

        )

    # Fuel usage in the Corsa source is an estimate.
    if (
        dataset == "Opel_Corsa_D"
        and signal == "fuel_rate_lph"
    ):

        rule["action"] = "hold"

        rule["source_unit"] = "mL/min"

        rule["conversion_factor"] = 0.06

        rule["reason"] = (

            "Derived fuel estimate; requires a separate "
            "estimated_fuel_rate_lph signal"

        )

    # Avoid assuming smartphone acceleration units.
    if (
        dataset == "Opel_Peugeot"
        and signal in {

            "longitudinal_acceleration_ms2",

            "vertical_acceleration_ms2",

            "manifold_pressure_kpa",

        }
    ):

        rule["action"] = "hold"

        rule["reason"] = (

            "Physical measurement unit requires source confirmation"

        )

    # This could be saturation or a genuine reading.
    # Do not automatically classify it as a mechanical fault.
    if (
        dataset == "Opel_Corsa_D"
        and signal == "vehicle_speed_kmh"
    ):

        rule["review_values"] = [255.0]

    # Basic numerical constraints, NOT vehicle fault thresholds.
    if signal in NON_NEGATIVE_SIGNALS:

        rule["minimum"] = 0.0

    if signal in BOUNDED_PERCENTAGES:

        rule["minimum"] = 0.0

        rule["maximum"] = 100.0

    return rule


# ==================================================
# VALIDATE AND NORMALIZE ONE SENSOR VALUE
# ==================================================

def normalize_value(raw_value, rule):

    action = rule["action"]

    if action == "unavailable":

        return None, "unavailable"

    if action == "hold":

        return None, "mapping_under_review"

    value, status = parse_numeric(

        raw_value,

        expected_unit=rule["source_unit"],

        decimal_comma=rule["decimal_comma"],

    )

    if status != "ok":

        return None, status

    value *= rule["conversion_factor"]

    minimum = rule["minimum"]

    maximum = rule["maximum"]

    if minimum is not None and value < minimum:

        return None, "below_valid_range"

    if maximum is not None and value > maximum:

        return None, "above_valid_range"

    if value in rule["review_values"]:

        return None, "requires_value_review"

    if action == "provisional":

        return value, "provisional"

    return value, "ok"


# ==================================================
# GENERATE NORMALIZATION POLICY
# ==================================================

def build_policy():

    with REGISTRY_PATH.open(

        encoding="utf-8",

        newline="",

    ) as file:

        mappings = list(csv.DictReader(file))

    policy = {

        "version": 1,

        "description": (

            "AutoSage initial research normalization policy"

        ),

        "datasets": {},

    }

    report = []

    for row in mappings:

        dataset = row["dataset"]

        signal = row["canonical_signal"]

        rule = build_rule(row)

        if dataset not in policy["datasets"]:

            policy["datasets"][dataset] = {}

        policy["datasets"][dataset][signal] = rule

        report.append({

            "dataset": dataset,

            "signal": signal,

            "source_column": rule["source_column"],

            "canonical_unit": rule["canonical_unit"],

            "observed_min": row["source_min"],

            "observed_max": row["source_max"],

            "action": rule["action"],

            "minimum": rule["minimum"],

            "maximum": rule["maximum"],

            "reason": rule["reason"],

        })

    POLICY_PATH.parent.mkdir(

        parents=True,

        exist_ok=True,

    )

    with POLICY_PATH.open(

        "w",

        encoding="utf-8",

    ) as file:

        json.dump(

            policy,

            file,

            indent=4,

        )

    with REPORT_PATH.open(

        "w",

        encoding="utf-8",

        newline="",

    ) as file:

        writer = csv.DictWriter(

            file,

            fieldnames=list(report[0].keys()),

        )

        writer.writeheader()

        writer.writerows(report)

    return policy, report


# ==================================================
# VALIDATION TESTS
# ==================================================

def run_tests(policy):

    rules = policy["datasets"]

    ved_rpm = rules["VED"]["engine_rpm"]

    ved_oat = rules["VED"]["outside_air_temp_c"]

    corsa_speed = rules[
        "Opel_Corsa_D"
    ]["vehicle_speed_kmh"]

    corsa_fuel = rules[
        "Opel_Corsa_D"
    ]["fuel_rate_lph"]

    assert normalize_value(

        0, ved_rpm

    ) == (0.0, "ok")

    assert normalize_value(

        None, ved_rpm

    ) == (None, "missing")

    assert normalize_value(

        -150, ved_rpm

    ) == (None, "below_valid_range")

    assert normalize_value(

        -20, ved_oat

    ) == (-20.0, "ok")

    assert parse_numeric(

        "1134.0 revolutions_per_minute",

        "rpm",

    ) == (1134.0, "ok")

    assert parse_numeric(

        "3.94 gps",

        "g/s",

    ) == (3.94, "ok")

    assert parse_numeric(

        "84,5",

        decimal_comma=True,

    ) == (84.5, "ok")

    assert parse_numeric(

        "1134 km/h",

        "rpm",

    ) == (None, "unit_mismatch")

    assert normalize_value(

        255, corsa_speed

    ) == (None, "requires_value_review")

    assert normalize_value(

        25, corsa_fuel

    ) == (None, "mapping_under_review")

    assert parse_numeric(

        "...",

        "rpm",

    ) == (None, "missing")

    assert parse_numeric(

        "inf",

        "rpm",

    ) == (None, "non_finite")

    print("\nAll 12 validation tests passed.")


# ==================================================
# MAIN
# ==================================================

def main():

    print("===== AUTOSAGE NORMALIZATION POLICY =====")

    policy, report = build_policy()

    counts = {}

    for record in report:

        action = record["action"]

        counts[action] = counts.get(action, 0) + 1

    print("\n===== MAPPING ACTIONS =====")

    for action, count in sorted(counts.items()):

        print(f"{action:<20} {count}")

    print(f"\nTotal mappings: {len(report)}")

    run_tests(policy)

    print("\nGenerated files:")

    print(POLICY_PATH)

    print(REPORT_PATH)


if __name__ == "__main__":

    main()