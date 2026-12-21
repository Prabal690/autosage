"""Automated 100% offline dataset extraction and diagnostic ML training pipeline."""

from __future__ import annotations

import csv
import json
import logging
import sys
import zipfile
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest, RandomForestClassifier
from sklearn.metrics import classification_report
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import MinMaxScaler

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.storage.db import UNIFIED_PIDS

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("train_diagnostics")

DATASET_DIR = ROOT / "vehicle gpt dataset"
EXTRACTED_DIR = ROOT / "data" / "extracted"
MODELS_DIR = ROOT / "models"
REAL_REPLAY_OUT = ROOT / "data" / "real_replay_sample.csv"

FEATURE_PIDS: list[str] = [
    "RPM",
    "SPEED",
    "LOAD_PCT",
    "ECT",
    "MAP",
    "MAF",
    "IAT",
    "FUEL_RATE",
]

# Column mapping from diverse public OBD-II datasets to unified SAE J1979 PIDs
COLUMN_ALIASES: dict[str, str] = {
    # RPM
    "EngineRPM": "RPM",
    "Engine RPM[RPM]": "RPM",
    "RPM": "RPM",
    # Speed
    "VehicleSpeedInstantaneous": "SPEED",
    "Vehicle Speed[km/h]": "SPEED",
    "SPEED": "SPEED",
    # Load
    "EngineLoad": "LOAD_PCT",
    "Absolute Load[%]": "LOAD_PCT",
    "ABSOLUTE_LOAD": "LOAD_PCT",
    "ENGINE_LOAD": "LOAD_PCT",
    "LOAD_PCT": "LOAD_PCT",
    # Coolant Temp
    "EngineCoolantTemperature": "ECT",
    "COOLANT_TEMP": "ECT",
    "ECT": "ECT",
    # Manifold Absolute Pressure
    "ManifoldAbsolutePressure": "MAP",
    "INTAKE_PRESSURE": "MAP",
    "MAP": "MAP",
    # Mass Air Flow
    "MassAirFlow": "MAF",
    "MAF[g/sec]": "MAF",
    "MAF": "MAF",
    # Intake Air Temperature
    "IntakeAirTemperature": "IAT",
    "INTAKE_TEMP": "IAT",
    "OAT[DegC]": "IAT",
    "IAT": "IAT",
    # Fuel Rate
    "FuelConsumptionAverage": "FUEL_RATE",
    "Fuel Rate[L/hr]": "FUEL_RATE",
    "FUEL_RATE": "FUEL_RATE",
    # Extra telemetry columns preserved for Replay Sample
    "THROTTLE_POS": "TP",
    "TP": "TP",
    "SHORT_FUEL_TRIM_1": "SHRTFT1",
    "Short Term Fuel Trim Bank 1[%]": "SHRTFT1",
    "SHRTFT1": "SHRTFT1",
    "LONG_FUEL_TRIM_1": "LONGFT1",
    "Long Term Fuel Trim Bank 1[%]": "LONGFT1",
    "LONGFT1": "LONGFT1",
    "O2_B1S1": "O2_B1S1",
    "ELM_VOLTAGE": "VPWR",
    "VPWR": "VPWR",
}

PHYSICAL_MAX: dict[str, float] = {
    "RPM": 8000.0,
    "SPEED": 255.0,
    "LOAD_PCT": 100.0,
    "ECT": 215.0,
    "MAP": 255.0,
    "MAF": 655.35,
    "IAT": 215.0,
    "FUEL_RATE": 100.0,
}


def extract_archives(dataset_dir: Path, extracted_dir: Path) -> list[Path]:
    """Recursively scan dataset_dir and extract .zip and .7z archives into extracted_dir."""
    extracted_dir.mkdir(parents=True, exist_ok=True)
    if not dataset_dir.exists():
        logger.warning("Dataset directory not found: %s", dataset_dir)
        return []

    for archive in sorted(dataset_dir.rglob("*")):
        if not archive.is_file():
            continue
        suffix = archive.suffix.lower()
        target_dir = extracted_dir / archive.stem

        if suffix == ".zip":
            if target_dir.exists() and any(target_dir.rglob("*.csv")):
                logger.info("Skipping already extracted ZIP: %s", archive.name)
                continue
            target_dir.mkdir(parents=True, exist_ok=True)
            try:
                with zipfile.ZipFile(archive, "r") as zf:
                    zf.extractall(target_dir)
                logger.info("Extracted ZIP %s -> %s", archive.name, target_dir)
            except Exception as exc:
                logger.warning("Failed to extract ZIP %s: %s", archive.name, exc)

        elif suffix == ".7z":
            if target_dir.exists() and any(target_dir.rglob("*.csv")):
                logger.info("Skipping already extracted 7Z: %s", archive.name)
                continue
            target_dir.mkdir(parents=True, exist_ok=True)
            try:
                import py7zr  # type: ignore

                with py7zr.SevenZipFile(archive, mode="r") as sz:
                    sz.extractall(path=target_dir)
                logger.info("Extracted 7Z %s -> %s", archive.name, target_dir)
            except Exception as exc:
                logger.warning("Failed to extract 7Z %s (%s); continuing with available CSVs.", archive.name, exc)

    csv_files: list[Path] = []
    seen: set[Path] = set()
    for base in (dataset_dir, extracted_dir):
        if not base.exists():
            continue
        for p in sorted(base.rglob("*.csv")):
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                csv_files.append(p)
    return csv_files


def detect_csv_format(csv_path: Path) -> tuple[str, str]:
    """Detect delimiter (';' vs ',') and decimal separator (',' vs '.') from header & sample rows."""
    with csv_path.open("r", encoding="utf-8", errors="ignore") as f:
        header = f.readline()
        sample_lines = [f.readline() for _ in range(5)]

    sep = ";" if header.count(";") > header.count(",") else ","
    sample_body = "\n".join(sample_lines)
    if sep == ";":
        decimal = "," if "," in sample_body else "."
    else:
        decimal = "."
    return sep, decimal


def parse_and_normalize_csv(csv_path: Path, max_rows: int = 12000) -> pd.DataFrame | None:
    """Parse a CSV file, map to SAE J1979 PIDs, clean NaNs, and clamp negative values to 0.0."""
    try:
        sep, decimal = detect_csv_format(csv_path)
        header_df = pd.read_csv(csv_path, sep=sep, nrows=0, encoding="utf-8", encoding_errors="ignore")
    except Exception as exc:
        logger.warning("Skipping unreadable CSV %s: %s", csv_path.name, exc)
        return None

    raw_cols = list(header_df.columns)
    rename_map: dict[str, str] = {}
    used_targets: set[str] = set()
    for col in raw_cols:
        target = COLUMN_ALIASES.get(col.strip())
        if target and target not in used_targets:
            rename_map[col] = target
            used_targets.add(target)

    # Require RPM plus at least 2 other mapped core PIDs to qualify as OBD-II telemetry
    if "RPM" not in used_targets or len(used_targets & set(FEATURE_PIDS)) < 3:
        return None

    usecols = list(rename_map.keys())
    has_ml_min = "FUEL_USAGE_ML_MIN" in raw_cols and "FUEL_RATE" not in used_targets
    if has_ml_min:
        usecols.append("FUEL_USAGE_ML_MIN")

    try:
        df = pd.read_csv(
            csv_path,
            sep=sep,
            decimal=decimal,
            usecols=usecols,
            nrows=max_rows,
            encoding="utf-8",
            encoding_errors="ignore",
            low_memory=False,
        )
    except Exception as exc:
        logger.warning("Failed parsing %s: %s", csv_path.name, exc)
        return None

    df = df.rename(columns=rename_map)
    if has_ml_min and "FUEL_USAGE_ML_MIN" in df.columns:
        df["FUEL_RATE"] = pd.to_numeric(df["FUEL_USAGE_ML_MIN"], errors="coerce") * 0.06
        df = df.drop(columns=["FUEL_USAGE_ML_MIN"])

    for col in df.columns:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    # Drop rows without RPM
    df = df.dropna(subset=["RPM"]).copy()
    if df.empty:
        return None

    # Ensure all 8 feature columns exist (missing columns filled later with global healthy medians)
    for pid in FEATURE_PIDS:
        if pid not in df.columns:
            df[pid] = np.nan

    # Clamp physically impossible negative values to 0.0 across all 8 core PIDs
    for pid in FEATURE_PIDS:
        df[pid] = df[pid].clip(lower=0.0, upper=PHYSICAL_MAX[pid])

    df["__source_file"] = csv_path.name
    return df


def load_unified_dataset(csv_files: list[Path]) -> tuple[pd.DataFrame, list[str]]:
    """Load, combine, and impute unified telemetry dataframe across all valid CSVs."""
    frames: list[pd.DataFrame] = []
    used_files: list[str] = []

    for csv_path in csv_files:
        # Read full smaller files (e.g., opel/peugeot), cap huge VED weekly chunks at 4000 rows each
        is_ved = "VED_" in csv_path.name
        cap = 4000 if is_ved else 60000
        parsed = parse_and_normalize_csv(csv_path, max_rows=cap)
        if parsed is not None and len(parsed) > 0:
            frames.append(parsed)
            used_files.append(csv_path.name)
            logger.info("Loaded %-32s | rows=%6d | cols=%s", csv_path.name, len(parsed), [c for c in FEATURE_PIDS if parsed[c].notna().any()])

    if not frames:
        raise RuntimeError("No valid OBD-II telemetry CSVs found in dataset or extracted directories.")

    combined = pd.concat(frames, ignore_index=True)

    # Require at least 4 non-NaN core PIDs per row
    non_na_counts = combined[FEATURE_PIDS].notna().sum(axis=1)
    combined = combined[non_na_counts >= 4].copy()

    # Fill residual isolated NaNs with median per PID (computed on clean Engine-On / overall values)
    for pid in FEATURE_PIDS:
        med = float(combined[pid].median(skipna=True)) if combined[pid].notna().any() else 0.0
        combined[pid] = combined[pid].fillna(med).clip(lower=0.0, upper=PHYSICAL_MAX[pid])

    # Fill optional replay columns if absent
    optional_defaults = {
        "SHRTFT1": 0.0,
        "LONGFT1": 0.8,
        "O2_B1S1": 0.45,
        "TP": 14.0,
        "VPWR": 14.0,
        "FRP": 350.0,
    }
    for pid, default_val in optional_defaults.items():
        if pid not in combined.columns:
            combined[pid] = default_val
        else:
            combined[pid] = combined[pid].fillna(default_val)

    return combined.reset_index(drop=True), used_files


def inject_gaussian_faults(
    engine_on_df: pd.DataFrame,
    n_samples: int,
    seed: int = 42,
) -> pd.DataFrame:
    """
    Generate labeled synthetic anomalies from real Engine-On rows using Gaussian perturbation:
      x_anom = x_orig * (1 + N(0, d_a)), d_a in {0.5, 1.5, 3.0}
    across Coolant (ECT), Fuel/Intake (MAP, MAF, IAT), and Engine Load (RPM, LOAD_PCT).
    """
    rng = np.random.default_rng(seed)
    sampled = engine_on_df[FEATURE_PIDS].sample(n=n_samples, replace=len(engine_on_df) < n_samples, random_state=seed).copy().reset_index(drop=True)

    groups: list[tuple[str, ...]] = [
        ("ECT",),
        ("MAP", "MAF", "IAT"),
        ("RPM", "LOAD_PCT"),
    ]
    d_choices = np.array([0.5, 1.5, 3.0])

    for idx in range(len(sampled)):
        group = groups[idx % len(groups)]
        d_a = float(rng.choice(d_choices))
        for pid in group:
            orig = float(sampled.at[idx, pid])
            eps = float(rng.normal(0.0, d_a))
            if abs(eps) < 0.25:
                eps = 0.35 if eps >= 0 else -0.35
            base = orig if orig > 1e-3 else 10.0
            perturbed = max(0.0, min(PHYSICAL_MAX[pid], base * (1.0 + eps)))
            sampled.at[idx, pid] = perturbed

    return sampled


def export_real_replay_sample(df: pd.DataFrame, out_path: Path, n_rows: int = 1500) -> int:
    """Export a clean 1,500-row Engine-On slice matching replay_source.py's schema."""
    engine_on = df[df["RPM"] > 100.0].copy()
    # Prefer rich contiguous rows (with real ECT & MAP from opel/peugeot or dataset.csv)
    rich = engine_on[engine_on["__source_file"].str.contains("opel|peugeot|dataset", case=False, na=False)]
    source_pool = rich if len(rich) >= n_rows else engine_on
    slice_df = source_pool.head(n_rows).copy().reset_index(drop=True)
    slice_df.insert(0, "t", range(len(slice_df)))

    cols = ["t", *UNIFIED_PIDS]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    slice_df[cols].round(4).to_csv(out_path, index=False)
    logger.info("Exported %d Engine-On rows to %s", len(slice_df), out_path)
    return len(slice_df)


def main() -> None:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)

    logger.info("Step 1: Scanning & extracting archives from %s", DATASET_DIR)
    csv_files = extract_archives(DATASET_DIR, EXTRACTED_DIR)
    logger.info("Discovered %d CSV files.", len(csv_files))

    logger.info("Step 2: Parsing & normalizing SAE J1979 PIDs...")
    df, used_files = load_unified_dataset(csv_files)
    logger.info("Unified dataset shape: %s (%d files used)", df.shape, len(used_files))

    # Step 3a: Fit MinMaxScaler
    X_all = df[FEATURE_PIDS].to_numpy(dtype=np.float64)
    scaler = MinMaxScaler()
    X_all_scaled = scaler.fit_transform(X_all)
    joblib.dump(scaler, MODELS_DIR / "pid_scaler.joblib")
    logger.info("Saved models/pid_scaler.joblib")

    # Step 3b: Engine-Off IsolationForest
    off_mask = df["RPM"] <= 100.0
    if int(off_mask.sum()) >= 50:
        off_df = df[off_mask]
        off_mode = "rpm_le_100"
    else:
        off_df = df.nsmallest(min(500, len(df)), "RPM")
        off_mode = "lowest_500_rpm_fallback"

    X_off_scaled = scaler.transform(off_df[FEATURE_PIDS].to_numpy(dtype=np.float64))
    iso_forest = IsolationForest(n_estimators=100, contamination=0.02, random_state=42)
    iso_forest.fit(X_off_scaled)
    joblib.dump(iso_forest, MODELS_DIR / "iso_forest_off.joblib")
    logger.info("Saved models/iso_forest_off.joblib (rows=%d, mode=%s)", len(off_df), off_mode)

    # Step 3c & 3d: Engine-On Gaussian Fault Injection + RF SHAP Surrogate
    engine_on_df = df[df["RPM"] > 100.0]
    n_normal = min(15000, len(engine_on_df))
    normal_sample = engine_on_df[FEATURE_PIDS].sample(n=n_normal, random_state=42).reset_index(drop=True)
    fault_sample = inject_gaussian_faults(engine_on_df, n_samples=n_normal, seed=42)

    X_rf = np.vstack([
        scaler.transform(normal_sample.to_numpy(dtype=np.float64)),
        scaler.transform(fault_sample.to_numpy(dtype=np.float64)),
    ])
    y_rf = np.concatenate([np.zeros(len(normal_sample), dtype=int), np.ones(len(fault_sample), dtype=int)])

    X_train, X_test, y_train, y_test = train_test_split(
        X_rf, y_rf, test_size=0.25, random_state=42, stratify=y_rf
    )
    rf_clf = RandomForestClassifier(
        n_estimators=100,
        max_depth=14,
        random_state=42,
        n_jobs=-1,
    )
    rf_clf.fit(X_train, y_train)
    y_pred = rf_clf.predict(X_test)
    report_str = classification_report(y_test, y_pred, target_names=["Normal", "InjectedFault"], digits=4)
    report_dict = classification_report(y_test, y_pred, target_names=["Normal", "InjectedFault"], output_dict=True)
    print("\n=== RF SHAP Surrogate Classification Report (Held-Out 25% Split) ===")
    print(report_str)

    # Re-fit on full balanced dataset before saving or keep held-out evaluated model (keep evaluated model for honesty)
    joblib.dump(rf_clf, MODELS_DIR / "rf_shap_explainer.joblib", compress=3)
    logger.info("Saved models/rf_shap_explainer.joblib")

    # Step 4: Export 1,500-row real replay dataset
    replay_rows = export_real_replay_sample(df, REAL_REPLAY_OUT, n_rows=1500)

    # Save metadata
    meta: dict[str, Any] = {
        "feature_names": FEATURE_PIDS,
        "total_rows": int(len(df)),
        "engine_off_rows": int(len(off_df)),
        "engine_off_selection": off_mode,
        "engine_on_rows": int(len(engine_on_df)),
        "rf_train_rows": int(len(X_train)),
        "rf_test_rows": int(len(X_test)),
        "source_files": used_files,
        "replay_sample_rows": replay_rows,
        "metrics": {
            "accuracy": round(float(report_dict["accuracy"]), 4),
            "fault_precision": round(float(report_dict["InjectedFault"]["precision"]), 4),
            "fault_recall": round(float(report_dict["InjectedFault"]["recall"]), 4),
            "fault_f1": round(float(report_dict["InjectedFault"]["f1-score"]), 4),
        },
    }
    (MODELS_DIR / "model_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    logger.info("Saved models/model_meta.json")


if __name__ == "__main__":
    main()
