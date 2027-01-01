#!/usr/bin/env bash
set -euo pipefail

# AutoSage Offline Linux Installer (CPU-only defaults, lean runtime)
# Auto-detects RAM, sets up .venv, optionally builds llama.cpp & whisper.cpp CPU binaries,
# and downloads Qwen3-0.6B-Q4_K_M.gguf.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODELS_DIR="${ROOT_DIR}/models"
mkdir -p "${MODELS_DIR}/whisper" "${MODELS_DIR}/piper" "${ROOT_DIR}/tools/llama.cpp"

detect_ram_gb() {
  if [[ -r /proc/meminfo ]]; then
    local kb
    kb=$(awk '/MemTotal:/ {print $2}' /proc/meminfo)
    awk -v kb="${kb}" 'BEGIN { printf "%.2f", kb / (1024*1024) }'
  elif command -v sysctl >/dev/null 2>&1; then
    local bytes
    bytes=$(sysctl -n hw.memsize)
    awk -v b="${bytes}" 'BEGIN { printf "%.2f", b / (1024*1024*1024) }'
  else
    echo "4.00"
  fi
}

RAM_GB="$(detect_ram_gb)"
PROFILE="balanced"
if awk "BEGIN { exit !(${RAM_GB} <= 1.5) }"; then
  PROFILE="minimal"
elif awk "BEGIN { exit !(${RAM_GB} <= 2.5) }"; then
  PROFILE="eco"
elif awk "BEGIN { exit !(${RAM_GB} > 5.5) }"; then
  PROFILE="performance"
fi

echo "[AutoSage] Detected RAM: ${RAM_GB} GB -> Profile: ${PROFILE}"

echo "[AutoSage] Setting up Python virtual environment..."
python3 -m venv "${ROOT_DIR}/.venv"
source "${ROOT_DIR}/.venv/bin/activate"
pip install --upgrade pip
pip install -r "${ROOT_DIR}/requirements.txt"

BUILD_DIR="${ROOT_DIR}/.build"
mkdir -p "${BUILD_DIR}"

if [[ "${WITH_SLM:-0}" == "1" ]]; then
  if [[ ! -x "${ROOT_DIR}/tools/llama.cpp/llama-server" ]] && ! command -v llama-server >/dev/null 2>&1; then
    echo "[AutoSage] Building CPU-only llama-server..."
    if [[ ! -d "${BUILD_DIR}/llama.cpp" ]]; then
      git clone --depth 1 https://github.com/ggml-org/llama.cpp "${BUILD_DIR}/llama.cpp"
    fi
    cmake -S "${BUILD_DIR}/llama.cpp" -B "${BUILD_DIR}/llama.cpp/build" -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=OFF
    cmake --build "${BUILD_DIR}/llama.cpp/build" --target llama-server -j"$(nproc 2>/dev/null || echo 2)"
    cp "${BUILD_DIR}/llama.cpp/build/bin/llama-server" "${ROOT_DIR}/tools/llama.cpp/llama-server"
  fi

  EXPECTED_GGUF_SHA256="ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a"
  if [[ ! -f "${MODELS_DIR}/Qwen3-0.6B-Q4_K_M.gguf" ]]; then
    echo "[AutoSage] Downloading Qwen3-0.6B-Q4_K_M.gguf..."
    curl -L -o "${MODELS_DIR}/Qwen3-0.6B-Q4_K_M.gguf" \
      "https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/resolve/main/Qwen3-0.6B-Q4_K_M.gguf"
  fi
  if command -v sha256sum >/dev/null 2>&1; then
    ACTUAL_SHA="$(sha256sum "${MODELS_DIR}/Qwen3-0.6B-Q4_K_M.gguf" | awk '{print tolower($1)}')"
  else
    ACTUAL_SHA="$(shasum -a 256 "${MODELS_DIR}/Qwen3-0.6B-Q4_K_M.gguf" | awk '{print tolower($1)}')"
  fi
  if [[ "${ACTUAL_SHA}" != "${EXPECTED_GGUF_SHA256}" ]]; then
    rm -f "${MODELS_DIR}/Qwen3-0.6B-Q4_K_M.gguf"
    echo "[AutoSage] ERROR: Qwen3-0.6B-Q4_K_M.gguf SHA-256 mismatch (${ACTUAL_SHA})." >&2
    exit 1
  fi
  echo "[AutoSage] Verified Qwen3-0.6B-Q4_K_M.gguf SHA-256."
else
  echo "[AutoSage] Skipping SLM build/download (run WITH_SLM=1 bash install.sh to enable local SLM)."
fi

echo "[AutoSage] Setup complete for profile '${PROFILE}'."
echo "Run Replay Mode locally with:"
echo "  source .venv/bin/activate && python -m src.main --mode replay --profile ${PROFILE} --host 127.0.0.1 --port 8000"
