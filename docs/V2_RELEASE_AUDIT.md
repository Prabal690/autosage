# AutoSage v2 release audit

Baseline reviewed on 2027-01-01. GitHub and the primary checkout point to v1.0.0 commit `909fbf7`. The untracked `autosage/` directory is a clean nested clone at the older initial release commit `d44daa9`.

## What v1 delivered

AutoSage ships a Windows launcher and a replay demo with a local dashboard. The lean runtime includes SQLite and FTS5, coverage-aware triage, and deterministic safety messages. Local model narration and offline voice are optional. The research pipeline covers five providers and reports a weak vehicle-disjoint result on AutoSense, with Random Forest balanced accuracy of 0.2592. The historical application and resource reports record browser, voice, and Windows resource tests. Physical vehicle OBD/CAN, physical ARM64, Linux cgroup benchmarks, and live microphone use remain unverified.

The four commits in the release history cover initial publication, clean-checkout pytest imports, the voice upload dependency, and guided setup with tagged packaging. The [v1 GitHub Actions run](https://github.com/Prabal690/autosage/actions/runs/50922980136) passed on Windows and Ubuntu and successfully published the release. Its installer steps check CLI help from the checkout. They do not boot the app from the packaged archives.

## Release blockers

| Priority | Finding | v2 acceptance criteria |
| --- | --- | --- |
| P0 | Replay, OBD and CAN default to the same runtime DB. History has no session or source scope. A simulated coolant fault left `P0217` active after expiry, and a subsequent CAN-mode app showed it under active DTCs when using the same DB. Reproduced with a temporary database. | Scope telemetry, alerts and DTC status to a source and session. Preserve v1 rows as legacy history, with an unknown source where attribution is unavailable. An expired synthetic event disappears from active status but stays in its replay timeline. Switching modes or sources cannot carry old detector state or active DTCs into a new session. Exercise migration and recovery on a v1 database copy. |
| P0 | SocketCAN normalizes its cached readings after a receive timeout, refreshing report-level freshness. A receive-only fixture demonstrated that cached RPM remained 2,000 and became fresh again after a timeout. | Track the last valid receive and per-signal age. Reject incomplete frames, expire stale values, and show a disconnected or stale UI state. Cover timeouts, unrelated frames and reconnects with fixtures. Keep physical vehicle transport experimental until tested. |
| P0 | The runtime uses an AI-authored DTC starter table. The stored `freeze_frame` field is populated from the current runtime snapshot when a DTC is recorded. | Attach source and verification status to DTC entries. Use verified fixed text for covered severe conditions and mark unsupported definitions as unverified. Label the stored snapshot as context at observation time. Reserve ECU freeze-frame wording for data actually acquired from the ECU. |
| P1 | The API exposes telemetry and mutable features when bound beyond loopback. Voice uploads lack an application-level size and retention policy. Replay file selection uses a string-prefix containment check. An unsupported replay fault returned HTTP 500 in a local request. | Keep loopback as the supported default and require explicit configuration for any remote support. Validate request sizes and fault parameters, constrain replay selection to a catalog or path-aware containment, and remove expired audio. Add regression tests for rejected inputs and retention. |
| P1 | Release automation archives tracked content after testing from source. macOS is advertised without a CI job. The Windows launcher is unsigned, and optional installers resolve some downloads from moving upstream references. | Build the release artifacts first and smoke-test the extracted assets on each advertised platform. Boot replay, check the dashboard and health API, then shut down cleanly. Pin and verify optional downloads, build the launcher from source in CI, and document its signing status. |
| P1 | Full Git archives ship research metadata and reports alongside the runtime. The tag tracks a replay file without GPS fields and contains no tracked SQLite databases or model weights. This inspection did not establish redistribution rights for each derived metadata file. | Ship a runtime allowlist with documented provenance and attribution. Review tracked metadata separately for redistribution rights and privacy. Inspect the exact candidate archives before publishing. |

Relevant implementation points are [main.py](../src/main.py), [db.py](../src/storage/db.py), [can_source.py](../src/ingestion/can_source.py), [replay_source.py](../src/ingestion/replay_source.py), [the CI workflow](../.github/workflows/ci.yml), and [the limitations record](../KNOWN_LIMITATIONS.md).

## Recommended v2 scope

**Make the Diagnostic Session Timeline the headline feature.** Start, review, and resume a replay or read-only diagnostic session. Show dated telemetry, signal freshness, coverage, DTC changes, annotations, and the deterministic evidence under each alert. Export a local Markdown or CSV report with a preview and sensitive fields excluded by default.

1. **Data integrity and live status.** Deliver session-scoped storage and migration, synthetic event lifecycle, and stale/disconnected status.
2. **Timeline and guided replay.** Add pause, seek, and reproducible example sessions for normal coverage, incomplete data, and an injected coolant event. Show what AutoSage observed and what evidence is missing.
3. **GitHub release candidate.** Ship an explicit runtime package, an upgrade guide, and a compatibility matrix. Test the extracted packages and Windows launcher, then publish `v2.0.0-rc.1` as a prerelease. Promote after all advertised targets pass and the tested capabilities match the release notes.

After v2, the strongest follow-ups are a read-only connection wizard with adapter support and reconnect guidance, a physical ARM64 benchmark on the 2 GB target, and a rights-cleared DTC knowledge expansion. Continue vehicle-disjoint research evaluation as data improves. Current evidence does not support shipping a learned mechanical-fault predictor.

## Verification from this audit

- Windows workspace suite with the available local model and research files: **35 passed**. Pytest needed an explicit workspace temporary path because its default temp path was denied.
- Extracted local ZIP rebuilt from the exact v1 tag with the existing Windows Python environment: **31 passed, 4 skipped**. The skips require the unbundled live model/server or the research database. This was neither a fresh dependency install nor a download of the published asset.
- **12 normalization checks passed**. JavaScript syntax, Python dependency consistency, and Git diff checks passed.
- Both local research databases passed SQLite quick checks with zero foreign-key violations. The unified DB contains 5 providers, 350 source files, 405 vehicles, 872,273 telemetry rows, and 1,850,000 CAN frames.
- GitHub's tagged workflow reports successful Windows and Ubuntu installer steps and release publication. The published archives were not independently downloaded during this review. No physical vehicle, microphone, or ARM hardware was used.
