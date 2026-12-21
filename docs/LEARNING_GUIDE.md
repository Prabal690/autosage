# AutoSage Complete Learning Guide (From Scratch to Production)

This guide follows the **actual final implementation** of AutoSage inside `<repo-root>` in a 24-topic study sequence. Every topic points to real project files, schemas, functions, metrics, and hands-on exercises you can run yourself.

---

## 1. Python & Project Structure
- **Study files:** `AGENTS.md`, `requirements.txt` (lean runtime) vs `requirements-dev.txt` (research/EDA/ML/pytest), `src/` layout:
  - `src/ingestion/` — hardware adapters & dataset pipelines
  - `src/diagnostics/` — rule engine, triage, rolling anomaly detector
  - `src/storage/` — runtime SQLite + FTS5 indexer
  - `src/ai/` — resource manager, grounded agent, offline voice
  - `src/ui/` — dependency-free dark HTML/CSS/JS dashboard
  - `src/main.py` — FastAPI + WebSocket app factory
- **Concept:** Separating *runtime* dependencies from *research* dependencies dropped idle backend RSS from `238.35 MB` → **`58.87 MB`**.
- **Exercise:** Inspect `src/diagnostics/triage.py` (`_DetectionLike` `Protocol`) and explain why it breaks the transitive import of `scikit-learn`.

## 2. Automotive OBD-II & CAN Communication
- **Study files:** `src/ingestion/obd_source.py`, `src/ingestion/can_source.py`, `src/ingestion/adapter.py`.
- **Concepts:** SAE J1979 diagnostic modes (`01` live data, `02` freeze frame, `03` stored DTCs, `07` pending DTCs, `09` vehicle info). Safety allow-list blocks Mode `04` (clear DTCs), `08` (actuator control), and `0A`. CAN frames (`can_id`, `dlc`, `is_extended`, `payload`) are listen-only (`send`/`transmit` raise `PermissionError`).
- **Exercise:** Run `pytest tests/test_safety_and_rules.py -v` and try passing mode `04` into `OBDSource._validate_query()` in Python.

## 3. Exploratory Data Analysis (EDA)
- **Study files:** `reports/eda/EDA_REPORT.md`, `reports/eda/eda_summary.json`, `reports/eda/*.png`.
- **Concepts:** Missing-value profiling, powertrain stratification (`264 ICE, 93 HEV, 24 PHEV, 3 EV` in VED), RPM-vs-speed regimes, thermal curves, and timestamp gaps before modeling.
- **Exercise:** Open `reports/eda/EDA_REPORT.md` and identify which sensors are completely absent in `VED` vs `Opel_Peugeot` vs `AutoSense`.

## 4. Data Cleaning & Normalization
- **Study files:** `src/ingestion/signal_validation.py`, `config/normalization_policy.json`, `src/ingestion/autosense_ingest.py`.
- **Concepts:** Policy-driven unit verification, European `;`/`,` CSV parsing (`Opel_Peugeot`), preserving `NULL`s (never globally imputing), and verifying units against raw source headers — e.g., catching that AutoSense XLSX used **°F, psi, lb/s** (verified via `FILE.cbf`) despite README claiming °C/kPa/g/s.
- **Exercise:** Run `.\.venv\Scripts\python.exe -m src.ingestion.signal_validation` and observe all 12 built-in policy assertions.

## 5. SQLite Database Design
- **Study files:** `database/research/autosage_research.db` schema, `src/ingestion/research_ingest.py`, `src/ingestion/autosense_ingest.py`, `src/storage/db.py`.
- **Concepts:** `WITHOUT ROWID` composite PKs `(source_id, source_row)` for compact provenance storage, `PRAGMA foreign_keys = ON`, WAL journaling, `synchronous = NORMAL`, idempotent `INSERT OR IGNORE`, separate research DB vs lightweight runtime DB (`vehicle_gpt.db`), additive tables (`autosense_aux_signals`, `autosense_dtc_labels`).
- **Exercise:** Query `autosage_research.db` with Python `sqlite3` to check `COUNT(*)` per `dataset_id` and confirm `PRAGMA foreign_key_check` returns `[]`.

## 6. Statistical Analysis
- **Study files:** `src/diagnostics/rolling_detector.py`, `scripts/evaluate_autosense.py`.
- **Concepts:** Online Welford mean/variance (O(1) memory, numerically stable), Exponentially Weighted Moving Average (EWMA), z-scores, balanced accuracy vs raw accuracy under class imbalance, false alert rate (FAR), confusion matrix `TN/FP/FN/TP`.
- **Exercise:** Compare `accuracy` vs `balanced_accuracy` for `RandomForest` in `reports/evaluation/AUTOSENSE_VALIDATION_REPORT.md`.

## 7. Feature Engineering
- **Study files:** `data/raw/autosense/feature_derivation_train.py` (upstream reference) vs `src/diagnostics/rolling_detector.py` (operating-state features).
- **Concepts:** Physically grounded ratios vs vehicle-identity shortcuts! Dropping `AAT` (ambient temp) and `BARO` (altitude/weather) on AutoSense *improved* unseen-vehicle LOVO balanced accuracy (`0.2592 → 0.3394`).
- **Exercise:** Inspect `data/raw/autosense/drive_freature_train.py` and spot why sliding-window features across concatenated vehicle runs would leak labels across vehicles.

## 8. Anomaly Detection
- **Study files:** `src/diagnostics/rolling_detector.py`, `config/pid_thresholds.yaml`, `reports/ml/model_evaluation.json`.
- **Concepts:** Why t-SNE+DBSCAN failed for streaming; cold-start / J1699 warm-up guard (`ECT < 70°C`), `persistence_ticks=3`, `clear_hysteresis_ticks=2`, safety-threshold bypass (instant trigger on `ECT > 110°C`), powertrain-aware operating states (`ICE_CRUISE`, `HYBRID_EV_DRIVE`, etc.).
- **Exercise:** Read `tests/test_corrections_regression.py::test_cold_start_and_persistence_hysteresis` and trace how 1 transient spike is suppressed while 3 sustained spikes alert.

## 9. Supervised Learning
- **Study files:** `scripts/evaluate_autosense.py`, `reports/evaluation/autosense_validation.json`.
- **Concepts:** Logistic Regression, Random Forest, Gradient Boosting, `class_weight="balanced"`, `StandardScaler`, artifact size (`KB`), load ΔRSS (`MB`), and why supervised classification is only valid when labels represent real, generalizable targets (DTC presence ≠ confirmed component failure).
- **Exercise:** Check why `logistic_regression` was only `1.1 KB` vs `isolation_forest` `349.8 KB`.

## 10. Model Validation & Data Leakage
- **Study files:** `reports/evaluation/AUTOSENSE_VALIDATION_REPORT.md`, `tests/test_autosense_ingest.py`.
- **Concepts:** Within-vehicle split leakage (`8/8` vehicles shared, `3.95%` exact test-in-train overlap, `76.89%` exact duplicate rows) inflated RandomForest to **`1.0000` F1**. Honest **Leave-One-Vehicle-Out (LOVO)** deduplicated validation exposed true generalization (**`0.4832` F1 / `0.2592` balanced acc / `0.9262` FAR**).
- **Exercise:** Explain the difference between random row splits, temporal splits, and vehicle-disjoint LOVO splits.

## 11. Local SLM Inference
- **Study files:** `src/ai/model_manager.py`, `models/Qwen3-0.6B-Q4_K_M.gguf`, `tools/llama.cpp/llama-server.exe`.
- **Concepts:** Local OpenAI-compatible HTTP server (`127.0.0.1`), `-ngl 0` CPU-only reproducibility flag, `/no_think` prefix (`thinking_mode_default=false`, measured `2.67×` faster!), subprocess lifecycle management (`_unload_slm()`).
- **Exercise:** Inspect `benchmarks/live_qwen3_0_6b_results.json` and compare TTFT and E2E latency between `thinking=OFF` and `thinking=ON`.

## 12. Quantization & Memory Consumption
- **Study files:** `src/ai/model_manager.py` (`FORBIDDEN_QUANTS`), `config/profiles.yaml`.
- **Concepts:** `Q4_K_M` (`396.7 MB` weights on disk) expands with KV cache + runtime buffers to `~996–1,077 MB` peak RSS at `n_ctx=2048`. Blocking sub-4-bit quants (`Q2`, `Q3`, `IQ2`, `IQ3`) protects numeric/grammatical coherence.
- **Exercise:** Compare `peak_rss_mb` between `min_1gb_2c_minimal` (`78.98 MB`), `eco_2gb_2c_eco`, and `bal_4gb_2c_balanced` in `reports/benchmarks/whole_app_matrix_windows.csv`.

## 13. RAG & Deterministic Retrieval
- **Study files:** `src/storage/rag_indexer.py`, `src/storage/db.py`, `data/kb/dtc_starter.json`, `data/kb/service_notes.txt`.
- **Concepts:** Exact DTC dictionary lookup first; SQLite **FTS5 BM25** full-text search for notes (zero extra RAM overhead compared to heavy vector embeddings).
- **Exercise:** Add a test note query inside Python using `RAGIndexer.search("coolant thermostat", top_k=3)` and inspect the BM25 ranking.

## 14. AI Hallucination Prevention
- **Study files:** `src/diagnostics/rule_engine.py`, `src/ai/agent.py`, `tests/test_corrections_regression.py`.
- **Concepts:** *Code computes, model narrates.* `FactsPayload` holds authoritative readings; severe conditions (`overheat`, `oil pressure`, `brake/ABS`, critical voltage) bypass the SLM with fixed rule text; signal/unit/sign-preserving validator rejects swapped values, wrong units (`psi` vs `kPa`), flipped signs (`-18%` vs `+18%`), or invented numbers and falls back to deterministic templates.
- **Exercise:** Read `test_adversarial_ai_grounding_rejects_bad_claims` and design one new adversarial failure string.

## 15. FastAPI & WebSockets
- **Study files:** `src/main.py`.
- **Concepts:** Application factory `create_app()`, `lifespan` context manager (baseline priming + clean shutdown), REST endpoints (`/api/health`, `/api/system/metrics`, `/api/settings`, `/api/trends`, `/api/history`, `/api/chat`, `/api/voice`, `/api/fault/inject`), async `/ws` telemetry broadcast loop, `asyncio.to_thread()` for blocking SQLite/SLM calls.
- **Exercise:** Open `http://127.0.0.1:8000/docs` while AutoSage is running to explore the generated OpenAPI schema.

## 16. HTML, CSS & JavaScript Dashboard
- **Study files:** `src/ui/index.html`, `src/ui/styles.css`, `src/ui/app.js`.
- **Concepts:** Zero-build, zero-CDN offline SPA using CSS Grid, custom properties, inline SVG charts, `WebSocket` auto-reconnect, XSS-safe `esc()`, explicit `N/A` rendering, coverage-aware `LIMITED` / `INSUFFICIENT` slate pills (never misleading green `NORMAL`).
- **Exercise:** Open `src/ui/app.js` and trace `applyTelemetry(data)` from WebSocket message to DOM update.

## 17. Resource-Adaptive System Engineering
- **Study files:** `src/ai/model_manager.py`, `config/profiles.yaml`.
- **Concepts:** Five profiles (`minimal`, `eco`, `balanced`, `performance`, `headless`), `detect_effective_resources()` reading cgroup v2/v1 → Windows Job Object → explicit `env_override` → host `psutil`, `can_fit_slm()` RAM guard, `sequential` vs `warm_slm` vs `template_only` lifecycle strategies.
- **Exercise:** Run `pytest tests/test_e2e_app.py::test_resource_manager_5_profiles_and_graceful_fallback -v`.

## 18. Windows Job Objects
- **Study files:** `benchmarks/bench_matrix.py`, `src/ai/model_manager.py` (`_read_win_job_memory_limit_bytes`).
- **Concepts:** `ctypes` Win32 API calls (`CreateJobObjectW`, `SetInformationJobObject`, `AssignProcessToJobObject`, `QueryInformationJobObject`) + CPU affinity masks (`psutil.Process.cpu_affinity`). Understand why Job Objects enforce real kernel memory caps on Windows *without* claiming to be Linux VMs/cgroups.
- **Exercise:** Read `benchmarks/whole_app_workload.py` to trace how parent and child RSS are summed across the process tree.

## 19. WSL2 & Docker
- **Study files:** `docker/Dockerfile`, `docker/bench_matrix.sh`, `DEPLOYMENT_GUIDE.md`.
- **Concepts:** Building CPU-only Linux `llama-server` (`-DGGML_CUDA=OFF`), swap-disabled cgroup caps (`--memory=2g --memory-swap=2g --cpus=2`), running the exact same `whole_app_workload.py` inside Linux containers.
- **Exercise:** Explain why a Windows `.exe` (`llama-server.exe`) cannot run directly inside a `python:3.11-slim` Linux container.

## 20. Whisper.cpp & Piper TTS
- **Study files:** `src/ai/voice.py`, `tools/whisper/Release/`, `tools/piper/venv/`, `reports/benchmarks/voice_benchmark.json`.
- **Concepts:** MIT `whisper.cpp` (`b5130`, `ggml-tiny.en.bin`, `~192 MB` peak RSS, `~929 ms`) + GPL-3.0 `piper1-gpl` (`v1.9.2`, isolated venv, `en_US-lessac-low.onnx`, `~188 MB` peak process-tree RSS, `~1.4–3.1 s`), sequential unload on low-RAM profiles, PCM chime fallback when absent.
- **Exercise:** Listen to `reports/benchmarks/voice_samples/test_reply_piper.wav` locally and verify it matches the text passed to `VoicePipeline.synthesize_wav()`.

## 21. Windows Executable Launcher
- **Study files:** `launcher/AutoSageLauncher.cs`, `AutoSage.exe`.
- **Concepts:** Compiling a tiny (`11.5 KB`) native .NET WinForms launcher via built-in `csc.exe`, named `Mutex` duplicate-instance guard, `TcpListener` port conflict check (exit code `3`), health polling, `taskkill /PID <pid> /T /F` process-tree cleanup, external-dir / path-with-spaces compatibility.
- **Exercise:** Launch `AutoSage.exe --profile minimal --port 18600 --no-browser` from `C:\Windows\Temp` and inspect `logs/autosage_launcher.log`.

## 22. Testing & Debugging
- **Study files:** `tests/` (35 pytest tests), `reports/ui_screenshots/ui_verification_v2.json`.
- **Concepts:** Unit vs integration vs live SLM vs browser Playwright E2E vs adversarial grounding vs idempotency tests; tracking `PASS` / `FAIL` / `PARTIAL` / `NOT TESTED` honestly; never reporting mock tests as real benchmarks.
- **Exercise:** Run `.\.venv\Scripts\python.exe -m pytest -v` and inspect which tests hit the live `llama-server.exe` vs mocked stubs.

## 23. Open-Source Software Licensing
- **Study files:** `LICENSE` (Apache-2.0), `docs/THIRD_PARTY_NOTICES.md`, `docs/DATASET_ATTRIBUTIONS.md`, `reports/data/dataset_licence_audit.csv`.
- **Concepts:** Permissive licences (Apache-2.0, MIT, CC BY 4.0) vs copyleft (**GPL-3.0-or-later** for `piper1-gpl`, kept strictly in an isolated venv); distinguishing structured API metadata from README text; dataset attribution and GPS privacy obligations.
- **Exercise:** Check why `en_US-lessac-low` requires reviewing Blizzard 2013 Lessac terms before commercial redistribution.

## 24. Research Methodology
- **Study files:** `RESEARCH_METHODOLOGY.md`, `KNOWN_LIMITATIONS.md`, `COMPLETE_PROJECT_REPORT.md`.
- **Concepts:** Reproducibility (SHA-256 checksums, pinned versions, raw value preservation), falsifiability (testing hypotheses with negative results like LOVO collapse!), epistemic humility (separating DTC association, statistical anomalies, and confirmed faults), and honest hardware disclaimers (laptop vs Job Object vs Docker vs ARM64 Pi).
- **Exercise:** Summarize AutoSage in a 2-minute interview pitch covering problem, safety invariants, key AutoSense leakage discovery, whole-app memory footprint, and honest next steps.
