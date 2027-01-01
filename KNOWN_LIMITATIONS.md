# AutoSage — Known Limitations

1. **No Independently Confirmed Mechanical-Fault Ground Truth:**
   - `VED`, `CANdid`, `Opel_Peugeot`, and `Opel_Corsa_D` contain **no** verified fault/DTC labels (CANdid annotations denote normal driver control actions, not faults).
   - `AutoSense-Data` provides **manually documented active DTCs** across only **8 diesel vehicles** (`5` with DTCs, `3` without). DTC presence ≠ confirmed root-cause mechanical component failure, and zero active DTCs ≠ guaranteed fault-free.
   - Supervised ML collapses under vehicle-disjoint Leave-One-Vehicle-Out evaluation on AutoSense (`RandomForest` balanced acc `0.2592`, FAR `0.9262`) due to tiny vehicle count, single-vehicle DTC classes, `76.89%` exact row duplicates, idle-only Peugeot Expert log, and `AAT`/`BARO` vehicle-ID shortcuts.
2. **Unidentified No-DTC Vehicles in AutoSense:** The dataset omits per-row `vehicle_id`. The 5 DTC-bearing runs match `README.md` uniquely, but the 3 no-DTC runs (`autosense_nodtc_run_2/4/8`) cannot be uniquely assigned among `SsangYong Rodius (2016)`, `Peugeot 308 (2015)`, and `Ford Fiesta (2013)`. Also `P1351` (listed for Peugeot Expert in README) is absent from XLSX columns.
3. **AutoSense Licence Metadata Discrepancy:** Both `README.md` and Figshare description release AutoSense under **CC BY 4.0**, while Figshare/GitHub structured API `license` fields return `null`. Similarly, `Opel_Peugeot` specifies Apache-2.0 in the Kaggle description while Kaggle API reports `"Other (specified in description)"`. See [dataset_licence_audit.csv](reports/data/dataset_licence_audit.csv).
4. **Undecoded Proprietary CAN Payloads:** CANdid (`59.4M` primary frames) and Corsa D RE CAN (`2.7M` frames) lack public DBC files; raw binary payloads are stored without guessing physical signals.
5. **Sensor Coverage Gaps & Missing Timestamps:**
   - `VED` lacks `ECT`, `MAP`, `IAT`, `VPWR`, and `LOAD_PCT`; `FUEL_RATE` is `~4%` overall.
   - `Opel_Corsa_D` primary `dataset.csv` `FUEL_USAGE_ML_MIN` is derived/estimated (held `NULL`).
   - `Opel_Peugeot` lacks timestamps (`peugeot_207_02` stays `<70°C` past `cold_start_max_samples=900`, producing `1,394/1,403` post-cap alerts).
   - `AutoSense` lacks timestamps completely (row order only).
6. **Unverified Starter Knowledge Base:** `data/kb/dtc_starter.json` and `data/kb/service_notes.txt` are AI-authored starter tables, **not** authoritative SAE J2012, ISO 15031-6, or OEM repair documentation.
7. **Legacy Track 1 Artifacts Deprecated:** Earlier `models/iso_forest_off.joblib` and `models/rf_shap_explainer.joblib` (trained with `99.6%` HEV/PHEV `RPM<=100` contamination and median imputation) remain unused/deprecated and are never loaded by runtime.
8. **Optional Voice Licensing Separation & Live Mic Untested:**
   - `OHF-Voice/piper1-gpl` (`v1.9.2`) is **GPL-3.0-or-later** and is isolated inside `tools/piper/venv/` separate from AutoSage's Apache-2.0 code.
   - Voice model `en_US-lessac-low` is trained on CSTR Blizzard 2013 Lessac — verify commercial redistribution permissions before distributing weights.
   - Real prerecorded WAV round-trip (`Piper → Whisper.cpp → exact text`) is verified; **live physical microphone recording was NOT tested** (requires explicit user permission).
9. **Virtual/Container Environment Gaps on This Host:**
   - **Docker** is not installed on this Windows laptop; **WSL2** reports `Default Version: 2` with **no installed Linux distributions**. Installing Ubuntu/Docker requires administrator approval and optional system changes — not performed silently.
   - Windows benchmarks use **Windows Kernel Job Objects + CPU affinity** (OS-level resource constraints, **NOT** Linux cgroups, **NOT** virtual machines, and **NOT** physical ARM64 Raspberry Pi measurements).
   - Windows `QueryInformationJobObject(None, ...)` inside nested IDE Job Objects may report `host_psutil` instead of the outer job handle limit when queried from a child process (documented transparently per benchmark JSON).
10. **Host `llama-cpp-python` Wheel Crash:** Prebuilt `llama-cpp-python` 0.3.38 wheel crashes with Windows `0xc000001d` on Ryzen 7 4800H; native CPU inference uses official `tools/llama.cpp/llama-server.exe` (`b13559`) with `-ngl 0`.
11. **Bounded Research DB Ingestion Scope:** `database/research/autosage_research.db` stores **872,273 telemetry rows** (complete `Opel_Peugeot` + complete `AutoSense` + bounded `VED` & `Corsa D`), **1,850,000 primary CAN frames** (all 10 CANdid vehicles + Corsa D RE CAN), **32,904 GPS rows** (all 69 CANdid logs), **512 events**, **17 interruptions**, and **28 refueling events**. Full `~22.4M` VED / `~59.4M` CANdid ingestion is available via `--mode full_all` (`reports/data/file_coverage_report.csv`).
12. **Not a Certified Diagnostic Tool:** AutoSage provides offline research/monitoring assistance only and must never substitute for professional mechanical inspection or be connected to safety-critical vehicle write interfaces.
13. **Local v2 Milestone Verification Gaps:** Live physical OBD-II/SocketCAN hardware testing, live browser UI verification (skipped in this session because Chrome remote debugging was unavailable and Playwright is not installed in `.venv`), physical ARM64 Raspberry Pi benchmarks, broader rights-cleared DTC reference coverage, and v2 release/packaging automation remain unverified/pending owner decisions. Replay timeline navigation scrubs *recorded events* rather than seeking the playback engine backward so streaming EWMA/Welford baselines and J1699 warm-up state semantics remain accurate.
