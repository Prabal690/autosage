# AutoSage — Project Roadmap

| Phase | Milestone | Status |
| :--- | :--- | :--- |
| **Phase A** | Unified pilot & 4-provider research DB (`VED`, `CANdid`, `Opel_Peugeot`, `Opel_Corsa_D`) | **DONE** |
| **Phase B** | Resumable ingestion, lineage fixes, exact coverage reports | **DONE** |
| **Phase C** | Reproducible EDA & plots (`reports/eda/`) | **DONE** |
| **Phase D** | Lean NumPy `RollingAnomalyDetector`, cold-start/hysteresis, safety triage | **DONE** |
| **Phase E** | Local `Qwen3-0.6B-Q4_K_M` via `llama-server.exe -ngl 0` + FTS5 + unit/sign/signal guard | **DONE** |
| **Phase F** | 5-profile resource manager (`minimal`, `eco`, `balanced`, `performance`, `headless`) | **DONE** |
| **Phase G** | Strict read-only OBD (`01,02,03,07,09`) & receive-only CAN safety enforcement | **DONE** |
| **Phase H** | Dashboard UI (coverage-aware `LIMITED`/`INSUFFICIENT`, zero CDN, mobile + desktop) | **DONE** |
| **Phase I** | Native `AutoSage.exe` launcher (tree kill, mutex, port check, external dir) | **DONE** |
| **Phase J** | Dataset licence audit, SHA-256 checksums, attributions, third-party notices | **DONE** |
| **Phase K** | **AutoSense-Data (5th provider)** unit-verified integration + LOVO validation | **DONE** |
| **Phase L** | Offline voice (`whisper.cpp b5130` + isolated GPL-3.0 `piper1-gpl v1.9.2`) | **DONE (prerecorded WAV)** / Live mic pending permission |
| **Phase M** | Whole-app Windows Job Object benchmark matrix (JSON + CSV + PNG) | **DONE** |
| **Phase N** | Docs consolidation & 24-section `docs/LEARNING_GUIDE.md` | **DONE** |
| **Future (Blocked/Deferred)** | WSL2 + Docker Linux cgroup benchmark matrix (`docker/bench_matrix.sh`) | **BLOCKED (awaiting Docker/WSL2 distro approval)** |
| **Future (Deferred)** | Physical ARM64 Raspberry Pi testing & authoritative SAE/OEM DTC table | **DEFERRED** |
| **Future (Deferred)** | GitHub public release (after rights review & explicit owner approval) | **POSTPONED** |
