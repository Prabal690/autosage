from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]

INSPECTION_DIR = (
    ROOT / "data" / "metadata" / "inspection"
)

OUTPUT_DIR = ROOT / "data" / "metadata"

PROVIDERS = [
    "VED",
    "Opel_Peugeot",
    "Opel_Corsa_D",
    "CANdid",
]


# Canonical signal, canonical unit, source column mappings.
REGISTRY = [

    (
        "engine_rpm",
        "rpm",
        "Engine RPM[RPM]",
        "EngineRPM",
        "RPM",
    ),

    (
        "vehicle_speed_kmh",
        "km/h",
        "Vehicle Speed[km/h]",
        "VehicleSpeedInstantaneous",
        "SPEED",
    ),

    (
        "coolant_temp_c",
        "degC",
        None,
        "EngineCoolantTemperature",
        "COOLANT_TEMP",
    ),

    (
        "intake_air_temp_c",
        "degC",
        None,
        "IntakeAirTemperature",
        "INTAKE_TEMP",
    ),

    (
        "outside_air_temp_c",
        "degC",
        "OAT[DegC]",
        None,
        None,
    ),

    (
        "maf_gps",
        "g/s",
        "MAF[g/sec]",
        "MassAirFlow",
        "MAF",
    ),

    (
        "manifold_pressure_kpa",
        "kPa",
        None,
        "ManifoldAbsolutePressure",
        "INTAKE_PRESSURE",
    ),

    (
        "engine_load_pct",
        "%",
        None,
        "EngineLoad",
        "ENGINE_LOAD",
    ),

    (
        "absolute_load_pct",
        "%",
        "Absolute Load[%]",
        None,
        "ABSOLUTE_LOAD",
    ),

    (
        "fuel_rate_lph",
        "L/h",
        "Fuel Rate[L/hr]",
        None,
        "FUEL_USAGE_ML_MIN",
    ),

    (
        "fuel_economy_l_per_100km",
        "L/100km",
        None,
        "FuelConsumptionAverage",
        None,
    ),

    (
        "throttle_position_pct",
        "%",
        None,
        None,
        "THROTTLE_POS",
    ),

    (
        "fuel_level_pct",
        "%",
        None,
        None,
        "FUEL_LEVEL",
    ),

    (
        "obd_adapter_voltage_v",
        "V",
        None,
        None,
        "ELM_VOLTAGE",
    ),

    (
        "short_fuel_trim_b1_pct",
        "%",
        "Short Term Fuel Trim Bank 1[%]",
        None,
        "SHORT_FUEL_TRIM_1",
    ),

    (
        "long_fuel_trim_b1_pct",
        "%",
        "Long Term Fuel Trim Bank 1[%]",
        None,
        "LONG_FUEL_TRIM_1",
    ),

    (
        "short_fuel_trim_b2_pct",
        "%",
        "Short Term Fuel Trim Bank 2[%]",
        None,
        None,
    ),

    (
        "long_fuel_trim_b2_pct",
        "%",
        "Long Term Fuel Trim Bank 2[%]",
        None,
        None,
    ),

    (
        "hv_battery_voltage_v",
        "V",
        "HV Battery Voltage[V]",
        None,
        None,
    ),

    (
        "hv_battery_current_a",
        "A",
        "HV Battery Current[A]",
        None,
        None,
    ),

    (
        "hv_battery_soc_pct",
        "%",
        "HV Battery SOC[%]",
        None,
        None,
    ),

    (
        "longitudinal_acceleration_ms2",
        "m/s2",
        None,
        "LongitudinalAcceleration",
        None,
    ),

    (
        "vertical_acceleration_ms2",
        "m/s2",
        None,
        "VerticalAcceleration",
        None,
    ),

    (
        "engine_oil_temp_c",
        "degC",
        None,
        None,
        None,
    ),

    (
        "engine_vibration_frequency_hz",
        "Hz",
        None,
        None,
        None,
    ),
]


def primary_filter(df, dataset):

    mask = df["dataset"].eq(dataset)

    if dataset == "VED":

        mask &= df["source"].str.endswith(
            "_week.csv",
            na=False,
        )

    elif dataset == "Opel_Corsa_D":

        mask &= df["source"].str.endswith(
            "!dataset.csv",
            na=False,
        )

    elif dataset == "Opel_Peugeot":

        mask &= df["source"].str.endswith(
            ".csv",
            na=False,
        )

    return mask


def main():

    profiles = pd.read_csv(
        INSPECTION_DIR / "column_profiles.csv"
    )

    files = pd.read_csv(
        INSPECTION_DIR / "file_profiles.csv"
    )

    files = files[
        files["status"] == "success"
    ]

    records = []

    for signal, unit, ved, opel, corsa in REGISTRY:

        mappings = {
            "VED": ved,
            "Opel_Peugeot": opel,
            "Opel_Corsa_D": corsa,
            "CANdid": None,
        }

        for dataset in PROVIDERS:

            source_column = mappings[dataset]

            total_rows = None

            if dataset != "CANdid":

                relevant_files = files[
                    primary_filter(files, dataset)
                ]

                total_rows = int(
                    relevant_files["rows"].sum()
                )

            record = {
                "canonical_signal": signal,
                "canonical_unit": unit,
                "dataset": dataset,
                "source_column": source_column,
                "total_source_rows": total_rows,
                "numeric_rows": 0,
                "numeric_coverage_pct": None,
                "source_min": None,
                "source_max": None,
                "conversion_factor": None,
                "mapping_status": "absent",
            }

            # CANdid contains raw CAN payloads.
            if dataset == "CANdid":

                record["mapping_status"] = "not_decoded"

                records.append(record)

                continue

            if source_column is None:

                records.append(record)

                continue

            relevant = profiles[
                primary_filter(profiles, dataset)
                & profiles["column"].eq(source_column)
            ]

            if relevant.empty:

                record["mapping_status"] = "column_not_found"

                records.append(record)

                continue

            numeric_rows = int(
                relevant["numeric_count"].sum()
            )

            record.update({

                "numeric_rows": numeric_rows,

                "numeric_coverage_pct": (
                    round(
                        numeric_rows / total_rows * 100,
                        4,
                    )
                    if total_rows else None
                ),

                "source_min": relevant["min"].min(),

                "source_max": relevant["max"].max(),

                "conversion_factor": 1.0,

                "mapping_status": (
                    "candidate_explicit_unit"
                    if dataset == "VED"
                    else "verify_source_unit"
                ),
            })

            if (
                signal == "fuel_rate_lph"
                and dataset == "Opel_Corsa_D"
            ):

                record["conversion_factor"] = 0.06

                record["mapping_status"] = (
                    "verify_unit_and_fuel_provenance"
                )

            if signal == "absolute_load_pct":

                record["mapping_status"] = (
                    "investigate_range"
                )

            if (
                signal == "vehicle_speed_kmh"
                and dataset == "Opel_Corsa_D"
            ):

                record["mapping_status"] = (
                    "verify_unit_and_range"
                )

            records.append(record)

    registry = pd.DataFrame(records)

    registry.to_csv(
        OUTPUT_DIR / "signal_registry.csv",
        index=False,
    )

    coverage = registry.pivot(
        index="canonical_signal",
        columns="dataset",
        values="numeric_coverage_pct",
    )

    coverage.to_csv(
        OUTPUT_DIR / "signal_coverage_matrix.csv"
    )

    print("===== AUTOSAGE SIGNAL REGISTRY =====")

    print(
        f"Canonical signals: {len(REGISTRY)}"
    )

    print(
        f"Dataset providers: {len(PROVIDERS)}"
    )

    print(
        f"Mapping records: {len(registry)}"
    )

    print("\n===== NUMERIC COVERAGE (%) =====")

    print(coverage.round(2).to_string())

    print("\n===== MAPPING STATUS =====")

    print(
        registry["mapping_status"]
        .value_counts()
        .to_string()
    )

    print("\nReports generated successfully.")


if __name__ == "__main__":

    main()