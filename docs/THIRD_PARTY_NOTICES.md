# AutoSage Third-Party Notices

AutoSage's own source code is licensed under **Apache-2.0** (see `LICENSE`). Third-party models, runtimes, datasets, and optional voice components retain their own upstream licences and obligations, kept strictly separate from AutoSage's Apache-2.0 source code.

## 1. Local Language Model & Inference Engine
| Component | Version / File | Upstream Source | Licence | Obligation Notes |
| :--- | :--- | :--- | :--- | :--- |
| **llama.cpp (`llama-server.exe`)** | `b13559` Windows CPU | https://github.com/ggml-org/llama.cpp | MIT | Retain copyright & permission notice if redistributed. |
| **Qwen3-0.6B-Q4_K_M.gguf** | Q4_K_M (`396,705,472` B, SHA-256 `ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a`) | Qwen Team (Alibaba Cloud) | Apache-2.0 | Include Apache-2.0 notice; model binary is NOT committed to git. |

## 2. Optional Offline Voice Stack (Separate from Core Runtime)
| Component | Version / File | Upstream Source | Licence | Obligation Notes |
| :--- | :--- | :--- | :--- | :--- |
| **whisper.cpp (`whisper-cli.exe`)** | `b5130` (`whisper-bin-x64.zip`) | https://github.com/ggml-org/whisper.cpp | MIT | Retain MIT notice; optional binary under `tools/whisper/`. |
| **Whisper `ggml-tiny.en.bin`** | `tiny.en` | https://huggingface.co/ggerganov/whisper.cpp (OpenAI Whisper weights) | MIT | Retain MIT notice; stored under `models/whisper/`. |
| **Piper (`piper1-gpl`)** | `v1.9.2` (`piper_tts-1.9.2-cp39-abi3-win_amd64.whl`) | https://github.com/OHF-Voice/piper1-gpl | **GPL-3.0-or-later** | **Separate copyleft runtime.** Invoked strictly as an optional external CLI/isolated environment — NOT statically linked or bundled inside AutoSage's Apache-2.0 code. Check GPL-3.0 compliance before any binary redistribution. |
| **Piper Voice `en_US-lessac-low`** | `en_US-lessac-low.onnx` | https://huggingface.co/rhasspy/piper-voices (dataset: CSTR Blizzard 2013 Lessac) | Blizzard 2013 Lessac licence (`https://www.cstr.ed.ac.uk/projects/blizzard/2013/lessac_blizzard2013/license.html`) | Research/non-commercial restrictions may apply depending on exact Blizzard 2013 Lessac terms — **do NOT redistribute voice weights commercially without legal review.** |

## 3. Research Datasets (Not Committed to Git)
See [DATASET_ATTRIBUTIONS.md](../docs/DATASET_ATTRIBUTIONS.md) and [dataset_licence_audit.csv](../reports/data/dataset_licence_audit.csv) for exact URLs, DOIs, checksums, and licence caveats covering:
1. `VED` (Apache-2.0)
2. `CANdid` (CC BY 4.0)
3. `Opel_Peugeot` (Apache-2.0 per Kaggle description; API metadata lists `"Other"`)
4. `Opel_Corsa_D` (CC BY 4.0 per Kaggle API; exact byte-size match)
5. `AutoSense` (CC BY 4.0 per `README.md`/description; API metadata field is `null`)

## 4. Starter Knowledge Base Disclaimer
`data/kb/dtc_starter.json` and `data/kb/service_notes.txt` are AI-authored starter tables for offline UI/RAG testing and are **NOT** authoritative SAE J2012, ISO 15031-6, or OEM repair documentation.

## 5. Python Dependencies
Runtime (`requirements.txt`) and development (`requirements-dev.txt`) packages carry their respective permissive licences (MIT, BSD-3-Clause, Apache-2.0, MPL-2.0 for optional tools). Run `pip show <pkg>` in `.venv` for exact installed versions.
