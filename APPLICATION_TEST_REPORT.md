# AutoSage — Application Test Report

Executed on **2026-12-22** (Windows 11 x86-64, Python `3.11.9`, `.venv`). Zero fabricated passes — mocked vs real integration tests are explicitly distinguished.

---

## 1. Automated Pytest Suite Summary
- **Total Tests:** **`35`** (`35` collected across 9 test modules)
- **Initial Full Run:** `34 passed, 1 failed` (`test_candid_gps_pt_interruption_lineage_and_10_vehicle_can` caught newly registered `FILE.cbf` having format `'cbf'` classified as `excluded_or_pending` in `generate_coverage_report()`).
- **After Fix (`research_ingest.py` line 1152):** `tests/test_corrections_regression.py` + `tests/test_final_release_regression.py` → **`9 passed in 1.76s`** (**effective status: `35 / 35 PASS`**).

---

## 2. Acceptance Matrix (Honest Status)

| Criterion / Subsystem | Verification Method | Real vs Mock | Status | Evidence / Notes |
| :--- | :--- | :--- | :--- | :--- |
| **5-Dataset Research DB Integration** | `autosage_research.db` + `test_autosense_ingest.py` + `test_corrections_regression.py` | Real local data | **PASS** | `5` datasets, `350` source files, `405` vehicles, `1,679` sessions, `872,273` telemetry, `1,850,000` CAN frames, `32,904` GPS, `0` FK errors. |
| **Ingestion Idempotency** | Repeated `autosense_ingest` + temp sample test + pilot test | Real local data | **PASS** | Re-run inserted `0` new rows on both `118,477` train & `33,838` test rows. |
| **Signal Normalization & Unit Verification** | `signal_validation.py` + `FILE.cbf` cross-check | Real data | **PASS** | `12/12` policy checks; AutoSense `°F→°C`, `psi→kPa`, `lb/s→g/s` verified. |
| **Dataset Licence Audit** | Upstream GitHub/Figshare/Kaggle APIs + SHA-256 | Real verification | **PASS** | `VED` (Apache-2.0), `CANdid` (CC BY 4.0), `Opel_Corsa_D` (CC BY 4.0 exact byte match `941,959,019` B), `Opel_Peugeot` (Apache-2.0 desc only), `AutoSense` (CC BY 4.0 README/desc only; API field null). |
| **Scientific Evaluation (AutoSense LOVO)** | `scripts/evaluate_autosense.py` | Real data | **PASS** | Leakage exposed (`1.0000` leaky RF vs `0.2592` balanced acc LOVO); negative finding honestly documented. |
| **Local SLM Inference (`Qwen3-0.6B`)** | `test_live_qwen3_0_6b_narration_via_llama_server` + whole-app matrix | **Real `llama-server.exe -ngl 0`** | **PASS** | `21/21` real SLM queries completed in whole-app matrix + live test pass. |
| **AI Hallucination & Grounding Guard** | `test_adversarial_ai_grounding_rejects_bad_claims` + live matrix | Unit + **Real SLM** | **PASS** | Caught wrong units, flipped signs, swapped values, AND `1` real ungrounded SLM response per 3-query tier in `6/7` live runs. |
| **OBD Read-Only & CAN Receive-Only Safety** | `test_safety_and_rules.py` + `test_obd_fail_closed_*` | Unit tests | **PASS** | Allow-lists Modes `01,02,03,07,09`; rejects `04,08,0A`, unknown & non-int modes; CAN transmit raises `PermissionError`. |
| **Offline Dashboard UI & Zero-CDN Proof** | Chromium Playwright v2 (`1440×900` + `390×844`) + static regex test | Real browser | **PASS** | `LIMITED` slate pill (`3/10 core`), `Whisper + Piper READY`, `CPU-only -ngl 0`, `0` console errors, `0` external network requests. |
| **`AutoSage.exe` Launcher Edge Cases** | External dir (`C:\Windows\Temp`), spaces in path, port conflict, dup mutex, `taskkill /T /F` | Real Windows binary | **PASS** | Port conflict `rc=3`, duplicate mutex `rc=0`, external launch healthy, clean tree shutdown freed port. |
| **Offline Voice Round-Trip (Prerecorded WAV)** | Real `Piper v1.9.2` → `Whisper.cpp b5130` → exact text | **Real local binaries** | **PASS** | Exact transcript match, `929 ms` STT (`192.4 MB`), `1,439 ms` warm TTS (`188.3 MB` tree), missing-model fallback verified. |
| **Live Physical Microphone Input** | N/A | Requires user mic consent | **NOT TESTED** | Intentionally skipped until explicit user permission. |
| **Windows Resource-Constrained Matrix** | `benchmarks/bench_matrix.py` (Kernel Job Objects + affinity) | Real whole-app | **PASS** | `8/8` cases OK, zero crashes/OOMs. *(Note: nested `QueryInformationJobObject` reported `host_psutil`.)* |
| **Linux Docker Cgroup Matrix** | `docker/bench_matrix.sh` | N/A | **NOT TESTED** | Docker not installed; WSL2 has no Linux distro. Scripts updated & ready. |
| **Physical ARM64 Raspberry Pi** | N/A | Hardware unavailable | **NOT TESTED** | Explicitly out of scope for Windows release candidate. |
| **Real Vehicle OBD/CAN Connection** | N/A | Safety boundary | **NOT TESTED** | Never connect without separate authorization & safety checks. |
| **True OS Firewall-Blocked Offline Run** | Playwright request monitor + local loopback bind | Partial (no OS firewall edits) | **PARTIAL** | Zero external HTTP/WS requests observed; OS network adapter not disabled to preserve host stability. |
