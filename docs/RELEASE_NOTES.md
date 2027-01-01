# AutoSage v2.0.0-rc.1 (Prerelease)

> **Prerelease Notice:** This release candidate (`v2.0.0-rc.1`) is published for testing and review ahead of a final `v2.0.0` scope decision. **`v1.0.0` remains the Latest stable release.**

## Headline Improvement: Diagnostic Session Timeline

AutoSage `v2.0.0-rc.1` adds a **Diagnostic Session Timeline** backed by session-isolated storage, trustworthy telemetry freshness, traceable DTC provenance, and safe allowlisted report export — helping developers, researchers, and testers review replay or read-only diagnostic sessions without cross-source contamination.

## Changes Since v1.0.0

### Added & Improved
- **Session-isolated runtime history:** Durable `diagnostic_sessions` identity with source kind (`replay`, `obd`, `can`, `legacy`), safe display label, and start/end bounds. Live status, trends, history, anomalies, and assistant answers read from the active (or explicitly selected) session. Switching replay sources starts a new session and resets detector/warm-up state with generation locking.
- **Idempotent v1→v2 SQLite upgrade:** Transactional `BEGIN IMMEDIATE` / `ROLLBACK` migration (`PRAGMA user_version = 2`) that preserves all v1 rows under `legacy-v1` (`source_kind='legacy'`, *"Legacy v1 History (unknown source)"*) without inventing vehicle or source provenance. Unrecognized extra tables (such as `kb_vectors*`) are preserved untouched.
- **Accurate synthetic & live DTC lifecycle:** Simulated replay DTCs (`P0217`, etc.) transition to `EXPIRED` when their fault expires (or `CLEARED_SIM` on manual reset) while remaining in replay history. Manual reset never clears non-simulated or other-session records and never sends vehicle commands. `OBDSource.read_dtcs_result()` distinguishes successful empty reads (`ok`) from `unavailable` and `error`.
- **Trustworthy telemetry freshness & SocketCAN decoding:** Tracks per-signal monotonic receive timestamps and validates DLC + ISO-TP byte lengths before decoding. Timeouts, unrelated frames, and malformed/partial frames never refresh freshness; expired signals become `None` and are excluded from current triage/rule evidence. Source states propagate honestly (`CONNECTED_FRESH`, `CONNECTED_STALE`, `CONNECTED_LIMITED`, `DISCONNECTED`).
- **DTC provenance & honest snapshot labeling:** Starter DTC entries explicitly record `source` and `verification_status: "UNVERIFIED_STARTER_ENTRY"`; unknown codes return `UNAVAILABLE`. Observation context is stored and labeled `AUTOSAGE_OBSERVATION` (`"AutoSage Observation Snapshot"`), reserving `ECU_FREEZE_FRAME` strictly for ECU Mode `02` data. Fixed deterministic severe safety warnings and numeric grounding fallbacks remain intact.
- **Diagnostic Session Timeline & Markdown report export:** New dashboard view with session selector, coverage summary, bounded/downsampled range chart, filterable chronological events (DTC lifecycle, anomalies, stale/gap periods, simulated fault runs), expandable observation context details, forward-only replay walkthrough controls, and local Markdown report preview/download (`/api/sessions/{id}/report`). Sensitive fields (precise GPS, VINs, raw file paths, recordings, credentials, unredacted payloads) are excluded by default.
- **Runtime-only allowlisted release packages:** Built via `scripts/build_release.py` instead of raw `git archive HEAD`. Packages include only runtime code, config, Apache-2.0 stripped replay demo (`data/runtime/replay_ved_apache2.csv`), launcher/start scripts, and required notices — excluding research metadata, reports, benchmarks, databases, raw data, model weights, and legacy `sklearn`/`shap` modules.
- **API & installer hardening:** Loopback (`127.0.0.1`) is enforced by default (non-loopback bind requires `--allow-remote`). Replay source selection uses an explicit catalog + `is_relative_to()` check. Invalid fault injection parameters return HTTP `400` instead of `500`. Voice uploads stream with a 10 MB cap (HTTP `413`), immediate uploaded-input cleanup, and TTL/count retention. Optional `install.ps1`/`install.sh` SLM setup verifies `Qwen3-0.6B-Q4_K_M.gguf` SHA-256.

### Breaking / Behavior Changes Since v1.0.0
- **`dtc_events.freeze_frame` semantics:** New AutoSage observation snapshots are written to `observation_snapshot` (`snapshot_origin="AUTOSAGE_OBSERVATION"`), leaving `freeze_frame` as `NULL` unless actual ECU Mode `02` freeze-frame data is supplied. Existing v1 `freeze_frame` payloads remain readable and are labeled `LEGACY_RECORDED_CONTEXT`.
- **Non-loopback binding:** Binding beyond loopback (`127.0.0.1`, `localhost`, `::1`) now requires passing `--allow-remote`.
- **Replay source selection:** `POST /api/settings` accepts only catalog entries listed in `replay_options` (no arbitrary filesystem paths).
- **Voice upload limit:** `POST /api/voice` rejects uploads larger than 10 MB with HTTP `413`.
- **Archive naming:** The POSIX release archive is named `AutoSage-v2.0.0-rc.1-Linux.tar.gz` (replacing `Linux-macOS`) to accurately reflect CI-tested platforms.

## Download & Install

Verify downloaded archives against the attached `SHA256SUMS.txt` before extracting:
- **Windows (PowerShell):** `Get-FileHash .\AutoSage-v2.0.0-rc.1-Windows.zip -Algorithm SHA256`
- **Linux:** `sha256sum -c SHA256SUMS.txt`

### Windows (CI-tested on `windows-latest`)
1. Install **Python 3.11** and enable **Add Python to PATH**.
2. Download `AutoSage-v2.0.0-rc.1-Windows.zip` and extract to a writable folder (paths with spaces are supported).
3. Double-click `Setup-AutoSage.cmd` to install lean runtime dependencies and launch AutoSage. For later launches, double-click `AutoSage.exe`.
   - **Signing status:** `AutoSage.exe` is compiled from `launcher/AutoSageLauncher.cs` during CI and is **unsigned** (`NotSigned`). Windows SmartScreen may prompt for confirmation.

### Linux (CI-tested on `ubuntu-latest`)
1. Install **Python 3.11** with `venv` support.
2. Download `AutoSage-v2.0.0-rc.1-Linux.tar.gz` and extract it.
3. Run `bash install.sh && bash start.sh`.

### macOS (not tested in CI)
No macOS release archive or CI test runner is configured for `v2.0.0-rc.1`. Running from source (`bash install.sh && bash start.sh`) is unverified on macOS.

### Offline & Optional Downloads
Initial Python dependency installation requires internet access. Once installed, the dashboard and Apache-2.0 replay demo run **100% offline** with no vehicle hardware, AI model weights, or voice packages required. Optional SLM (`-WithSLM` / `WITH_SLM=1`) verifies the pinned SHA-256 of `Qwen3-0.6B-Q4_K_M.gguf`; upstream binary/voice release URLs remain documented in `docs/THIRD_PARTY_NOTICES.md`.

## Backing Up & Upgrading a v1 Database

1. **Back up before starting v2:** Stop AutoSage and copy `vehicle_gpt.db` (plus any `-wal` / `-shm` files if present) to a safe backup path.
2. **Automatic upgrade:** Starting `v2.0.0-rc.1` against an existing v1 database runs an idempotent, transactional migration (`PRAGMA user_version = 2`).
   - All existing `telemetry_logs`, `dtc_events`, and `anomaly_events` rows are preserved under `session_id = 'legacy-v1'` (`source_kind = 'legacy'`).
   - Legacy `freeze_frame` values are preserved and marked `LEGACY_RECORDED_CONTEXT` / `UNVERIFIED_LEGACY`.
   - Extra tables (such as `kb_vectors*`) are left untouched.
3. **Failure recovery:** If migration raises an error, SQLite rolls back the entire transaction so the database remains at `user_version = 0` with original v1 rows intact. Restore from your backup copy if needed, investigate the error, and retry.

## Verification & Known Limitations

- **Verified locally (Windows 11, Python 3.11.9):**
  - Full pytest suite (with local `Qwen3-0.6B` + research DB present): `42 passed` (includes 1 live local-model test `test_live_qwen3_0_6b_narration_via_llama_server` and 7 v2 regression tests in `tests/test_v2_milestone.py`).
  - Signal validation self-tests: `12/12 passed`.
  - JavaScript syntax check (`node --check src/ui/app.js`): passed.
  - Read-only backup copy upgrade of real v1 runtime DB (`202` telemetry, `1` DTC, `23` anomalies, `kb_vectors_info` preserved): `PRAGMA quick_check` ok.
  - Disposable extracted Windows package & Linux CI package smoke tests (including paths with spaces) run automatically during the tag workflow before publication.
- **Not verified / Known limitations:**
  - **No physical vehicle testing:** Real ELM327 OBD-II, physical SocketCAN, ECU Mode `02` freeze-frame acquisition, and Mode `03`/`07` real-ECU responses are **not** verified (fixture-tested only).
  - **No physical ARM64 / 2 GB Raspberry Pi benchmark** and **no Docker/WSL2 Linux cgroup matrix**.
  - **No live microphone recording test** (prerecorded WAV round-trip only in prior v1 verification).
  - **Unverified starter DTC table:** `data/kb/dtc_starter.json` and `data/kb/service_notes.txt` are AI-authored starter references, not authoritative SAE J2012, ISO 15031-6, or OEM documentation.
  - **Timeline navigation:** Playback moves strictly forward (pause/resume) to preserve streaming EWMA/Welford and J1699 warm-up semantics; scrubbing navigates *recorded events*.
  - **Automated browser click-through:** Not run on the `v2.0.0-rc.1` workstation session because Chrome remote debugging was unavailable and Playwright is not in the lean `.venv`.

## Release Assets & Checksums

- `AutoSage-v2.0.0-rc.1-Windows.zip` (allowlisted runtime + source-built unsigned `AutoSage.exe` + `PACKAGE_MANIFEST.json`)
- `AutoSage-v2.0.0-rc.1-Linux.tar.gz` (allowlisted runtime + executable `install.sh` / `start.sh` + `PACKAGE_MANIFEST.json`)
- `SHA256SUMS.txt` (generated and verified in GitHub Actions immediately before publication; download from the release assets table)

## Licensing & Attributions

AutoSage source code is licensed under **Apache-2.0** (`LICENSE`). Included demo replay data (`data/runtime/replay_ved_apache2.csv`) is derived from Apache-2.0 **VED** ICE trips with all GPS columns removed. Optional `whisper.cpp` (MIT), `llama.cpp` (MIT), `Qwen3-0.6B` (Apache-2.0), and separately isolated `piper1-gpl` (**GPL-3.0-or-later**) carry separate upstream licences — see `docs/THIRD_PARTY_NOTICES.md` and `docs/DATASET_ATTRIBUTIONS.md`.
