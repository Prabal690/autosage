# AutoSage — UI User Guide

AutoSage runs **100% locally and offline** at **`http://127.0.0.1:8000`** with zero external fonts, scripts, CDNs, or cloud APIs.

---

## 1. Starting & Stopping
- **Windows:** Double-click **`AutoSage.exe`** in `<repo-root>`. It launches the backend on `127.0.0.1:8000`, opens your default browser, and shows a compact control window. Click **Stop AutoSage** (or close the dialog) to cleanly terminate the entire process tree (backend Python + any child `llama-server.exe`).
- **Cross-Platform CLI:**
  ```bash
  python -m src.main --mode replay --profile eco --host 127.0.0.1 --port 8000
  ```

---

## 2. Dashboard Views

1. **Live Dashboard**
   - Displays **Vehicle Health** pill with **honest coverage-aware status**:
     - `LIMITED` (slate): fewer than 10/10 core sensors available — *"No anomaly detected in available readings"*. Never displays misleading green `NORMAL` when critical sensors like `ECT` or `VPWR` are absent.
     - `INSUFFICIENT` (slate): fewer than 2 core sensors available — *"Diagnostic evidence unavailable"*.
     - `NORMAL` (green): all 10/10 core sensors present with no anomalies or DTCs.
     - `MINOR` (amber) / `MAJOR` (red): threshold/anomaly/DTC triggered.
   - Displays **Sensor Coverage (`X / 10 core`)**, **Operating Context**, **Warm-Up Guard (J1699)**, and **Data Freshness**.
   - Missing measurements always display **`N/A`** (never fabricated zero).

2. **Diagnostic Assistant**
   - Ask diagnostic questions or click quick chips (**Vehicle Status**, **Explain P0171**, **Coolant Check**, **Test Abstention**).
   - Every card tags its source (`FIXED SAFETY RULE`, `LLAMA_SERVER`, `OFFLINE_TEMPLATE`, or `TEMPLATE FALLBACK (GUARD)`) and epistemic category (`OBSERVATIONS + POSSIBLE EXPLANATION (NOT CONFIRMED FAULT)`, `FIXED SAFETY RULE`, or `INSUFFICIENT EVIDENCE`).

3. **Historical Analytics**
   - Select any sensor and window (`24 Hours`, `7 Days`, `14 Days`) for deterministic SQLite aggregations (**Samples**, **Min**, **Max**, **Mean**, **Delta**) and inline SVG trend charts.

4. **Anomaly Log**
   - Separates statistical deviations from confirmed DTC records and distinguishes **`REPLAY`** vs **`INJECTED SIM`** rows.

5. **Settings & System Status**
   - Switch between **`Auto`**, **`Minimal`**, **`Eco`**, **`Balanced`**, **`Performance`**, and **`Headless`** profiles.
   - Inspect effective RAM limit & source (`host_psutil`, `cgroup_v2`, `win_job_object`, or `env_override`), CPU allocation (`CPU-only -ngl 0`), inference mode, `GGUF / llama-server` presence, **`Offline Voice`** readiness (`Whisper + Piper READY (offline)`), telemetry source, live `App RSS` / `SLM RSS` / `Combined RSS`, and FTS5 KB document count.
   - Replay-only fault simulation controls strictly affect local replay data and never transmit commands to a real vehicle.
