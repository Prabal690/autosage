# AutoSage — Research Methodology

## 1. Five-Provider Data Provenance & Normalization
- Every observation in `database/research/autosage_research.db` preserves `(source_id, source_row)` linking back to `source_files` and `datasets` (`VED`, `CANdid`, `Opel_Peugeot`, `Opel_Corsa_D`, `AutoSense`).
- Normalization follows `config/normalization_policy.json` (generated deterministically by `src/ingestion/signal_validation.py`). Hold and unavailable mappings stay `NULL`; sensors are **never** globally median-imputed.
- Critical physical separations enforced in schema:
  - `outside_air_temp_c` (`OAT` / `AAT`) ≠ `intake_air_temp_c` (`IAT`)
  - `engine_load_pct` ≠ `absolute_load_pct`
  - `fuel_rate_lph` ≠ `fuel_economy_l_per_100km` ≠ derived Corsa D `FUEL_USAGE_ML_MIN` (held `NULL`)
  - `obd_adapter_voltage_v` (ELM327 adapter) ≠ `control_module_voltage_v` (AutoSense `VPWR`, stored in `autosense_aux_signals`)
  - Smartphone acceleration ≠ engine vibration
  - `RPM == 0` on `HEV`/`PHEV`/`EV` is classified as electric/stopped-engine operating state, never ICE ignition-off.
- **AutoSense-Data Unit Verification:** Raw Excel sheets (`MASTER_TRAIN_X.xlsx`, `MASTER_TEST_X.xlsx`) contradicted the dataset's README unit table. Cross-checking the bundled raw scanner file `FILE.cbf` via `Extractor_gui.parse_cbf()` proved: `ECT`, `IAT`, `AAT` were in **°F** (`(x-32)×5/9 → °C`); `MAP`, `BARO`, `FRP` were in **psi** (`×6.894757 → kPa`); `MAF` was in **lb/s** (`×453.59237 → g/s`); `VSS` was already scaled to **km/h** from integer mph (`×1.609`, rounded integers in Run 2). Raw unmodified imperial values are preserved inside `autosense_aux_signals.raw_imperial_json`.

## 2. Timestamp Semantics
- **VED:** `DayNum` + trip-relative `Timestamp(ms)` preserved as `relative_time_ms` and raw `original_timestamp`; no fabricated UTC.
- **Opel_Peugeot:** No wall-clock timestamp — row order preserved via `source_row`.
- **Opel_Corsa_D primary (`dataset.csv`):** Naive Europe/Warsaw local timestamp preserved in `original_timestamp`; reverse-engineering OBD/CAN include explicit UTC (`timestamp_utc_us` / `timestamp_epoch_us`).
- **CANdid:** Epoch float converted to integer microseconds (`timestamp_epoch_us`); split interruptions verified strictly against `[start_timestamp_us, end_timestamp_us]`.
- **AutoSense:** No timestamp column in XLSX — `timestamp_utc_us`, `relative_time_ms`, and `original_timestamp` are explicitly kept `NULL` (row order only).

## 3. Anomaly Detection vs Supervised DTC-Association Validation
AutoSage distinguishes six categories rigorously:
1. **Normal operating telemetry** (within context-aware baselines; does not guarantee fault-free hardware).
2. **Statistical anomalies** (rolling NumPy EWMA + Welford z-score excursions with cold-start guard, persistence ticks, and hysteresis).
3. **Rule-based threshold violations** (deterministic SAE/safety thresholds in `config/pid_thresholds.yaml`).
4. **Synthetic injected faults** (`SYNTHETIC_FIXTURE_ONLY`, replay testing only).
5. **Recorded DTC-associated conditions** (`AutoSense` `has_active_dtc` labels — manually logged scanner codes, **not** root-cause component failure proof).
6. **Independently confirmed mechanical faults** (**absent** across all five datasets).

### Evaluation Protocol & Data-Leakage Findings
- **`VED` / `Opel_Peugeot` / `Opel_Corsa_D` / `CANdid`:** Evaluated with vehicle-wise/session-wise holdouts (`reports/ml/model_evaluation.json`). Production runtime uses `RollingAnomalyDetector` (NumPy only).
- **`AutoSense` (`scripts/evaluate_autosense.py` → `reports/evaluation/AUTOSENSE_VALIDATION_REPORT.md`):**
  - Auditing `MASTER_TRAIN_X.xlsx` vs `MASTER_TEST_X.xlsx` exposed **severe leakage**: all 8 vehicles appear in **both** splits, `3.95%` (`1,335 / 33,838`) of test rows match training rows identically, `76.89%` (`117,110 / 152,315`) of all rows are exact duplicates, and Kia Sportage has `AAT = 50.0–52.8°C` (a trivial vehicle-ID shortcut).
  - Consequently, `RandomForest` drops from **`1.0000` F1** on the leaky official split to **`0.4832` F1 / `0.2592` balanced accuracy / `0.9262` FAR** under honest **deduplicated Leave-One-Vehicle-Out (LOVO)** evaluation — and removing `AAT` + `BARO` *improves* LOVO balanced accuracy (`0.2592 → 0.3394`).
  - Therefore AutoSense is used strictly as an **exploratory external validation dataset**, NOT to justify deploying supervised black-box classifiers in production.

## 4. Retrieval & Local SLM Grounding
- **Code computes, model narrates:** Deterministic Python/SQL produces `FactsPayload`.
- **Retrieval:** Exact DTC lookup + SQLite `FTS5` BM25 search over local starter notes (clearly labeled unverified).
- **Guardrails:** Signal-aware, unit-aware, sign-preserving consistency check; fixed non-model severe safety warnings; explicit abstention when telemetry is insufficient; deterministic template fallback whenever SLM is disabled or fails memory checks.
