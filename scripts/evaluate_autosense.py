"""Scientific validation on AutoSense-Data DTC-associated diesel telemetry.

Compares:
  1. Authors' official within-vehicle split (documents leakage: 8/8 vehicles shared,
     3.95% exact row overlap, 76.5% duplicate train rows, vehicle-ID shortcut via AAT/BARO).
  2. Honest Leave-One-Vehicle-Out (LOVO) vehicle-disjoint evaluation across all 8 runs.
  3. Models: LogisticRegression, RandomForest, GradientBoosting, IsolationForest, and
     AutoSage's production RollingAnomalyDetector (NumPy EWMA + Welford z-score).

CRITICAL SCIENTIFIC DISTINCTIONS:
  - Target = presence of manually documented active DTC(s) (has_active_dtc), NOT confirmed
    mechanical root-cause failure.
  - Zero active DTCs does NOT guarantee a vehicle is mechanically fault-free.
  - With only 8 vehicles (5 DTC-positive, 3 no-DTC), LOVO results have huge variance and
    are reported strictly as exploratory external diagnostic validation.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import psutil
from sklearn.ensemble import GradientBoostingClassifier, IsolationForest, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
)
from sklearn.preprocessing import StandardScaler

from src.diagnostics.rolling_detector import RollingAnomalyDetector

ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DB = ROOT / "database" / "research" / "autosage_research.db"
OUT_DIR = ROOT / "reports" / "evaluation"

FEATURE_NAMES = [
    "engine_rpm",
    "vehicle_speed_kmh",
    "coolant_temp_c",
    "intake_air_temp_c",
    "outside_air_temp_c",
    "engine_load_pct",
    "maf_gps",
    "manifold_pressure_kpa",
    "control_module_voltage_v",
    "barometric_pressure_kpa",
    "fuel_rail_pressure_kpa",
]


def _load_autosense() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    conn = sqlite3.connect(str(RESEARCH_DB))
    rows = conn.execute(
        """
        SELECT
            t.engine_rpm, t.vehicle_speed_kmh, t.coolant_temp_c, t.intake_air_temp_c,
            t.outside_air_temp_c, t.engine_load_pct, t.maf_gps, t.manifold_pressure_kpa,
            a.control_module_voltage_v, a.barometric_pressure_kpa, a.fuel_rail_pressure_kpa,
            d.has_active_dtc, d.official_split, d.vehicle_id, d.source_row
        FROM telemetry t
        JOIN autosense_aux_signals a ON a.source_id=t.source_id AND a.source_row=t.source_row
        JOIN autosense_dtc_labels d ON d.source_id=t.source_id AND d.source_row=t.source_row
        ORDER BY d.official_split, d.contiguous_run_index, d.source_row
        """
    ).fetchall()
    conn.close()

    X = np.array([[float(v) for v in r[:11]] for r in rows], dtype=np.float64)
    y = np.array([int(r[11]) for r in rows], dtype=np.int32)
    splits = np.array([str(r[12]) for r in rows])
    vids = np.array([int(r[13]) for r in rows], dtype=np.int32)
    srows = np.array([int(r[14]) for r in rows], dtype=np.int32)
    return X, y, splits, vids, srows


def _vehicle_names() -> dict[int, str]:
    conn = sqlite3.connect(str(RESEARCH_DB))
    m = {
        int(r[0]): str(r[1])
        for r in conn.execute("SELECT vehicle_id, source_vehicle_key FROM vehicles WHERE dataset_id='AutoSense'")
    }
    conn.close()
    return m


def _metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict[str, Any]:
    cm = confusion_matrix(y_true, y_pred, labels=[0, 1])
    tn, fp, fn, tp = [int(x) for x in cm.ravel()]
    far = (fp / (fp + tn)) if (fp + tn) > 0 else None
    return {
        "n": int(len(y_true)),
        "pos": int(np.sum(y_true == 1)),
        "neg": int(np.sum(y_true == 0)),
        "accuracy": round(float(accuracy_score(y_true, y_pred)), 4),
        "balanced_accuracy": round(float(balanced_accuracy_score(y_true, y_pred)), 4) if len(np.unique(y_true)) > 1 else None,
        "precision": round(float(precision_score(y_true, y_pred, zero_division=0)), 4),
        "recall": round(float(recall_score(y_true, y_pred, zero_division=0)), 4),
        "f1": round(float(f1_score(y_true, y_pred, zero_division=0)), 4),
        "false_alert_rate": round(float(far), 4) if far is not None else None,
        "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
    }


def _dedup_mask(X: np.ndarray, y: np.ndarray, vids: np.ndarray) -> np.ndarray:
    """Keep unique (vehicle, feature_row, label) rows to quantify duplicate inflation."""
    seen: set[tuple[Any, ...]] = set()
    keep = np.zeros(len(X), dtype=bool)
    for i in range(len(X)):
        key = (int(vids[i]), int(y[i])) + tuple(round(float(v), 4) for v in X[i])
        if key not in seen:
            seen.add(key)
            keep[i] = True
    return keep


def _eval_rolling_detector(X: np.ndarray, y: np.ndarray, vids: np.ndarray, splits: np.ndarray) -> dict[str, Any]:
    """Run production RollingAnomalyDetector per vehicle/session (streaming, no fitting leakage)."""
    det = RollingAnomalyDetector(thresholds_path=ROOT / "config/pid_thresholds.yaml")
    preds = np.zeros(len(X), dtype=np.int32)
    t0 = time.perf_counter()
    prev_key = None
    for i in range(len(X)):
        key = (int(vids[i]), str(splits[i]))
        if key != prev_key:
            det.reset_session_state()
            prev_key = key
        snap = {
            "epoch": float(i),
            "RPM": float(X[i, 0]),
            "SPEED": float(X[i, 1]),
            "ECT": float(X[i, 2]),
            "IAT": float(X[i, 3]),
            "OAT": float(X[i, 4]),
            "LOAD_PCT": float(X[i, 5]),
            "MAF": float(X[i, 6]),
            "MAP": float(X[i, 7]),
            "VPWR": float(X[i, 8]),
        }
        res = det.evaluate(snap)
        preds[i] = 1 if res.is_anomaly else 0
    lat_ms = (time.perf_counter() - t0) * 1000.0 / max(1, len(X))
    return {
        "metrics_all_rows": _metrics(y, preds),
        "avg_latency_ms_per_sample": round(lat_ms, 4),
    }


def _build_models(seed: int = 42) -> dict[str, Any]:
    return {
        "logistic_regression": LogisticRegression(max_iter=400, class_weight="balanced", random_state=seed),
        "random_forest": RandomForestClassifier(
            n_estimators=60, max_depth=8, class_weight="balanced", random_state=seed, n_jobs=2
        ),
        "gradient_boosting": GradientBoostingClassifier(
            n_estimators=60, max_depth=3, learning_rate=0.1, random_state=seed
        ),
    }


def _measure_artifact_overhead(model_obj: Any, scaler: StandardScaler, X_sample: np.ndarray) -> dict[str, float]:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "m.joblib"
        joblib.dump({"scaler": scaler, "model": model_obj}, p, compress=3)
        size_kb = round(p.stat().st_size / 1024.0, 2)
        rss0 = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
        loaded = joblib.load(p)
        rss1 = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
        t0 = time.perf_counter()
        xs = loaded["scaler"].transform(X_sample)
        _ = loaded["model"].predict(xs)
        pred_ms = (time.perf_counter() - t0) * 1000.0 / max(1, len(X_sample))
    return {
        "artifact_size_kb": size_kb,
        "load_rss_delta_mb": round(max(0.0, rss1 - rss0), 2),
        "batch_pred_ms_per_sample": round(pred_ms, 5),
    }


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    X, y, splits, vids, _ = _load_autosense()
    vnames = _vehicle_names()
    unique_vids = sorted(np.unique(vids).tolist())

    # Quantify duplicate inflation & vehicle-identity shortcut
    keep_dedup = _dedup_mask(X, y, vids)
    tr_mask = splits == "train"
    te_mask = splits == "test"

    # Drop ambient/barometric vehicle-ID shortcut features for ablation check
    NO_SHORTCUT_IDX = [0, 1, 2, 3, 5, 6, 7, 8, 10]  # drops AAT(4) & BARO(9)

    official_results: dict[str, Any] = {}
    lovo_results: dict[str, Any] = {}
    lovo_noshortcut: dict[str, Any] = {}

    # 1. Official within-vehicle split (leaky baseline — documented explicitly!)
    sc_off = StandardScaler().fit(X[tr_mask])
    X_tr_off, X_te_off = sc_off.transform(X[tr_mask]), sc_off.transform(X[te_mask])
    for mname, model in _build_models().items():
        model.fit(X_tr_off, y[tr_mask])
        preds = model.predict(X_te_off)
        overhead = _measure_artifact_overhead(model, sc_off, X[te_mask][:500])
        official_results[mname] = {
            **_metrics(y[te_mask], preds),
            **overhead,
        }

    # Unsupervised IsolationForest fit ONLY on no-DTC train rows
    iso_tr = X_tr_off[y[tr_mask] == 0]
    iso = IsolationForest(n_estimators=100, contamination=0.05, random_state=42, n_jobs=2).fit(iso_tr)
    iso_pred = (iso.predict(X_te_off) == -1).astype(np.int32)
    official_results["isolation_forest_unsupervised"] = {
        **_metrics(y[te_mask], iso_pred),
        **_measure_artifact_overhead(iso, sc_off, X[te_mask][:500]),
    }

    # 2. Honest Leave-One-Vehicle-Out (LOVO) on DEDUPLICATED rows (capped to 4000/veh for speed? No, full dedup!)
    Xd, yd, vd = X[keep_dedup], y[keep_dedup], vids[keep_dedup]
    for mname in ("logistic_regression", "random_forest", "gradient_boosting", "isolation_forest_unsupervised"):
        all_true: list[int] = []
        all_pred: list[int] = []
        per_veh: dict[str, Any] = {}
        for hold_vid in unique_vids:
            te_m = vd == hold_vid
            tr_m = ~te_m
            sc = StandardScaler().fit(Xd[tr_m])
            Xtr, Xte = sc.transform(Xd[tr_m]), sc.transform(Xd[te_m])
            if mname == "isolation_forest_unsupervised":
                mdl = IsolationForest(n_estimators=100, contamination=0.05, random_state=42, n_jobs=2)
                mdl.fit(Xtr[yd[tr_m] == 0])
                pr = (mdl.predict(Xte) == -1).astype(np.int32)
            else:
                mdl = _build_models()[mname]
                mdl.fit(Xtr, yd[tr_m])
                pr = mdl.predict(Xte)
            all_true.extend(yd[te_m].tolist())
            all_pred.extend(pr.tolist())
            true_cls = int(yd[te_m][0])
            hit_rate = float(np.mean(pr == true_cls))
            per_veh[vnames[hold_vid]] = {
                "n_dedup": int(np.sum(te_m)),
                "true_has_active_dtc": true_cls,
                "predicted_positive_rate": round(float(np.mean(pr)), 4),
                "vehicle_accuracy": round(hit_rate, 4),
            }
        lovo_results[mname] = {
            "aggregate": _metrics(np.array(all_true), np.array(all_pred)),
            "per_vehicle": per_veh,
        }

    # 3. LOVO ablation WITHOUT ambient/barometric vehicle-ID shortcut features (AAT, BARO dropped)
    Xns = Xd[:, NO_SHORTCUT_IDX]
    for mname in ("logistic_regression", "random_forest", "gradient_boosting"):
        all_true = []
        all_pred = []
        for hold_vid in unique_vids:
            te_m = vd == hold_vid
            tr_m = ~te_m
            sc = StandardScaler().fit(Xns[tr_m])
            mdl = _build_models()[mname]
            mdl.fit(sc.transform(Xns[tr_m]), yd[tr_m])
            pr = mdl.predict(sc.transform(Xns[te_m]))
            all_true.extend(yd[te_m].tolist())
            all_pred.extend(pr.tolist())
        lovo_noshortcut[mname] = _metrics(np.array(all_true), np.array(all_pred))

    # 4. Production RollingAnomalyDetector (streaming, zero training labels)
    rolling_all = _eval_rolling_detector(X, y, vids, splits)

    # Save structured summary JSON
    report = {
        "dataset": "AutoSense-Data (DOI: 10.6084/m9.figshare.35212381.v1)",
        "units_corrected_from_cbf": True,
        "total_rows": int(len(X)),
        "deduplicated_rows": int(np.sum(keep_dedup)),
        "duplicate_rows_pct": round(100.0 * (1.0 - float(np.sum(keep_dedup)) / len(X)), 2),
        "train_rows": int(np.sum(tr_mask)),
        "test_rows": int(np.sum(te_mask)),
        "vehicles_count": len(unique_vids),
        "label_definition": "has_active_dtc (1 = vehicle logged >=1 active DTC other than P0000; 0 = zero active DTCs reported). NOT confirmed mechanical component failure.",
        "leakage_findings": [
            "All 8 vehicles appear in both official MASTER_TRAIN_X.xlsx and MASTER_TEST_X.xlsx (within-vehicle split).",
            "3.95% (1,335 / 33,838) of official test rows match a training row identically.",
            "Kia Sportage (2017) has AAT 50.0-52.8 degC (122-127 degF), acting as a trivial vehicle-ID shortcut.",
            "Peugeot Expert (2014) is 100% stationary idle (VSS=0, RPM 742-758, MAF=0.03 lb/s); README P1351 absent from XLSX.",
        ],
        "official_split_within_vehicle_LEAKY": official_results,
        "lovo_vehicle_disjoint_dedup": lovo_results,
        "lovo_ablation_no_AAT_BARO": lovo_noshortcut,
        "production_rolling_detector": rolling_all,
        "conclusion": (
            "AutoSense is valuable as an external exploratory validation dataset, NOT sufficient "
            "to claim production supervised mechanical fault detection accuracy (only 8 diesel vehicles, "
            "single-vehicle DTC classes, strong vehicle-identity shortcuts). Production AutoSage remains "
            "deterministic rules + streaming RollingAnomalyDetector."
        ),
    }

    json_path = OUT_DIR / "autosense_validation.json"
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Markdown report
    lines = [
        "# AutoSense-Data Scientific Validation Report",
        "",
        "## 1. Scientific Label & Leakage Audit",
        f"- **Dataset:** AutoSense-Data (`10.6084/m9.figshare.35212381.v1`), **8 diesel vehicles**, **{len(X):,}** rows (**{int(np.sum(keep_dedup)):,}** deduplicated, **{report['duplicate_rows_pct']}%** exact duplicates).",
        "- **Unit Correction Verified from `FILE.cbf`:** Raw XLSX contradicted README. AutoSage converted `ECT`/`IAT`/`AAT` (°F → °C), `MAP`/`BARO`/`FRP` (psi → kPa), and `MAF` (lb/s → g/s).",
        "- **Label Caveat:** `has_active_dtc` reflects manually logged active DTC presence — **NOT** confirmed root-cause mechanical component failure, and zero active DTCs ≠ guaranteed fault-free.",
        "- **Leakage Warning:** Official Train/Test files share **all 8 vehicles** (`3.95%` exact row overlap). High official-split scores measure *vehicle memorization*, NOT unseen-vehicle fault generalization.",
        "",
        "## 2. Official Within-Vehicle Split (Leaky Baseline)",
        "| Model | Accuracy | Balanced Acc | Precision | Recall | F1 | FAR | Size (KB) | Load ΔRSS (MB) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for m, d in official_results.items():
        lines.append(
            f"| `{m}` | {d['accuracy']} | {d['balanced_accuracy']} | {d['precision']} | {d['recall']} | {d['f1']} | {d['false_alert_rate']} | {d['artifact_size_kb']} | {d['load_rss_delta_mb']} |"
        )
    lines += [
        "",
        "## 3. Honest Leave-One-Vehicle-Out (LOVO, Deduplicated, Vehicle-Disjoint)",
        "| Model | Accuracy | Balanced Acc | Precision | Recall | F1 | FAR | TN/FP/FN/TP |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |",
    ]
    for m, d in lovo_results.items():
        a = d["aggregate"]
        cm = a["confusion_matrix"]
        lines.append(
            f"| `{m}` | {a['accuracy']} | {a['balanced_accuracy']} | {a['precision']} | {a['recall']} | {a['f1']} | {a['false_alert_rate']} | {cm['tn']}/{cm['fp']}/{cm['fn']}/{cm['tp']} |"
        )
    lines += [
        "",
        "## 4. LOVO Ablation: Removing `AAT` and `BARO` Vehicle-ID Shortcuts",
        "| Model | Accuracy | Balanced Acc | Precision | Recall | F1 | FAR |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for m, a in lovo_noshortcut.items():
        lines.append(
            f"| `{m}` | {a['accuracy']} | {a['balanced_accuracy']} | {a['precision']} | {a['recall']} | {a['f1']} | {a['false_alert_rate']} |"
        )
    r_m = rolling_all["metrics_all_rows"]
    lines += [
        "",
        "## 5. Production Streaming `RollingAnomalyDetector` (Zero Fault Training)",
        f"- **All rows (`n={r_m['n']:,}`):** Accuracy `{r_m['accuracy']}`, Balanced Acc `{r_m['balanced_accuracy']}`, Alert/Recall on DTC-vehicles `{r_m['recall']}`, False Alert Rate on no-DTC vehicles `{r_m['false_alert_rate']}`, Latency `{rolling_all['avg_latency_ms_per_sample']} ms/sample`.",
        "- *Interpretation:* A streaming anomaly detector detects transient operating excursions, NOT persistent stationary DTC status flags — high DTC-vehicle agreement is neither expected nor required without dynamic fault transients.",
        "",
        "## 6. Scientific Conclusion",
        report["conclusion"],
    ]
    md_path = OUT_DIR / "AUTOSENSE_VALIDATION_REPORT.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("SAVED:", json_path, md_path)


if __name__ == "__main__":
    main()
