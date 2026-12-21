# AutoSage — Complete Project Report (Local Release Candidate)

**Project:** AutoSage — *An Offline, Resource-Adaptive, Hardware-Independent Automotive Diagnostic AI Framework*  
**Owner:** Prabal Kumar Tripathi  
**Location:** `<repo-root>`  
**Date:** 2026-12-22  
**Release Stage:** **Local Research Release Candidate (GitHub publishing deferred)**

---

## 1. Executive Summary of Work Completed
1. **Five-Provider Research Data Platform:** Verified and integrated **AutoSense-Data** (`152,315` rows, 8 diesel vehicles with manually documented DTC-associated labels) alongside `VED`, `CANdid`, `Opel_Peugeot`, and `Opel_Corsa_D` inside `database/research/autosage_research.db` (`872,273` telemetry rows, `1,850,000` CAN frames, `32,904` GPS logs, `0` FK errors).
2. **Dataset Licence & Unit Audit:** Audited all 5 providers with SHA-256 checksums, upstream API checks, and exact byte matching (`Opel_Corsa_D` matched Kaggle `OBD2_panel_opel_2012` at **`941,959,019` B**). Discovered from bundled `FILE.cbf` headers that AutoSense XLSX columns were stored in **°F, psi, lb/s** (contradicting README) and converted them strictly to SI while retaining raw imperial values.
3. **Scientific Validation (Negative Result Exposed Honestly):** Evaluated `LogisticRegression`, `RandomForest`, `GradientBoosting`, `IsolationForest`, and `RollingAnomalyDetector` on AutoSense. Exposing **within-vehicle split leakage** (`76.89%` exact duplicate rows, `3.95%` test-in-train overlap, `AAT`/`BARO` shortcuts) proved `RandomForest` collapsed from **`1.0000` F1** (leaky) to **`0.4832` F1 / `0.2592` balanced acc / `0.9262` FAR** (honest deduplicated LOVO).
4. **Offline Voice Stack Installed & Validated:** Installed MIT `whisper.cpp` (`b5130`, `ggml-tiny.en.bin`) and isolated GPL-3.0 `OHF-Voice/piper1-gpl` (`v1.9.2`, `en_US-lessac-low.onnx` in `tools/piper/venv/`). Verified exact prerecorded WAV round-trip (`Piper → Whisper.cpp → exact text`) and graceful missing-model fallback.
5. **Resource-Adaptive Runtime & Whole-App Benchmarking:** Added Windows Job Object detection, explicit `is_env_override` tracking, and forced CPU-only **`-ngl 0`** flags to `ModelManager`. Upgraded `benchmarks/bench_matrix.py` and `docker/bench_matrix.sh` to benchmark the **entire application process tree** (FastAPI + SQLite + Replay + Diagnostics + FTS5 + `llama-server` + Guard + UI) across `1–8 GB` & `1–16` logical CPUs.
6. **Dashboard Honesty Polish & Native Launcher:** Updated `SeverityTriage` and UI (`src/ui/`) so missing core sensors NEVER display green `NORMAL` (now slate **`LIMITED`** / **`INSUFFICIENT`** with `X/10 core` sensor coverage, epistemic badges, voice readiness, CPU-only status). Verified `0` console errors and `0` external network requests in Chromium Playwright (desktop + mobile). Upgraded `AutoSage.exe` (`11,776` B) to use `taskkill /T /F` full process-tree cleanup and verified external-dir, port-conflict, and duplicate-mutex edge cases.

---

## 2. Database Status (`database/research/autosage_research.db`)
- **Datasets:** `5` (`VED`, `CANdid`, `Opel_Peugeot`, `Opel_Corsa_D`, `AutoSense`)
- **Source Files:** `350` (`complete: 136`, `sampled: 126`, `metadata_or_doc: 78`, `overlapping: 10`, `failed: 0`, `excluded_or_pending: 0`)
- **Vehicles:** `405` (`384` VED, `10` CANdid, `2` Opel/Peugeot, `1` Corsa D, `8` AutoSense diesel)
- **Recording Sessions:** `1,679`
- **Telemetry Rows:** **`872,273`** (`540,000` VED + `24,957` Opel/Peugeot complete + `155,001` Corsa D + `152,315` AutoSense complete)
- **AutoSense Auxiliary & DTC Tables:** `152,315` rows each in `autosense_aux_signals` and `autosense_dtc_labels`
- **CAN Frames:** `1,850,000` (all 10 CANdid vehicles non-overlapping + Corsa D RE CAN)
- **GPS / Events / Interruptions / Refueling:** `32,904` / `512` / `17` / `28`
- **Foreign-Key Violations:** **`0`** (`PRAGMA foreign_key_check = []`)

---

## 3. Key Verified Metrics
- **Whole-App Windows Job Object Matrix (`CPU-only -ngl 0`):**
  - `minimal` (`1 GB/2c`, template-only): **`78.98 MB`** peak tree RSS, **`308.29 ms`** avg chat
  - `eco` (`2 GB/2c`, `2048 ctx`, sequential): **`996.48 MB`** peak tree RSS, **`11,577.80 ms`** avg chat (`llama_server` 3/3)
  - `balanced` (`4 GB/2c`, `2048 ctx`, warm SLM): **`1,063.18 MB`** peak tree RSS, **`10,578.62 ms`** avg chat
  - `balanced` (`4 GB/8c`, `2048 ctx`): **`1,062.00 MB`** peak tree RSS, **`4,102.78 ms`** avg chat (`2.58×` faster than `2c`)
  - `native_unconstrained` (`performance`, `4096 ctx`, `8` threads): **`1,286.18 MB`** peak tree RSS, **`3,678.52 ms`** avg chat
  - Separate Chromium dashboard RSS delta: **`+231.74 MB`** (combined Eco estimate: **`1,228.22 MB` < `2,048 MB`**)
- **Offline Voice:** Whisper STT `929.28 ms` (`192.40 MB` RSS, exact match); Piper TTS `1,439.47 ms` warm (`188.26 MB` tree RSS).
- **Automated Tests:** **`35 / 35 PASS`** (after fixing `FILE.cbf` coverage classification in `research_ingest.py`).
- **AutoSense Scientific Validation:** Official leaky `RF` F1 `1.0000` vs honest deduplicated LOVO `RF` F1 `0.4832` / balanced acc `0.2592` / FAR `0.9262`; dropping `AAT`+`BARO` raised balanced acc to `0.3394`.

---

## 4. Major Files Created / Updated in This Final Pass
- **New:** `src/ingestion/autosense_ingest.py`, `scripts/evaluate_autosense.py`, `benchmarks/whole_app_workload.py`, `tests/test_autosense_ingest.py`, `tests/test_final_release_regression.py`, `reports/data/dataset_licence_audit.csv`, `docs/DATASET_ATTRIBUTIONS.md`, `docs/THIRD_PARTY_NOTICES.md`, `reports/evaluation/AUTOSENSE_VALIDATION_REPORT.md`, `reports/benchmarks/voice_benchmark.json`, `reports/benchmarks/whole_app_matrix_windows.{json,csv}`, `reports/benchmarks/whole_app_resource_matrix.png`, `backups/pre_final_pass/`.
- **Updated:** `src/ai/model_manager.py`, `src/ai/voice.py`, `src/diagnostics/triage.py`, `src/ingestion/research_ingest.py`, `src/main.py`, `src/ui/{index.html,styles.css,app.js}`, `launcher/AutoSageLauncher.cs`, `AutoSage.exe`, `benchmarks/bench_matrix.py`, `docker/{Dockerfile,bench_matrix.sh}`, `DATA_SOURCES.md`, `RESEARCH_METHODOLOGY.md`, `KNOWN_LIMITATIONS.md`, `DEPLOYMENT_GUIDE.md`, `UI_USER_GUIDE.md`, `RESOURCE_BENCHMARK_REPORT.md`, `APPLICATION_TEST_REPORT.md`, `PROJECT_ROADMAP.md`, `DEVELOPMENT_LOG.md`, `docs/LEARNING_GUIDE.md`.

---

## 5. Remaining External / Blocked Items
1. **Docker / WSL2 Linux Benchmarks:** `docker` not installed; WSL2 has no Linux distro. Requires user approval/admin install (`wsl --install -d Ubuntu` + Docker Desktop).
2. **Physical Microphone Test:** Requires explicit user permission before recording audio.
3. **Physical ARM64 Raspberry Pi & Real Vehicle Testing:** Intentionally out of scope; never connect without separate authorization.
4. **Metadata-Field Licence Nuances:** `AutoSense` API `license` field is `null` (README/description say CC BY 4.0); `Opel_Peugeot` API says `"Other"` (description says Apache-2.0); `en_US-lessac-low` uses Blizzard 2013 Lessac terms (review before commercial redistribution).

---

## 6. Exact Commands to Launch & Verify AutoSage
```powershell
# Double-click launcher (recommended on Windows):
"<repo-root>/AutoSage.exe"

# Or CLI (choose profile: auto | minimal | eco | balanced | performance | headless):
& "<repo-root>/.venv\Scripts\python.exe" -m src.main --mode replay --profile eco --host 127.0.0.1 --port 8000

# Run full test suite:
& "<repo-root>/.venv\Scripts\python.exe" -m pytest -v

# Run AutoSense scientific validation:
& "<repo-root>/.venv\Scripts\python.exe" -m scripts.evaluate_autosense

# Run whole-app Windows Job Object benchmark matrix:
& "<repo-root>/.venv\Scripts\python.exe" -m benchmarks.bench_matrix
```
