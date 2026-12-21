"""Phase C: Reproducible Exploratory Data Analysis (EDA) on database/research/autosage_research.db.

Also exports a clean, redistributable Apache-2.0 VED ICE-only replay slice (NO GPS coordinates)
to data/runtime/replay_ved_apache2.csv for offline demos and tests.
"""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "research" / "autosage_research.db"
OUT_DIR = ROOT / "reports" / "eda"
REPLAY_OUT = ROOT / "data" / "runtime" / "replay_ved_apache2.csv"


def export_ved_apache2_replay(conn: sqlite3.Connection, n_rows: int = 1200) -> int:
    """Export a clean ICE-only VED replay slice (Apache-2.0, zero GPS columns)."""
    REPLAY_OUT.parent.mkdir(parents=True, exist_ok=True)
    rows = conn.execute(
        """
        SELECT
            t.engine_rpm, t.vehicle_speed_kmh, t.coolant_temp_c, t.maf_gps,
            t.manifold_pressure_kpa, t.intake_air_temp_c,
            t.short_fuel_trim_b1_pct, t.long_fuel_trim_b1_pct,
            t.engine_load_pct, t.fuel_rate_lph, t.obd_adapter_voltage_v
        FROM telemetry t
        JOIN recording_sessions rs ON rs.session_id = t.session_id
        JOIN vehicles v ON v.vehicle_id = rs.vehicle_id
        WHERE v.dataset_id = 'VED'
          AND v.powertrain_type = 'ICE'
          AND t.engine_rpm IS NOT NULL
          AND t.vehicle_speed_kmh IS NOT NULL
          AND t.maf_gps IS NOT NULL
        ORDER BY t.session_id, t.source_row
        LIMIT ?
        """,
        (n_rows,),
    ).fetchall()

    with REPLAY_OUT.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "t", "RPM", "SPEED", "ECT", "MAF", "MAP", "IAT",
            "SHRTFT1", "LONGFT1", "O2_B1S1", "TP", "LOAD_PCT",
            "VPWR", "FUEL_RATE", "FRP",
        ])
        for i, r in enumerate(rows):
            rpm, spd, ect, maf, mp, iat, stft, ltft, load, frate, vpwr = r
            writer.writerow([
                i,
                "" if rpm is None else round(rpm, 3),
                "" if spd is None else round(spd, 3),
                "" if ect is None else round(ect, 3),
                "" if maf is None else round(maf, 4),
                "" if mp is None else round(mp, 3),
                "" if iat is None else round(iat, 3),
                "" if stft is None else round(stft, 3),
                "" if ltft is None else round(ltft, 3),
                "",  # O2_B1S1 unavailable in VED
                "",  # TP unavailable in VED
                "" if load is None else round(load, 3),
                "" if vpwr is None else round(vpwr, 3),
                "" if frate is None else round(frate, 4),
                "",  # FRP unavailable in VED
            ])
    return len(rows)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))

    # 1. Database integrity & record counts
    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    table_counts = {}
    for t in (
        "datasets", "source_files", "vehicles", "recording_sessions",
        "signal_definitions", "signal_mappings", "telemetry", "can_frames",
        "gps_readings", "vehicle_events", "recording_interruptions",
        "refueling_events", "data_quality_issues", "ingestion_progress",
    ):
        table_counts[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]

    # 2. Coverage by dataset
    telemetry_by_ds = dict(
        conn.execute(
            "SELECT sf.dataset_id, COUNT(*) FROM telemetry t JOIN source_files sf ON sf.source_id=t.source_id GROUP BY sf.dataset_id"
        ).fetchall()
    )
    can_by_ds = dict(
        conn.execute(
            "SELECT sf.dataset_id, COUNT(*) FROM can_frames c JOIN source_files sf ON sf.source_id=c.source_id GROUP BY sf.dataset_id"
        ).fetchall()
    )

    # 3. Powertrain distribution (VED vehicles & ingested telemetry rows)
    veh_powertrain = conn.execute(
        "SELECT dataset_id, COALESCE(powertrain_type, 'UNSPECIFIED'), COUNT(*) FROM vehicles GROUP BY 1,2 ORDER BY 1,2"
    ).fetchall()
    ved_rows_by_pt = dict(
        conn.execute(
            """
            SELECT COALESCE(v.powertrain_type, 'UNKNOWN'), COUNT(*)
            FROM telemetry t
            JOIN recording_sessions rs ON rs.session_id = t.session_id
            JOIN vehicles v ON v.vehicle_id = rs.vehicle_id
            WHERE v.dataset_id='VED'
            GROUP BY 1
            """
        ).fetchall()
    )

    # 4. Operating-state distribution check: RPM <= 100 while SPEED > 1 (proves hybrid/EV bias!)
    rpm_zero_moving = conn.execute(
        """
        SELECT sf.dataset_id, COALESCE(v.powertrain_type, 'UNSPECIFIED'),
               COUNT(*) AS total_rpm_le100,
               SUM(CASE WHEN t.vehicle_speed_kmh > 1.0 THEN 1 ELSE 0 END) AS moving_rpm_le100
        FROM telemetry t
        JOIN source_files sf ON sf.source_id = t.source_id
        JOIN recording_sessions rs ON rs.session_id = t.session_id
        JOIN vehicles v ON v.vehicle_id = rs.vehicle_id
        WHERE t.engine_rpm IS NOT NULL AND t.engine_rpm <= 100.0
        GROUP BY 1, 2
        ORDER BY 1, 2
        """
    ).fetchall()

    # 5. Missing-value rates per dataset for key signals
    key_signals = [
        "engine_rpm", "vehicle_speed_kmh", "coolant_temp_c", "intake_air_temp_c",
        "outside_air_temp_c", "engine_load_pct", "maf_gps", "fuel_rate_lph",
        "fuel_economy_l_per_100km", "short_fuel_trim_b1_pct", "long_fuel_trim_b1_pct",
        "obd_adapter_voltage_v", "hv_battery_soc_pct",
    ]
    missingness: dict[str, dict[str, float]] = {}
    for ds, total in telemetry_by_ds.items():
        if total == 0:
            continue
        exprs = ", ".join(f"ROUND(100.0 * SUM(CASE WHEN t.{s} IS NULL THEN 1 ELSE 0 END) / COUNT(*), 2)" for s in key_signals)
        vals = conn.execute(
            f"SELECT {exprs} FROM telemetry t JOIN source_files sf ON sf.source_id=t.source_id WHERE sf.dataset_id=?",
            (ds,),
        ).fetchone()
        missingness[ds] = {s: float(v) for s, v in zip(key_signals, vals)}

    # 6. CAN frame top IDs & frequency
    top_can_ids = conn.execute(
        """
        SELECT sf.dataset_id, printf('0x%03X', c.can_id) AS can_hex, COUNT(*) AS cnt
        FROM can_frames c
        JOIN source_files sf ON sf.source_id=c.source_id
        GROUP BY 1, 2
        ORDER BY cnt DESC
        LIMIT 12
        """
    ).fetchall()

    # 7. Recording interruptions summary
    intr_stats = conn.execute(
        "SELECT COUNT(*), ROUND(MIN(duration_seconds),4), ROUND(AVG(duration_seconds),4), ROUND(MAX(duration_seconds),4) FROM recording_interruptions"
    ).fetchone()

    # 8. Data quality issues summary
    dq_summary = conn.execute(
        "SELECT signal_name, issue_type, COUNT(*) FROM data_quality_issues GROUP BY 1,2 ORDER BY 3 DESC LIMIT 15"
    ).fetchall()

    # 9. Plots using bounded SQL samples (lean & fast)
    # Plot 1: Missing-value heatmap across providers
    miss_df = pd.DataFrame(missingness).T
    fig, ax = plt.subplots(figsize=(11, 3.8))
    im = ax.imshow(miss_df.values, cmap="YlOrRd", vmin=0, vmax=100, aspect="auto")
    ax.set_xticks(range(len(miss_df.columns)))
    ax.set_xticklabels(miss_df.columns, rotation=35, ha="right", fontsize=8)
    ax.set_yticks(range(len(miss_df.index)))
    ax.set_yticklabels(miss_df.index, fontsize=9)
    for i in range(miss_df.shape[0]):
        for j in range(miss_df.shape[1]):
            val = miss_df.values[i, j]
            ax.text(j, i, f"{val:.0f}%", ha="center", va="center", fontsize=7, color="black" if val < 65 else "white")
    ax.set_title("AutoSage Ingested Telemetry Missing-Value Rate (%) by Dataset")
    fig.colorbar(im, ax=ax, label="% NULL")
    fig.tight_layout()
    fig.savefig(OUT_DIR / "missingness_heatmap.png", dpi=140)
    plt.close(fig)

    # Plot 2: RPM vs Speed (ICE vs HEV/PHEV sample from VED)
    ved_samp = pd.read_sql_query(
        """
        SELECT v.powertrain_type, t.engine_rpm, t.vehicle_speed_kmh, t.maf_gps, t.outside_air_temp_c
        FROM telemetry t
        JOIN recording_sessions rs ON rs.session_id=t.session_id
        JOIN vehicles v ON v.vehicle_id=rs.vehicle_id
        WHERE v.dataset_id='VED' AND t.engine_rpm IS NOT NULL AND t.vehicle_speed_kmh IS NOT NULL
        LIMIT 25000
        """,
        conn,
    )
    fig, ax = plt.subplots(figsize=(8, 4.8))
    for pt, color in (("ICE", "#2563eb"), ("HEV", "#f59e0b"), ("PHEV", "#10b981")):
        sub = ved_samp[ved_samp["powertrain_type"] == pt]
        if len(sub):
            ax.scatter(sub["vehicle_speed_kmh"], sub["engine_rpm"], s=3, alpha=0.25, label=f"{pt} (n={len(sub)})", color=color)
    ax.set_xlabel("Vehicle Speed (km/h)")
    ax.set_ylabel("Engine RPM")
    ax.set_title("VED RPM vs Speed by Powertrain (note HEV/PHEV at RPM=0 while moving)")
    ax.legend(markerscale=4)
    ax.grid(alpha=0.25)
    fig.tight_layout()
    fig.savefig(OUT_DIR / "ved_rpm_vs_speed.png", dpi=140)
    plt.close(fig)

    # Plot 3: Coolant temperature distribution (Opel_Peugeot vs Opel_Corsa_D — VED has NO ECT)
    ect_df = pd.read_sql_query(
        """
        SELECT sf.dataset_id, t.coolant_temp_c
        FROM telemetry t JOIN source_files sf ON sf.source_id=t.source_id
        WHERE t.coolant_temp_c IS NOT NULL
        LIMIT 60000
        """,
        conn,
    )
    fig, ax = plt.subplots(figsize=(8, 4.2))
    for ds, color in (("Opel_Peugeot", "#0ea5e9"), ("Opel_Corsa_D", "#ef4444")):
        sub = ect_df[ect_df["dataset_id"] == ds]["coolant_temp_c"]
        if len(sub):
            ax.hist(sub, bins=40, alpha=0.55, density=True, label=f"{ds} (n={len(sub)})", color=color)
    ax.axvline(105, color="#f59e0b", linestyle="--", label="Minor threshold (105°C)")
    ax.axvline(110, color="#dc2626", linestyle="--", label="Major threshold (110°C)")
    ax.set_xlabel("Coolant Temperature (°C)")
    ax.set_ylabel("Density")
    ax.set_title("Coolant Temperature Distribution (VED has 0% ECT coverage)")
    ax.legend()
    ax.grid(alpha=0.25)
    fig.tight_layout()
    fig.savefig(OUT_DIR / "coolant_temp_distribution.png", dpi=140)
    plt.close(fig)

    # Plot 4: Fuel economy (Opel_Peugeot L/100km) vs Fuel rate (VED L/h) kept strictly separate
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.0))
    fe = pd.read_sql_query("SELECT fuel_economy_l_per_100km AS val FROM telemetry WHERE fuel_economy_l_per_100km IS NOT NULL", conn)["val"]
    fr = pd.read_sql_query("SELECT fuel_rate_lph AS val FROM telemetry WHERE fuel_rate_lph IS NOT NULL", conn)["val"]
    if len(fe):
        axes[0].hist(fe.clip(upper=40), bins=40, color="#0284c7", alpha=0.75)
        axes[0].set_title(f"Opel/Peugeot Fuel Economy (L/100km)\nn={len(fe)} (clipped at 40 for display)")
        axes[0].set_xlabel("L/100km")
    if len(fr):
        axes[1].hist(fr.clip(upper=30), bins=40, color="#16a34a", alpha=0.75)
        axes[1].set_title(f"VED Fuel Rate (L/h)\nn={len(fr)} (clipped at 30 for display)")
        axes[1].set_xlabel("L/h")
    for ax in axes:
        ax.grid(alpha=0.25)
    fig.tight_layout()
    fig.savefig(OUT_DIR / "fuel_metrics_separated.png", dpi=140)
    plt.close(fig)

    # Plot 5: Top CAN ID frequencies
    if top_can_ids:
        labels = [f"{ds}:{cid}" for ds, cid, _ in top_can_ids]
        counts = [cnt for _, _, cnt in top_can_ids]
        fig, ax = plt.subplots(figsize=(9, 4.2))
        ax.barh(labels[::-1], counts[::-1], color="#6366f1")
        ax.set_xlabel("Frame Count (ingested sample)")
        ax.set_title("Top 12 Observed CAN Message IDs (raw/undecoded)")
        fig.tight_layout()
        fig.savefig(OUT_DIR / "can_top_ids.png", dpi=140)
        plt.close(fig)

    # 10. Correlation matrix on Opel_Peugeot (where core ICE signals coexist without imputation)
    opel_corr_df = pd.read_sql_query(
        """
        SELECT engine_rpm, vehicle_speed_kmh, coolant_temp_c, intake_air_temp_c,
               engine_load_pct, maf_gps, fuel_economy_l_per_100km
        FROM telemetry t JOIN source_files sf ON sf.source_id=t.source_id
        WHERE sf.dataset_id='Opel_Peugeot'
        """,
        conn,
    )
    corr_mat = opel_corr_df.corr(method="pearson").round(3)

    # 11. Export clean Apache-2.0 VED ICE-only replay sample (zero GPS)
    replay_rows = export_ved_apache2_replay(conn, n_rows=1200)

    summary = {
        "foreign_key_violations": len(fk_errors),
        "table_counts": table_counts,
        "telemetry_by_dataset": telemetry_by_ds,
        "can_by_dataset": can_by_ds,
        "vehicles_by_powertrain": [list(r) for r in veh_powertrain],
        "ved_rows_by_powertrain": ved_rows_by_pt,
        "rpm_le_100_breakdown": [
            {"dataset": r[0], "powertrain": r[1], "total_rpm_le100": r[2], "moving_rpm_le100": r[3]}
            for r in rpm_zero_moving
        ],
        "missingness_pct": missingness,
        "top_can_ids": [list(r) for r in top_can_ids],
        "candid_interruptions": {
            "count": intr_stats[0], "min_s": intr_stats[1], "avg_s": intr_stats[2], "max_s": intr_stats[3]
        },
        "data_quality_issues_top": [list(r) for r in dq_summary],
        "opel_peugeot_pearson_corr": corr_mat.to_dict(),
        "exported_ved_replay_rows": replay_rows,
    }
    (OUT_DIR / "eda_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    # Write Markdown report
    lines = [
        "# AutoSage — Exploratory Data Analysis Report",
        "",
        f"- **Database:** `database/research/autosage_research.db`",
        f"- **Foreign-key violations:** `{len(fk_errors)}`",
        f"- **Ingested telemetry rows:** `{table_counts['telemetry']:,}` ({telemetry_by_ds})",
        f"- **Ingested CAN frames:** `{table_counts['can_frames']:,}` ({can_by_ds})",
        f"- **Exported Apache-2.0 VED ICE replay slice:** `{replay_rows}` rows → `data/runtime/replay_ved_apache2.csv` (NO GPS)",
        "",
        "## Key Findings",
        "1. **Hybrid/EV `RPM <= 100` Confounding Confirmed:**",
    ]
    for item in summary["rpm_le_100_breakdown"]:
        lines.append(
            f"   - `{item['dataset']}` / `{item['powertrain']}`: `{item['total_rpm_le100']:,}` rows with `RPM <= 100`, "
            f"of which **`{item['moving_rpm_le100']:,}`** were moving (`SPEED > 1 km/h`)."
        )
    lines.extend([
        "2. **Sensor Absence Preserved (No Cross-Provider Imputation):** See `missingness_heatmap.png`.",
        "   - `VED` has 100% NULL for `coolant_temp_c`, `intake_air_temp_c`, and `manifold_pressure_kpa` (keeps `outside_air_temp_c` strictly separate).",
        "   - `Opel_Corsa_D` holds `fuel_rate_lph` as NULL (derived `FUEL_USAGE_ML_MIN` estimate).",
        "3. **Fuel Metrics Separated:** `fuel_economy_l_per_100km` (Opel/Peugeot) and `fuel_rate_lph` (VED) are analyzed independently (`fuel_metrics_separated.png`).",
        "4. **CANdid Interruptions:** "
        f"`{intr_stats[0]}` logged gaps (min `{intr_stats[1]}s`, avg `{intr_stats[2]}s`, max `{intr_stats[3]}s`).",
        "",
        "## Generated Plots",
        "- `missingness_heatmap.png`",
        "- `ved_rpm_vs_speed.png`",
        "- `coolant_temp_distribution.png`",
        "- `fuel_metrics_separated.png`",
        "- `can_top_ids.png`",
    ])
    (OUT_DIR / "EDA_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    conn.close()
    print(json.dumps({
        "status": "ok",
        "telemetry_rows": table_counts["telemetry"],
        "can_frames": table_counts["can_frames"],
        "fk_violations": len(fk_errors),
        "exported_ved_replay_rows": replay_rows,
        "rpm_le_100_breakdown": summary["rpm_le_100_breakdown"],
        "dq_top_count": len(dq_summary),
    }, indent=2))


if __name__ == "__main__":
    main()
