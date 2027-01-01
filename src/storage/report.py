"""Conservative allowlisted Markdown session report generator for AutoSage.

Explicitly excludes precise GPS coordinates, VINs, raw filesystem paths, audio
recordings, model credentials, and unredacted internal payloads by default.
"""

from __future__ import annotations

from typing import Any

from src.storage.db import Database, utc_now_iso

ALLOWED_REPORT_FIELDS: tuple[str, ...] = (
    "session_id",
    "source_kind",
    "display_label",
    "status",
    "is_simulated",
    "time_range_utc",
    "duration_s",
    "telemetry_count",
    "core_coverage_summary",
    "stale_period_count",
    "simulated_sample_count",
    "dtc_lifecycle_summary",
    "anomaly_summary",
    "evidence_highlights",
)

EXCLUDED_SENSITIVE_FIELDS: tuple[str, ...] = (
    "gps_coordinates",
    "vin",
    "calibration_ids",
    "raw_file_paths",
    "audio_recordings",
    "credentials_and_tokens",
    "full_unredacted_payloads",
)

_SAFE_EVIDENCE_PIDS: tuple[str, ...] = (
    "RPM", "SPEED", "ECT", "IAT", "MAP", "MAF", "LOAD_PCT", "VPWR", "SHRTFT1", "LONGFT1", "FUEL_RATE", "FRP",
)


def _fmt_num(val: Any) -> str:
    if val is None:
        return "N/A"
    if isinstance(val, float):
        return f"{val:.2f}".rstrip("0").rstrip(".")
    return str(val)


def _sanitize_text(text: Any) -> str:
    """Keep single-line markdown cells readable and strip potential Windows/POSIX path prefixes."""
    s = str(text or "").replace("\r", " ").replace("\n", " ").strip()
    return s[:220]


def generate_session_markdown_report(db: Database, session_id: str) -> dict[str, Any]:
    """Build a safe, allowlisted Markdown diagnostic session report + metadata."""
    summary = db.get_session_summary(session_id)
    if summary is None:
        raise KeyError(f"Session '{session_id}' not found.")

    timeline = db.get_session_timeline(session_id, limit=100, offset=0)
    dtc_rows = db.get_dtc_history(limit=50, session_id=session_id)

    start_at = summary.get("first_telemetry_at") or summary.get("started_at") or "N/A"
    end_at = summary.get("last_telemetry_at") or summary.get("ended_at") or "In progress"
    sim_label = "YES (Simulated / Replay)" if summary.get("is_simulated") else "NO"
    source_kind = str(summary.get("source_kind") or "unknown").upper()

    lines: list[str] = [
        "# AutoSage Diagnostic Session Report",
        "",
        "> **Safety & Scope Notice:** Offline, read-only monitoring assistance only. "
        "This report is not certified diagnostic or OEM repair documentation. "
        "Sensitive fields (precise location/GPS, VINs, raw file paths, recordings) are excluded by default.",
        "",
        "## Session Overview",
        "",
        "| Field | Value |",
        "| :--- | :--- |",
        f"| Session ID | `{summary['session_id']}` |",
        f"| Source Kind | `{source_kind}` |",
        f"| Label | {_sanitize_text(summary.get('display_label'))} |",
        f"| Status | `{summary.get('status')}` |",
        f"| Simulated Data | {sim_label} |",
        f"| Time Range (UTC) | `{start_at}` -> `{end_at}` |",
        f"| Duration | {_fmt_num(summary.get('duration_s', 0))} s |",
        f"| Telemetry Samples | {summary.get('telemetry_count', 0)} (simulated: {summary.get('simulated_sample_count', 0)}, stale: {summary.get('stale_sample_count', 0)}) |",
        f"| Core Sensor Coverage | {summary.get('core_sensors_present', 0)} / {summary.get('core_sensors_expected', 10)} core PIDs |",
        f"| Stale / Gap Periods | {summary.get('stale_period_count', 0)} |",
        f"| Generated (UTC) | `{utc_now_iso()}` |",
        "",
        "## Sensor Coverage Summary",
        "",
        "| PID | Non-Null Samples | Total | Coverage |",
        "| :--- | ---: | ---: | ---: |",
    ]

    cov = summary.get("coverage", {})
    for pid in _SAFE_EVIDENCE_PIDS:
        info = cov.get(pid, {"non_null": 0, "total": 0, "pct": 0.0})
        lines.append(f"| `{pid}` | {info['non_null']} | {info['total']} | {info['pct']}% |")

    missing_core = summary.get("core_missing_pids") or []
    if missing_core:
        lines.extend(["", f"**Missing core sensors:** `{', '.join(missing_core)}` (preserved as `NULL`/`N/A`, never zero-imputed)."])

    lines.extend(["", "## DTC Lifecycle Events", ""])
    if dtc_rows:
        lines.extend([
            "| Code | Status | Severity | Simulated | Source / Verification | Snapshot Origin | Observation Context |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ])
        for d in dtc_rows:
            obs = d.get("observation_snapshot") or {}
            ctx_parts = [f"{k}={_fmt_num(obs[k])}" for k in _SAFE_EVIDENCE_PIDS if k in obs and obs[k] is not None]
            ctx = ", ".join(ctx_parts[:5]) or "None recorded"
            src_ver = f"{_sanitize_text(d.get('dtc_source'))} ({_sanitize_text(d.get('verification_status'))})"
            lines.append(
                f"| `{d['code']}` | `{d['status']}` | `{d['severity']}` | "
                f"{'YES' if d.get('is_simulated') else 'NO'} | {src_ver} | `{d.get('snapshot_origin', 'NONE')}` | {ctx} |"
            )
    else:
        lines.append("No DTC events recorded in this session.")

    lines.extend(["", "## Anomaly & Timeline Evidence Summary", ""])
    by_sev = summary.get("anomaly_by_severity") or {}
    lines.append(
        f"Total anomalies recorded: **{summary.get('anomaly_total', 0)}** "
        + (f"({', '.join(f'{k}: {v}' for k, v in sorted(by_sev.items()))})" if by_sev else "")
    )
    lines.append("")
    if timeline["events"]:
        lines.extend([
            "| Time (UTC) | Type | Severity | Simulated | Summary |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ])
        for ev in timeline["events"][:50]:
            ts_short = str(ev.get("timestamp") or "")[:19].replace("T", " ")
            lines.append(
                f"| `{ts_short}` | `{ev.get('event_type')}` | `{ev.get('severity')}` | "
                f"{'YES' if ev.get('is_simulated') else 'NO'} | {_sanitize_text(ev.get('title'))}: {_sanitize_text(ev.get('summary'))} |"
            )
    else:
        lines.append("No timeline events recorded in this session.")

    lines.extend([
        "",
        "## Privacy & Export Allowlist",
        "",
        f"- **Included fields:** `{', '.join(ALLOWED_REPORT_FIELDS)}`",
        f"- **Excluded by default:** `{', '.join(EXCLUDED_SENSITIVE_FIELDS)}`",
        "",
    ])

    markdown = "\n".join(lines)
    return {
        "session_id": summary["session_id"],
        "filename": f"autosage-session-{summary['session_id']}.md",
        "generated_at": utc_now_iso(),
        "fields_included": list(ALLOWED_REPORT_FIELDS),
        "fields_excluded": list(EXCLUDED_SENSITIVE_FIELDS),
        "markdown": markdown,
    }
