# AutoSage — Deployment & Packaging Guide

## 1. Portable Local Layout
AutoSage keeps large models, datasets, and optional GPL-3.0 voice tools **separate** from the tiny native launcher (`AutoSage.exe`, **`11,776` bytes**):

```text
AutoSage/
├── AutoSage.exe               # Lightweight Windows launcher (11.5 KB, csc.exe, no Electron)
├── src/                       # FastAPI backend, safety allow-lists, rule engine, offline UI
├── config/                    # profiles.yaml, pid_thresholds.yaml, normalization_policy.json
├── data/
│   ├── kb/                    # Starter DTC table + notes (SQLite FTS5, flagged unverified)
│   └── runtime/               # replay_ved_apache2.csv (Apache-2.0 ICE-only, zero GPS)
├── models/
│   ├── Qwen3-0.6B-Q4_K_M.gguf # Local SLM weights (keep separate from exe)
│   ├── whisper/               # Optional ggml-tiny.en.bin (MIT)
│   └── piper/                 # Optional en_US-lessac-low.onnx + .json (Blizzard 2013 Lessac)
├── tools/
│   ├── llama.cpp/             # Official llama-server CPU binary (MIT)
│   ├── whisper/Release/       # Official whisper-cli.exe b5130 CPU binary (MIT)
│   └── piper/venv/            # Isolated GPL-3.0 piper1-gpl v1.9.2 venv
├── logs/                      # Launcher logs (autosage_launcher.log)
└── docs/                      # LEARNING_GUIDE.md, DATASET_ATTRIBUTIONS.md, THIRD_PARTY_NOTICES.md
```

*Never bundle raw datasets (`data/raw/`, `data/unverified/`, `data/opel_peugeot/`), `database/research/*.db`, or research caches into public builds.*

---

## 2. Windows Setup & Launcher Build
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
# Optional dev/EDA/ML/test tools:
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
# Rebuild native Windows launcher (uses taskkill /T /F for full process-tree cleanup):
& "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:winexe /out:"AutoSage.exe" /reference:System.Windows.Forms.dll /reference:System.Drawing.dll "launcher\AutoSageLauncher.cs"
```

Supported `AutoSage.exe` CLI flags:
- `--profile auto|minimal|eco|balanced|performance|headless`
- `--port 8000` (default loopback `127.0.0.1:8000`; exits `3` on port conflict without terminating unrelated processes)
- `--no-browser` (automated/headless runs)

## 3. Linux / Cross-Platform Launch
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m src.main --mode replay --profile eco --host 127.0.0.1 --port 8000
```

## 4. Reproducible WSL2 + Docker Linux Benchmarking Setup
*Not executed on this Windows host because Docker is not installed and WSL2 has no Linux distro yet.* To enable Linux cgroup benchmarks (requires Administrator approval & possible reboot):
```powershell
# 1. Install Ubuntu under WSL2 (admin prompt; may request reboot):
wsl --install -d Ubuntu
# 2. Install Docker Desktop (WSL2 backend) from https://docs.docker.com/desktop/setup/install/windows-install/
# 3. Run the FULL-APP benchmark matrix (swap disabled, CPU-only -DGGML_CUDA=OFF):
bash docker/bench_matrix.sh
```

## 5. Offline Privacy & Safety Defaults
- Binds strictly to **`127.0.0.1`** by default (never `0.0.0.0` automatically).
- Zero cloud APIs, CDNs, online authentication, or telemetry uploads at runtime.
- OBD-II read-only allow-list (`01, 02, 03, 07, 09`); CAN receive-only.
- Public, versioned downloads are available from [GitHub Releases](https://github.com/Prabal690/autosage/releases). Review the included dataset and voice notices before enabling optional downloads.
