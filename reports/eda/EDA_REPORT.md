# AutoSage — Exploratory Data Analysis Report

- **Database:** `database/research/autosage_research.db`
- **Foreign-key violations:** `0`
- **Ingested telemetry rows:** `719,958` ({'Opel_Corsa_D': 155001, 'Opel_Peugeot': 24957, 'VED': 540000})
- **Ingested CAN frames:** `350,000` ({'CANdid': 250000, 'Opel_Corsa_D': 100000})
- **Exported Apache-2.0 VED ICE replay slice:** `1200` rows → `data/runtime/replay_ved_apache2.csv` (NO GPS)

## Key Findings
1. **Hybrid/EV `RPM <= 100` Confounding Confirmed:**
   - `Opel_Corsa_D` / `UNSPECIFIED`: `22` rows with `RPM <= 100`, of which **`0`** were moving (`SPEED > 1 km/h`).
   - `Opel_Peugeot` / `UNSPECIFIED`: `33` rows with `RPM <= 100`, of which **`0`** were moving (`SPEED > 1 km/h`).
   - `VED` / `HEV`: `18,242` rows with `RPM <= 100`, of which **`17,152`** were moving (`SPEED > 1 km/h`).
   - `VED` / `ICE`: `18` rows with `RPM <= 100`, of which **`0`** were moving (`SPEED > 1 km/h`).
   - `VED` / `PHEV`: `8,379` rows with `RPM <= 100`, of which **`7,481`** were moving (`SPEED > 1 km/h`).
2. **Sensor Absence Preserved (No Cross-Provider Imputation):** See `missingness_heatmap.png`.
   - `VED` has 100% NULL for `coolant_temp_c`, `intake_air_temp_c`, and `manifold_pressure_kpa` (keeps `outside_air_temp_c` strictly separate).
   - `Opel_Corsa_D` holds `fuel_rate_lph` as NULL (derived `FUEL_USAGE_ML_MIN` estimate).
3. **Fuel Metrics Separated:** `fuel_economy_l_per_100km` (Opel/Peugeot) and `fuel_rate_lph` (VED) are analyzed independently (`fuel_metrics_separated.png`).
4. **CANdid Interruptions:** `17` logged gaps (min `0.0156s`, avg `0.4968s`, max `2.7533s`).

## Generated Plots
- `missingness_heatmap.png`
- `ved_rpm_vs_speed.png`
- `coolant_temp_distribution.png`
- `fuel_metrics_separated.png`
- `can_top_ids.png`
