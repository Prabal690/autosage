<#
.SYNOPSIS
    AutoSage Windows One-Command Installer (Offline-First, CPU-Only Defaults)
.DESCRIPTION
    Sets up .venv with lean runtime requirements, optionally downloads Qwen3-0.6B-Q4_K_M.gguf
    and official ggml-org/llama.cpp CPU llama-server.exe, and optionally installs the
    offline voice stack (MIT whisper.cpp + separately isolated GPL-3.0 OHF-Voice/piper1-gpl).
.PARAMETER WithSLM
    Download Qwen3-0.6B-Q4_K_M.gguf (~397 MB) and official llama-server CPU binary.
.PARAMETER WithVoice
    Download whisper.cpp b5130 CPU + ggml-tiny.en.bin (~78 MB) and install piper1-gpl v1.9.2
    into an isolated venv at tools/piper/venv/ (separate from AutoSage's Apache-2.0 .venv).
.PARAMETER Dev
    Also install requirements-dev.txt (EDA, ML evaluation, pytest).
#>
param(
    [switch]$WithSLM,
    [switch]$WithVoice,
    [switch]$Dev
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

Write-Host "=== AutoSage Windows Setup ===" -ForegroundColor Cyan

# 1. Create .venv if missing
$PyExe = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $PyExe)) {
    Write-Host "[1/4] Creating Python virtual environment (.venv)..."
    python -m venv (Join-Path $Root ".venv")
    if ($LASTEXITCODE -ne 0) { throw "Python virtual environment creation failed. Install Python 3.11 and try again." }
} else {
    Write-Host "[1/4] Using existing .venv"
}

& $PyExe -m pip install --upgrade pip --quiet
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed." }
Write-Host "[2/4] Installing lean runtime dependencies (requirements.txt)..."
& $PyExe -m pip install -r (Join-Path $Root "requirements.txt") --quiet
if ($LASTEXITCODE -ne 0) { throw "Runtime dependency installation failed." }
if ($Dev) {
    Write-Host "      Installing dev/research/test dependencies (requirements-dev.txt)..."
    & $PyExe -m pip install -r (Join-Path $Root "requirements-dev.txt") --quiet
    if ($LASTEXITCODE -ne 0) { throw "Development dependency installation failed." }
}

# 2. Optional Local SLM + llama-server CPU binary
if ($WithSLM) {
    Write-Host "[3/4] Downloading Qwen3-0.6B-Q4_K_M.gguf and official llama-server CPU binary..."
    New-Item -ItemType Directory -Force -Path (Join-Path $Root "models"), (Join-Path $Root "tools\llama.cpp") | Out-Null
    $GgufPath = Join-Path $Root "models\Qwen3-0.6B-Q4_K_M.gguf"
    $ExpectedGgufSha256 = "ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a"
    if (-not (Test-Path $GgufPath)) {
        Invoke-WebRequest -Uri "https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/resolve/main/Qwen3-0.6B-Q4_K_M.gguf" -OutFile $GgufPath -UseBasicParsing
    }
    $ActualGgufSha256 = (Get-FileHash -Path $GgufPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($ActualGgufSha256 -ne $ExpectedGgufSha256) {
        Remove-Item $GgufPath -Force -ErrorAction SilentlyContinue
        throw "Qwen3-0.6B-Q4_K_M.gguf SHA-256 mismatch (got $ActualGgufSha256, expected $ExpectedGgufSha256)."
    }
    Write-Host "      Verified Qwen3-0.6B-Q4_K_M.gguf SHA-256."
    $LlamaExe = Join-Path $Root "tools\llama.cpp\llama-server.exe"
    if (-not (Test-Path $LlamaExe)) {
        $ZipPath = Join-Path $Root "tools\llama.cpp\llama-win-cpu-x64.zip"
        $Rel = Invoke-RestMethod -Uri "https://api.github.com/repos/ggml-org/llama.cpp/releases/latest" -Headers @{ "User-Agent" = "AutoSage-Installer" }
        $Asset = $Rel.assets | Where-Object { $_.name -match "win-cpu-x64\.zip$" } | Select-Object -First 1
        if ($Asset) {
            Invoke-WebRequest -Uri $Asset.browser_download_url -OutFile $ZipPath -UseBasicParsing
            Expand-Archive -Path $ZipPath -DestinationPath (Join-Path $Root "tools\llama.cpp") -Force
            Remove-Item $ZipPath -Force
        } else {
            Write-Warning "Could not locate win-cpu-x64.zip automatically; download from https://github.com/ggml-org/llama.cpp/releases into tools/llama.cpp/"
        }
    }
} else {
    Write-Host "[3/4] Skipping SLM download (pass -WithSLM to fetch Qwen3-0.6B + llama-server; template mode works immediately)."
}

# 3. Optional Offline Voice (MIT whisper.cpp + isolated GPL-3.0 piper1-gpl)
if ($WithVoice) {
    Write-Host "[4/4] Installing optional offline voice stack..."
    $WDir = Join-Path $Root "tools\whisper"
    $MWDir = Join-Path $Root "models\whisper"
    $PDir = Join-Path $Root "tools\piper"
    $MPDir = Join-Path $Root "models\piper"
    New-Item -ItemType Directory -Force -Path $WDir, $MWDir, $PDir, $MPDir | Out-Null

    $WZip = Join-Path $WDir "whisper-bin-x64.zip"
    if (-not (Test-Path (Join-Path $WDir "Release\whisper-cli.exe"))) {
        Invoke-WebRequest -Uri "https://github.com/ggml-org/whisper.cpp/releases/download/b5130/whisper-bin-x64.zip" -OutFile $WZip -UseBasicParsing
        Expand-Archive -Path $WZip -DestinationPath $WDir -Force
        Remove-Item $WZip -Force
    }
    $WModel = Join-Path $MWDir "ggml-tiny.en.bin"
    if (-not (Test-Path $WModel)) {
        Invoke-WebRequest -Uri "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-tiny.en.bin" -OutFile $WModel -UseBasicParsing
    }

    # Separate venv keeps GPL-3.0 piper1-gpl strictly isolated from AutoSage's Apache-2.0 .venv
    $PVenvPy = Join-Path $PDir "venv\Scripts\python.exe"
    if (-not (Test-Path $PVenvPy)) {
        & $PyExe -m venv (Join-Path $PDir "venv")
    }
    $PWhl = Join-Path $PDir "piper_tts-1.9.2-cp39-abi3-win_amd64.whl"
    if (-not (Test-Path $PWhl)) {
        Invoke-WebRequest -Uri "https://github.com/OHF-Voice/piper1-gpl/releases/download/v1.9.2/piper_tts-1.9.2-cp39-abi3-win_amd64.whl" -OutFile $PWhl -UseBasicParsing
    }
    & $PVenvPy -m pip install --upgrade pip --quiet
    & $PVenvPy -m pip install $PWhl --quiet

    $VoiceBase = "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/low"
    foreach ($fn in @("en_US-lessac-low.onnx", "en_US-lessac-low.onnx.json", "MODEL_CARD")) {
        $dst = Join-Path $MPDir $fn
        if (-not (Test-Path $dst)) {
            Invoke-WebRequest -Uri "$VoiceBase/$fn" -OutFile $dst -UseBasicParsing
        }
    }
    Write-Host "      Note: Review Blizzard 2013 Lessac voice terms & GPL-3.0 notices in docs/THIRD_PARTY_NOTICES.md."
} else {
    Write-Host "[4/4] Skipping optional voice stack (pass -WithVoice to install Whisper.cpp + isolated Piper)."
}

Write-Host ""
Write-Host "Setup complete! Launch AutoSage by double-clicking AutoSage.exe or running:" -ForegroundColor Green
Write-Host "  .\.venv\Scripts\python.exe -m src.main --mode replay --profile eco --host 127.0.0.1 --port 8000"
