# VehicleGPT — Step 0 Architecture & Honesty Audit

**Audit Scope:** Read-only inspection and runtime RSS measurement of all existing code, configuration, data, benchmarks, and tests against the 7 non-negotiable core design principles. No source code was modified during this step.

---

## 1. Idle RAM (RSS) Measurements & Heaviest Dependencies

Measured on Windows 11 / Python 3.11.9 (`.venv`) using `psutil.Process(os.getpid()).memory_info().rss`:

- **Baseline Python interpreter:** `16.92 MB`
- **Isolated `import src.main`:** `238.35 MB`
- **Sequential cumulative import (`yaml` through `src.main`):** `243.75 MB`

### Isolated & Incremental RSS by Dependency

| Dependency / Module | Isolated RSS (MB) | Cumulative Delta in Order (MB) | Impact on 2 GB Eco Tier |
| :--- | ---: | ---: | :--- |
| `shap` (pulls `numba`, `llvmlite`, `pandas`, `sklearn`) | **220.45** | +39.89 (after `numba`/`sklearn`/`pandas`) | **Critical** — consumes ~11% of 2 GB RAM alone |
| `sklearn` (`scikit-learn` + `scipy` + `numpy`) | **144.33** | +66.66 (base) + 15.82 (`manifold`/`cluster`/`ensemble`) | **High** — loaded solely for `IsolationForest` & `t-SNE`/`DBSCAN`/`RF` |
| `pandas` | **77.52** | +49.08 | **High** — pulled in unnecessarily by `shap` (`src/` never imports `pandas`) |
| `numba` / `llvmlite` | — | +19.49 | **Medium** — pulled in solely by `shap` |
| `fastapi` (+ `starlette`, `pydantic`) | **41.62** | +12.13 | Expected web server footprint |
| `obd` (`python-OBD`, `pint`, `pyserial`) | **40.45** | +5.94 | Expected when OBD adapter enabled |
| `scipy` | **29.35** | +0.46 (after `pandas`) | Pulled by `sklearn` |
| `sqlite_vec` | **28.64** | +11.32 | Vector extension (can be replaced by built-in SQLite FTS5) |
| `numpy` | **28.34** | 0.00 (after `sqlite_vec`) | Lightweight numeric core |

**Key Finding:** [src/diagnostics/anomaly_detector.py](src/diagnostics/anomaly_detector.py#L33) claims `<50 MB RAM` in its docstring, but importing `src.main` currently consumes **238.35–243.75 MB RSS** at idle—mostly due to `shap` + `numba` + `pandas` + `sklearn` (~204 MB combined). Removing `shap` and `sklearn.manifold.TSNE`/`DBSCAN` will recover ~190+ MB before any model is loaded.

### Installed Local Inference Binaries / Weights Check
- `llama-server`: **Not installed** (`None`)
- `llama-cpp-python`: **Not installed**
- `whisper-cli`: **Not installed** (`None`)
- `piper`: **Not installed** (`None`)
- `models/` directory: **Empty / absent** (`[]`)

---

## 2. Module-by-Module Compliance Audit

| Module / File | Principle Compliance | Violations & Gaps |
| :--- | :--- | :--- |
| [src/storage/db.py](src/storage/db.py) | P1: Pass<br>P5: Gap (local clear) | Deterministic SQL/Python queries only. No SQLite FTS5 table yet (uses `sqlite-vec` `vec0` exclusively). `clear_active_dtcs()` (L236–L250) clears local SQLite rows, which is fine locally, though UI/API `clear` naming should clearly not imply ECU DTC clearing. |
| [src/storage/rag_indexer.py](src/storage/rag_indexer.py) | P4: Pass<br>P7: Fail (data) | Uses `LocalTextEmbedder` + `sqlite-vec` instead of SQLite FTS5 first (violates Package D design). Indexes unverified `dtc_database.json` and `service_guide.txt`. |
| [src/ingestion/adapter.py](src/ingestion/adapter.py) | P1: Pass<br>P5: Incomplete | Normalizes SAE J1979 PIDs and enforces 30s J1699 warm-up guard. Does not define OBD Mode allow-list or read-only contract. |
| [src/ingestion/replay_source.py](src/ingestion/replay_source.py) | P7: Fail (synthetic CSV) | Reads synthetic `data/sample_replay.csv`. Applies synthetic Gaussian/Lorenz faults and emits synthetic DTCs (`P0217`, `P0171`, `P0505`, `P0562`, `P0300`) directly coupled to `ReplaySource`. |
| [src/ingestion/obd_source.py](src/ingestion/obd_source.py) | **P5: FAIL** | **No OBD-II Mode allow-list (`01, 02, 03, 07, 09`)** enforced in code. Nothing explicitly rejects Mode `04` (`CLEAR_DTC`), Mode `08`, Mode `0A`, or arbitrary write/AT commands. Queries Mode `01` PIDs and `GET_DTC` (`03`) only; Modes `02`, `07`, `09` are absent. No read-only unit tests exist. |
| [src/ingestion/can_source.py](src/ingestion/can_source.py) | **P5: Partial / Untested** | Only calls `sock.recv(16)` (no `send` path), **but** has no explicit listen-only guard/rejection for transmit attempts, initializes `_state` with hardcoded synthetic defaults (L35–L50) instead of `None`/unknown until frames arrive, and has zero unit tests. |
| [src/diagnostics/anomaly_detector.py](src/diagnostics/anomaly_detector.py) | **P2: FAIL** | Uses `TSNE` + `DBSCAN` (non-streaming, recomputes 2D embedding every 1 Hz tick; L200–L250) and `IsolationForest` trained on synthetic `_seed_reference_baselines()` (L106–L138). Claims `<50 MB RAM` (L33) while pulling ~144 MB (`sklearn`). |
| [src/diagnostics/shap_explainer.py](src/diagnostics/shap_explainer.py) | **P2: FAIL** | Trains `RandomForestClassifier` per anomaly on synthetic Gaussian jitter (`X_anom`, L55–L69) around the single test snapshot itself—never validated on held-out fault data—and pulls `shap` + `numba` + `pandas` (**220.45 MB RSS**). |
| [src/diagnostics/triage.py](src/diagnostics/triage.py) | P2: Partial<br>P6: Partial | Threshold rules classify `NORMAL`/`MINOR`/`MAJOR` and trigger `voice_alert` on `MAJOR`, **but** does not emit ranked multi-hypothesis diagnostic objects with supporting evidence for the rule engine. |
| [src/ai/model_manager.py](src/ai/model_manager.py) | P4: Pass<br>P7: Partial | Implements Eco/Balanced/Performance profiles and `offline_template` fallback. `config/profiles.yaml` sets `Qwen3-0.6B` with `Q4_K_S` (user requested `Q4_K_M` for real GGUF validation). No real GGUF downloaded/measured yet. `install.sh` references unverified HuggingFace filenames. |
| [src/ai/tools.py](src/ai/tools.py) | P1: Pass | Deterministic SQLite tools (`get_live_snapshot`, `get_sensor_trend`, `get_active_dtcs`, `get_recent_anomalies`). Never lets SLM generate SQL. |
| [src/ai/belief_state.py](src/ai/belief_state.py) | P3: Pass | Rule-based keyword domain classifier and sensor-first slot filling. |
| [src/ai/agent.py](src/ai/agent.py) | **P1, P2, P6: FAIL** | **P1/P6:** No post-generation check verifying every number in SLM output exists in the facts payload. `FEW_SHOT_EXAMPLES` (L30–L58) injects hardcoded numbers (`116.4°C`, `+18.2%`, `10.9V`).<br>**P2:** Diagnostic reasoning is asked of the SLM via 4-Step CoT prompt instead of a deterministic rule engine producing ranked hypotheses.<br>**P6:** `MAJOR` conditions (`ECT > 110°C`, `P0217`, `P0562`) still invoke the SLM for answer text instead of fixed non-model warning text.<br>**P4:** SLM and template fallback do not consume a single unified `FactsPayload` structure. |
| [src/ai/voice.py](src/ai/voice.py) | P4: Pass | Wraps `whisper.cpp` / `Piper TTS` / optional `openWakeWord` with sequential Eco unloading and PCM tone fallback. Currently untested against real `whisper-cli` / `piper` binaries on this host. |
| [src/main.py](src/main.py) | P5: Partial | Wires FastAPI, WebSockets, and Replay/OBD/CAN. No read-only enforcement check on adapter startup; `fault/inject` `clear` calls `db.clear_active_dtcs()`. |
| [src/ui/](src/ui/index.html) | N/A | 3-screen swipe UI (`index.html`, `app.js`, `styles.css`). Per rules, UI stack is unchanged. |
| [benchmarks/run_bench.py](benchmarks/run_bench.py) | **Honesty Fail** | Prints `pp512 = 84.0 / 52.0` and `tg128 = 19.5 / 12.8` and `100.0%` accuracy from `DRY_RUN_CALIBRATED` with a hardcoded `sim_llm` (L114–L146). Missing TTFT, voice latency, and real GGUF measurements. |
| [install.sh](install.sh) | **P7 / Packaging Fail** | Not tested on ARM64 Linux; references unverified GGUF filenames (`Qwen3-0.6B-Q4_K_S.gguf`); missing `LICENSE` (Apache-2.0), `CONTRIBUTING.md`, `DATA_SOURCES.md`, and CI workflows. |

---

## 3. Explicit Inventory of Mocked, Dry-Run, and Synthetic Artifacts

1. **Telemetry Data ([data/sample_replay.csv](data/sample_replay.csv)):** 100% synthetic (360 rows generated via Python `math.sin` + `random.uniform` in Phase 1). Not real vehicle telemetry.
2. **DTC Table ([data/dtc_database.json](data/dtc_database.json)):** 19 AI-authored OBD-II definitions with no verified SAE/open-dataset provenance or license.
3. **Service Manual ([data/manuals/service_guide.txt](data/manuals/service_guide.txt)):** AI-authored placeholder guide with no verified OEM/open source or license.
4. **Anomaly Detector Baselines ([src/diagnostics/anomaly_detector.py#L106-L138](src/diagnostics/anomaly_detector.py#L106-L138)):** Synthetic Gaussian baselines (`_seed_reference_baselines`) seeded into `IsolationForest` and `t-SNE+DBSCAN`.
5. **SHAP Training Data ([src/diagnostics/shap_explainer.py#L55-L69](src/diagnostics/shap_explainer.py#L55-L69)):** Synthetic Gaussian jitter (`noise = rng.normal(0.0, 0.03, ...)`) around a single test snapshot used to train `RandomForestClassifier` at runtime.
6. **SocketCAN Initial State ([src/ingestion/can_source.py#L35-L50](src/ingestion/can_source.py#L35-L50)):** Hardcoded synthetic sensor values (`ECT: 88.0`, `VPWR: 13.9`, etc.) instead of `None` before real CAN frames arrive.
7. **Benchmark Suite ([benchmarks/run_bench.py#L114-L147](benchmarks/run_bench.py#L114-L147)):** `sim_llm` string-matching mock + hardcoded throughput constants (`84.0` / `19.5` and `52.0` / `12.8` tok/s) reported under `DRY_RUN_CALIBRATED`.
8. **Agent Tests ([tests/test_agent.py#L59-L72](tests/test_agent.py#L59-L72)):** Tested only with `mock_slm` and `offline_template` fallback; zero tests against a real `Qwen3-0.6B` GGUF model.
9. **Voice Pipeline & Tests ([src/ai/voice.py#L171-L173](src/ai/voice.py#L171-L173), [tests/test_voice.py#L37-L46](tests/test_voice.py#L37-L46)):** Tested only with `mock_stt` / `mock_tts` and `pcm_tone_fallback`; real `whisper.cpp` and `Piper TTS` binaries are not installed on this host.

---

## 4. Direct Violations of Principles 1–7

- **Principle 1 ("Code computes, the model narrates; never source of a number"):**
  - `src/ai/agent.py` lacks numeric verification against the facts payload and embeds hardcoded numbers in `FEW_SHOT_EXAMPLES` (L30–L58).
- **Principle 2 ("Reasoning lives in a rule engine, not the model"):**
  - `src/ai/agent.py` pushes diagnostic reasoning into `SYSTEM_PROMPT_4STEP` CoT instead of an inspectable rule engine producing ranked hypotheses with supporting evidence.
  - `src/diagnostics/anomaly_detector.py` (`t-SNE + DBSCAN`) and `src/diagnostics/shap_explainer.py` (`RF + SHAP` fitted on synthetic jitter) are unsuitable for streaming on a 2 GB Pi and violate the `<50 MB` footprint.
- **Principle 3 ("Rule/template routing first; thinking mode not default without measurement"):**
  - `src/ai/agent.py` enables `thinking_mode=True` on `AI_RETRIEVAL` (L356) without measured latency on `Qwen3-0.6B`.
- **Principle 4 ("Work with no model loaded from same facts payload"):**
  - Template fallbacks exist in `src/ai/agent.py` (`_render_kb_fallback`, `_render_rag_fallback`), but they do not share a single structured `FactsPayload` object with the SLM narrator.
- **Principle 5 ("Read-only by design: OBD Modes 01/02/03/07/09 only; CAN listen-only; no clearing DTCs"):**
  - `src/ingestion/obd_source.py` has no Mode allow-list (`01, 02, 03, 07, 09`) and no rejection of `Mode 04` / write commands.
  - `src/ingestion/can_source.py` lacks an explicit listen-only/no-transmit guard and unit tests.
- **Principle 6 ("Number guard; verified DTC table; fixed non-model severe warnings"):**
  - `src/ai/agent.py` has no number guard rejecting ungrounded SLM numbers and does not force fixed non-model warning text for severe conditions (`overheat`, `oil pressure`, `brake` codes, `MAJOR` triage).
- **Principle 7 ("Apache-2.0, permissive models, recorded source & licence for all data"):**
  - Missing `LICENSE` (Apache-2.0), `CONTRIBUTING.md`, and `DATA_SOURCES.md`.
  - All data files (`sample_replay.csv`, `dtc_database.json`, `service_guide.txt`) lack recorded provenance/licences and are synthetic or AI-authored.

---

## 5. Planned Work Packages (Pending Approval)

1. **Package A (Honesty & Measurement):** Rename dry-run outputs so they cannot be mistaken for real scores; add latency/RSS/TTFT/tok/s measurement scripts; download real `Qwen3-0.6B` (`Q4_K_M`) GGUF and measure live on Eco tier.
2. **Package B (Anomaly Detection):** Replace `t-SNE+DBSCAN` with streaming per-context rolling z-score/EWMA + threshold rules; drop `SHAP`/`RandomForest` (recovering ~200 MB RSS) and evaluate `IsolationForest` against the rolling baseline on held-out data.
3. **Package C (Real Data):** Add Apache-2.0 **Vehicle Energy Dataset (VED)** loader mapped to unified schema; document download in `DATA_SOURCES.md`; restrict fault injection strictly to independent test fixtures.
4. **Package D (Retrieval):** Exact DTC code lookup + SQLite `FTS5` primary manual search; drop `sqlite-vec` unless `FTS5` measurably fails on a test set; flag AI-authored `dtc_database.json` / `service_guide.txt` as unverified in `DATA_SOURCES.md`.
5. **Package E (Safety Tests):** Unit tests for OBD Mode allow-list (`01,02,03,07,09`), CAN listen-only enforcement, SLM output number guard, and fixed severe warning text.
6. **Package F (Packaging):** Add `LICENSE` (Apache-2.0), `CONTRIBUTING.md`, Linux + Windows GitHub Actions CI, and ARM64 status in `install.sh` / docs.
