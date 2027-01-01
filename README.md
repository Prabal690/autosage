# AutoSage

**Offline-first, resource-adaptive, read-only automotive diagnostic AI framework** designed for resource-constrained hardware (~2 GB RAM target) and local workstation development — zero cloud APIs, zero external CDNs, and zero required online authentication.

> **Safety Notice:** AutoSage is strictly a **monitoring and diagnostic-assistance system**. It allow-lists only read-only OBD-II Modes `01, 02, 03, 07, 09` (blocking `04` clear DTCs, `08` actuator control, `0A`, and unknown commands), keeps CAN interfaces receive-only, and never emits vehicle-control commands. AutoSage is **not** a certified diagnostic tool or substitute for professional inspection.

---

## Key Highlights

- **Ultra-Lean Runtime (`~59–79 MB` Idle/Template RSS):** Pure Python + NumPy rolling EWMA/Welford z-score detector (`RollingAnomalyDetector`), deterministic rule engine (`rule_engine.py`), and built-in **SQLite FTS5** retrieval — zero `scikit-learn`, `shap`, `pandas`, `t-SNE`, `DBSCAN`, or `sqlite-vec` in core runtime (`requirements.txt`).
- **Neurosymbolic Grounding ("Code Computes, Model Narrates"):** All numbers, trends, and hypotheses come from deterministic Python/SQL (`FactsPayload`). The local `Qwen3-0.6B-Q4_K_M.gguf` SLM (`llama-server -ngl 0` CPU-only) only phrases verified facts. A signal-aware, unit-aware, sign-preserving guard rejects ungrounded values and falls back to deterministic templates. Severe conditions (`P0217`, `P0520`, `C0035`, `ECT > 110°C`, critical voltage) always emit fixed non-model safety warnings.
- **Diagnostic Session Timeline (`v2.0.0-rc.1`):** Durable session identity (`replay`, `obd`, `can`, `legacy`), idempotent transactional v1→v2 SQLite migration, accurate per-signal freshness & SocketCAN length validation, DTC provenance (`UNVERIFIED_STARTER_ENTRY` / `UNAVAILABLE`) with `AUTOSAGE_OBSERVATION` snapshots, bounded timeline events, and allowlisted Markdown report export excluding GPS/VIN/raw paths.
- **Honest Telemetry & Coverage Semantics:** Missing sensors always show `N/A` (never fabricated `0`). Incomplete telemetry shows slate **`LIMITED`** (`X/10 core`, *"No anomaly detected in available readings"*) or **`INSUFFICIENT`** — never misleading green `NORMAL`.
- **5-Provider Research Pipeline & Leakage-Aware Validation:** Integrates **VED**, **CANdid**, **Opel/Peugeot**, **Opel Corsa D**, and **AutoSense-Data** (`database/research/autosage_research.db`, kept local/gitignored) with `(source_id, source_row)` provenance, unit verification (catching AutoSense `°F`/`psi`/`lb/s` vs README), and honest **Leave-One-Vehicle-Out (LOVO)** evaluation exposing within-vehicle split leakage (`1.0000` leaky RF F1 vs `0.2592` balanced accuracy LOVO).
- **Resource-Adaptive Profiles:** `minimal` (template-only, `79 MB`), `eco` (`2048 ctx`, sequential, `996 MB`), `balanced` (`2048 ctx`, warm SLM), `performance` (`4096 ctx`), and `headless`, with cgroup v2/v1, Windows Job Object, and explicit `env_override` awareness.
- **Optional Offline Voice:** MIT `whisper.cpp` (`b5130`, `tiny.en`) + separately isolated GPL-3.0 `OHF-Voice/piper1-gpl` (`v1.9.2`) — text diagnostics work identically with voice absent.

---

## Architecture

```mermaid
flowchart LR
    A["Read-Only Ingestion<br/>(VED Replay / OBD 01,02,03,07,09 / CAN RX-only)"] --> B["30s J1699 Warm-Up Guard<br/>+ Powertrain State Classifier"]
    B --> C["SQLite + FTS5<br/>(Telemetry, DTCs, Anomalies, Starter KB)"]
    B --> D["Rolling EWMA + Z-Score<br/>+ Hysteresis & Safety Rules"]
    D --> E["Rule Engine -> FactsPayload<br/>(Fixed Severe Warnings + Hypotheses)"]
    C --> E
    E --> F["Qwen3-0.6B Q4_K_M (llama-server -ngl 0)<br/>+ Unit/Sign/Signal Guard + Template Fallback"]
    E --> G["FastAPI + WebSocket<br/>Zero-CDN Dark Automotive UI"]
    F --> G
```

---

## Screenshots

| Live Dashboard (Desktop) | Settings & System Status |
| :---: | :---: |
| ![Live Dashboard](reports/ui_screenshots/01_live_desktop_v2.png) | ![Settings & System Status](reports/ui_screenshots/05_settings_desktop_v2.png) |

---

## Quickstart (Download a Release)

Download the latest release from [GitHub Releases](https://github.com/Prabal690/autosage/releases/latest). Python 3.11 and an internet connection for initial dependency installation are required. The included replay demo runs locally without vehicle hardware or AI model downloads.

- **Windows:** Download and extract the Windows ZIP, then double-click `Setup-AutoSage.cmd`. Once setup finishes, use `AutoSage.exe` to launch the dashboard again.
- **Linux / macOS:** Download and extract the tar.gz archive, open a terminal in the extracted folder, and run `bash install.sh && bash start.sh`. Open `http://127.0.0.1:8000`.

For source development, clone the repository:

```bash
git clone https://github.com/Prabal690/autosage.git
cd autosage
```

### Windows (One-Command Setup + `AutoSage.exe` Included)
```powershell
# Minimal / instant template mode:
.\install.ps1

# Full local SLM (Qwen3-0.6B Q4_K_M + llama-server CPU) + optional offline voice:
.\install.ps1 -WithSLM -WithVoice
```
Then simply double-click **`AutoSage.exe`** (or run `.\.venv\Scripts\python.exe -m src.main --mode replay --profile eco --host 127.0.0.1 --port 8000`). Open **`http://127.0.0.1:8000`** in your browser.

### Linux / macOS
```bash
bash install.sh              # template mode
WITH_SLM=1 bash install.sh   # builds CPU-only llama-server + downloads Qwen3-0.6B GGUF
source .venv/bin/activate
python -m src.main --mode replay --profile eco --host 127.0.0.1 --port 8000
```

> **What is excluded from Git (for size, privacy, and licensing compliance):** Raw third-party datasets, GPS trajectories, local research SQLite DBs, `Qwen3-0.6B-Q4_K_M.gguf` (`397 MB`), `tools/` binaries (including separately licensed GPL-3.0 `piper1-gpl`), and Blizzard 2013 Lessac voice weights. `install.ps1` / `install.sh` fetch optional runtimes and models directly from upstream sources. See [docs/THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md).

---

## Testing & Benchmarks

```bash
pip install -r requirements-dev.txt
python -m src.ingestion.signal_validation   # 12/12 normalization policy checks
pytest -v                                   # 35 tests (auto-skips tests requiring local DB/GGUF)
python -m benchmarks.bench_matrix           # Whole-app Windows Job Object benchmark matrix
bash docker/bench_matrix.sh                 # Whole-app Linux Docker cgroup benchmark matrix
```

---

## Key Documentation
- [COMPLETE_PROJECT_REPORT.md](COMPLETE_PROJECT_REPORT.md) — consolidated status, DB counts, metrics & results
- [RESOURCE_BENCHMARK_REPORT.md](RESOURCE_BENCHMARK_REPORT.md) — whole-app RAM/CPU matrix & browser overhead
- [APPLICATION_TEST_REPORT.md](APPLICATION_TEST_REPORT.md) — acceptance matrix (`PASS`/`PARTIAL`/`NOT TESTED`)
- [RESEARCH_METHODOLOGY.md](RESEARCH_METHODOLOGY.md) — data semantics, unit audit & LOVO evaluation
- [reports/evaluation/AUTOSENSE_VALIDATION_REPORT.md](reports/evaluation/AUTOSENSE_VALIDATION_REPORT.md) — AutoSense leakage audit & LOVO results
- [UI_USER_GUIDE.md](UI_USER_GUIDE.md) & [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md) — usage & packaging
- [docs/LEARNING_GUIDE.md](docs/LEARNING_GUIDE.md) — 24-topic study guide tied directly to AutoSage's code
- [DATA_SOURCES.md](DATA_SOURCES.md), [docs/DATASET_ATTRIBUTIONS.md](docs/DATASET_ATTRIBUTIONS.md), [docs/THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md) — provenance & licensing
- [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) & [CONTRIBUTING.md](CONTRIBUTING.md)

---

## License
AutoSage source code is released under the **Apache License 2.0** (see [LICENSE](LICENSE)). Third-party datasets, models, and optional GPL-3.0 `piper1-gpl` carry separate upstream licences — see [docs/THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md). Raw datasets, GPS traces, and model binaries are **not** included in this repository.
