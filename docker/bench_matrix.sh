#!/usr/bin/env bash
set -euo pipefail
# Reproducible Linux Docker cgroup WHOLE-APPLICATION benchmark matrix
# Swap disabled (--memory-swap == --memory). CPU-only inference (-ngl 0).
# Requires Docker Engine + models/Qwen3-0.6B-Q4_K_M.gguf mounted at /opt/autosage/models.

IMAGE="autosage:bench"
MODELS_DIR="$(pwd)/models"
OUT_DIR="$(pwd)/reports/benchmarks/linux_docker"
mkdir -p "${OUT_DIR}"

docker build -t "${IMAGE}" -f docker/Dockerfile .

run_case() {
  local name="$1" mem="$2" cpus="$3" profile="$4"
  echo "=== Case: ${name} (mem=${mem}, cpus=${cpus}, profile=${profile}) ==="
  docker run --rm \
    --memory="${mem}" --memory-swap="${mem}" \
    --cpus="${cpus}" \
    -v "${MODELS_DIR}:/opt/autosage/models:ro" \
    -v "${OUT_DIR}:/opt/autosage/out" \
    "${IMAGE}" \
    python benchmarks/whole_app_workload.py \
      --case "${name}" \
      --profile "${profile}" \
      --mem-label "${mem}" \
      --cpu-label "${cpus}" \
      --repeats 3 \
      --out "/opt/autosage/out/${name}.json" \
    || echo "{\"case\":\"${name}\",\"status\":\"OOM_OR_FAILED\"}" > "${OUT_DIR}/${name}.json"
}

run_case "min_stress_1g_2c"  "1g" "2" "minimal"
run_case "eco_2g_2c"         "2g" "2" "eco"
run_case "balanced_4g_2c"    "4g" "2" "balanced"
run_case "perf_8g_2c"        "8g" "2" "performance"
run_case "cpu_4g_1c"         "4g" "1" "balanced"
run_case "cpu_4g_2c"         "4g" "2" "balanced"
run_case "cpu_4g_4c"         "4g" "4" "balanced"
run_case "cpu_4g_8c"         "4g" "8" "balanced"

echo "Linux Docker whole-app benchmark outputs written to: ${OUT_DIR}"
