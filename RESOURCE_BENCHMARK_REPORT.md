# AutoSage — Whole-Application Resource Benchmark Report

> **Important Environment Disclosure:** All measurements below were collected on **native Windows 11 x86-64** (`AMD Ryzen 7 4800H`, `8` physical / `16` logical cores, `15.42 GB` RAM, `NVIDIA RTX 3050 Laptop GPU` unused because **`-ngl 0` CPU-only inference was enforced**). Constrained runs used **OS-level Windows Kernel Job Objects (`JOB_OBJECT_LIMIT_JOB_MEMORY`) + CPU affinity masks** — **NOT** virtual machines, **NOT** Linux Docker cgroups, and **NOT** physical ARM64 Raspberry Pi hardware. Host Windows pagefile remained active.

- **Raw JSON:** [whole_app_matrix_windows.json](reports/benchmarks/whole_app_matrix_windows.json)
- **CSV:** [whole_app_matrix_windows.csv](reports/benchmarks/whole_app_matrix_windows.csv)
- **Chart:** [whole_app_resource_matrix.png](reports/benchmarks/whole_app_resource_matrix.png)
- **Voice JSON:** [voice_benchmark.json](reports/benchmarks/voice_benchmark.json)

---

## 1. Whole-Application Resource Matrix (`FastAPI + SQLite + Replay + Diagnostics + FTS5 + Qwen3-0.6B -ngl 0 + Guard`)
Each case executed `60` replay ticks, `20` SQLite `/api/trends` calls, `/` UI fetch, and `3` end-to-end `/api/chat` queries inside an isolated child process tree.

| Case | Enforced Mem / CPU | Profile (`ctx`/`t`) | Startup (ms) | Peak Tree RSS (MB) | Job Peak Commit (MB) | Telemetry (rows/s) | Avg SQL API (ms) | Cold / Avg / P95 Chat (ms) | Actual Backend (`3/3`) | Guard Hits |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- | :--- | ---: |
| `min_1gb_2c_minimal` | `1.0 GB` / `2c` | `minimal` (`512`/`2`) | `498.29` | **`78.98`** | `541.44` | `573.2` | `277.27` | `303.05` / **`308.29`** / `326.04` | `offline_template` (3/3) | `0` |
| `eco_2gb_2c_eco` | `2.0 GB` / `2c` | `eco` (`2048`/`2`) | `475.25` | **`996.48`** | `1,132.03` | `511.5` | `281.61` | `10,587.44` / **`11,577.80`** / `12,556.57` | `llama_server` (3/3) | `1` |
| `bal_4gb_2c_balanced` | `4.0 GB` / `2c` | `balanced` (`2048`/`2`) | `532.89` | **`1,063.18`** | `1,259.13` | `358.1` | `257.39` | `10,687.50` / **`10,578.62`** / `10,687.50` | `llama_server` (3/3) | `1` |
| `perf_8gb_2c_perf` | `8.0 GB` / `2c` | `performance` (`4096`/`2`) | `548.40` | **`1,282.38`** | `1,480.78` | `421.6` | `273.07` | `9,892.46` / **`9,984.88`** / `11,127.75` | `llama_server` (3/3) | `1` |
| `cpu_4gb_1c_balanced` | `4.0 GB` / `1c` | `balanced` (`2048`/`1`) | `442.43` | **`1,062.60`** | `1,259.84` | `579.3` | `266.40` | `11,268.28` / **`10,476.69`** / `11,268.28` | `llama_server` (3/3) | `0` |
| `cpu_4gb_4c_balanced` | `4.0 GB` / `4c` | `balanced` (`2048`/`4`) | `445.43` | **`1,093.68`** | `1,254.82` | `559.7` | `258.60` | `6,469.90` / **`6,259.50`** / `7,869.63` | `llama_server` (3/3) | `1` |
| `cpu_4gb_8c_balanced` | `4.0 GB` / `8c` | `balanced` (`2048`/`8`) | `431.38` | **`1,062.00`** | `1,258.36` | `557.4` | `261.87` | `4,881.11` / **`4,102.78`** / `4,881.11` | `llama_server` (3/3) | `1` |
| `native_unconstrained` | host / `16` logical | `performance` (`4096`/`8`, auto) | `456.49` | **`1,286.18`** | `N/A` | `582.6` | `266.02` | `4,202.11` / **`3,678.52`** / `4,202.11` | `llama_server` (3/3) | `1` |

**Note on `detected_limit_source`:** On all 7 constrained runs, Windows `AssignProcessToJobObject` succeeded (`job_object_assigned=true`) and enforced commit ceilings (`541–1,481 MB` peak commit). However, querying `QueryInformationJobObject(None, ...)` from inside the nested child returned `host_psutil` (`15.42 GB`); `AUTOSAGE_CPU_LIMIT` was explicitly flagged `is_env_override=true` on CPU-capped runs and `false` on `native_unconstrained`.

---

## 2. Separate Browser Overhead & Combined Estimate
- **Headless Chromium Playwright RSS delta (all 5 dashboard views loaded):** **`+231.74 MB`** (`ui_verification_v2.json`).
- **Estimated Combined Eco (2 GB target):** `996.48 MB` (whole app + `llama-server`) + `231.74 MB` (browser) = **`1,228.22 MB`**, leaving **`~820 MB` headroom** within `2,048 MB` on x86-64 Windows. *(ARM64 Raspberry Pi OS/browser headroom remains untested.)*

---

## 3. Standalone Model & Offline Voice Benchmarks
- **`Qwen3-0.6B-Q4_K_M.gguf` (`b13559`, `n_ctx=2048`, CPU):** `thinking=OFF` → load `1,820.64 ms`, TTFT `712.76 ms`, E2E `1,464.34 ms`, `50.99 tok/s` (vs `thinking=ON` E2E `3,908.98 ms`, **`2.67×` slower**). See `benchmarks/live_qwen3_0_6b_results.json`.
- **Offline Voice (`Whisper.cpp b5130` + `Piper1-gpl v1.9.2` isolated venv):**
  - `Piper TTS` (`en_US-lessac-low.onnx`): cold `3,145.82 ms`, warm `1,439.47 ms`, true process-tree peak RSS **`188.26 MB`**, `78,892` B WAV (`2.46 s` @ `16 kHz`).
  - `Whisper.cpp STT` (`ggml-tiny.en.bin`): **`929.28 ms`**, peak RSS **`192.40 MB`**, exact transcript match (`"What is the current health status of the vehicle?"`).
  - Sequential `active_residents` after turn: `[]` (fully unloaded).

## 4. Linux Docker Status
**NOT TESTED on this host:** Docker is not installed and WSL2 has no installed Linux distribution. `docker/Dockerfile` (`-DGGML_CUDA=OFF`) and `docker/bench_matrix.sh` have been updated to execute `benchmarks/whole_app_workload.py` end-to-end once Docker/WSL2 is approved and installed.
