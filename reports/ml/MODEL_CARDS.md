# AutoSage Model Cards & Honest Evaluation (Final Correction Pass)

## 1. Runtime Detector: `RollingAnomalyDetector` (NumPy-only)
- **Role:** Primary embedded streaming anomaly detector (zero `sklearn`/`shap`/`pandas`).
- **Method:** Per-operating-state rolling EWMA (`alpha=0.08`) + Welford z-score (`z_threshold=4.0`), context-aware cold-start suppression (`ECT < 70°C` during warm-up), persistence (`3` consecutive ticks) + clear hysteresis (`2` ticks), immediate safety bypass (`ECT > 110°C`, critical `VPWR`, `|fuel_trim| >= 25%`), and 30s J1699 warm-up guard.
- **Intended Use:** Anomaly/threshold indication — **NOT** confirmed mechanical fault detection (no real fault ground truth exists).
- **Measured Real Held-Out Alert Rates (no fault labels — lower suggests fewer false alarms):**
  - `VED ICE` (`8` unseen vehicles, `6,000` rows): **`0.08%`** (improved from `0.75%`; vs offline `IsolationForest` **`9.93%`**).
  - `Opel_Peugeot` session 74 (`peugeot_207_02`, `4,603` rows): **`28.11%`** (improved from `44.69%`; `1,394 / 1,403` remaining alerts in standalone replay are `ECT < 70°C` past `cold_start_max_samples=900` because `Opel_Peugeot` lacks timestamps).
- **Per-Sample Latency:** `40.08 µs` (`rule_threshold`: `1.56 µs`).
- **`SYNTHETIC_FIXTURE_ONLY` Controlled Sensitivity (NOT real-world precision/recall):** coolant overheat recall **`100.0%`**, MAF spike recall **`100.0%`**.

## 2. Offline Research Comparison: `IsolationForest` (scikit-learn)
- **Role:** Offline comparison only (excluded from 2 GB runtime).
- **Real Held-Out Alert Rates:** `Opel_Peugeot` session 74: **`1.80%`**; `VED ICE` 8 unseen vehicles: **`9.93%`**.
- **`SYNTHETIC_FIXTURE_ONLY` Sensitivity:** coolant overheat recall **`0.0%`**, MAF spike recall **`100.0%`**.
- **Decision:** Excluded from embedded runtime (`+144 MB` RSS, misses single-axis coolant overheat, poor cross-vehicle VED generalization).

## 3. Deprecated Track 1 Artifacts (Preserved for Audit Trail Only)
- `models/iso_forest_off.joblib` — **DEPRECATED** (99.6% HEV/PHEV contamination).
- `models/rf_shap_explainer.joblib` — **DEPRECATED** (synthetic jitter training, global median imputation, `+220 MB` `shap` RSS).

## 4. Local Narrator: `Qwen3-0.6B-Q4_K_M.gguf`
- **Role:** Plain-language structured JSON narration of verified `FactsPayload`.
- **Config Alignment:** Eco profile `context_length=2048`, `thinking_mode_default=false`.
- **Measured Combined App + `llama-server` RSS (Windows 11 Ryzen 7 4800H):** app idle `67.20 MB`, `llama-server` `1,076.84 MB`, **combined peak `1,150.02 MB`**.
- **Grounding:** Signal-aware, unit-aware, sign-preserving validator rejects wrong units, wrong signs, cross-sensor swaps, missing sensors, and unsupported "safe to drive" claims; falls back deterministically to `render_template_from_facts()`.
