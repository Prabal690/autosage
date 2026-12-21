"""State-aware background anomaly detector (Engine-Off IsolationForest & Engine-On t-SNE + DBSCAN)."""

from __future__ import annotations

import json
import logging
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import joblib
import numpy as np
from sklearn.cluster import DBSCAN
from sklearn.ensemble import IsolationForest
from sklearn.manifold import TSNE
from sklearn.preprocessing import MinMaxScaler

from src.ingestion.adapter import load_pid_thresholds
from src.storage.db import UNIFIED_PIDS

logger = logging.getLogger(__name__)


@dataclass
class DetectionResult:
    is_anomaly: bool
    suppressed: bool
    engine_state: str
    detector: str
    anomaly_score: float
    reason: str = ""
    baseline_samples: list[dict[str, Any]] = field(default_factory=list)


class AnomalyDetector:
    """
    Lightweight (<50 MB RAM) background anomaly detector:
      - Suppresses alerts during the first 30s after engine start (SAE J1699 warm-up guard).
      - Engine-Off (RPM == 0): IsolationForest (n_estimators=100).
      - Engine-On (RPM > 0, runtime > 30s): t-SNE + DBSCAN (Euclidean, eps in [0.1, 0.5], min_samples=4).
    """

    def __init__(
        self,
        thresholds_path: str | Path = "config/pid_thresholds.yaml",
        models_dir: str | Path = "models",
        window_size: int = 80,
        dbscan_eps: float = 0.30,
        dbscan_min_samples: int = 4,
        random_state: int = 42,
    ) -> None:
        if not (0.1 <= dbscan_eps <= 0.5):
            raise ValueError("dbscan_eps must be in [0.1, 0.5]")
        self.thresholds = load_pid_thresholds(thresholds_path)
        self.models_dir = Path(models_dir)
        self.window_size = window_size
        self.dbscan_eps = dbscan_eps
        self.dbscan_min_samples = dbscan_min_samples
        self.random_state = random_state

        self._engine_off_baseline: deque[np.ndarray] = deque(maxlen=window_size)
        self._engine_on_baseline: deque[np.ndarray] = deque(maxlen=window_size)
        self._engine_on_dicts: deque[dict[str, Any]] = deque(maxlen=window_size)
        self._engine_off_dicts: deque[dict[str, Any]] = deque(maxlen=window_size)
        self._iso_forest: Optional[IsolationForest] = None
        self._iso_fitted_count: int = 0

        self.trained_scaler: Optional[MinMaxScaler] = None
        self.trained_iso_forest_off: Optional[IsolationForest] = None
        self.trained_feature_names: list[str] = []
        self._load_trained_artifacts()

        self._seed_reference_baselines()

    def _load_trained_artifacts(self) -> None:
        scaler_path = self.models_dir / "pid_scaler.joblib"
        iso_path = self.models_dir / "iso_forest_off.joblib"
        meta_path = self.models_dir / "model_meta.json"
        if scaler_path.exists() and iso_path.exists():
            try:
                self.trained_scaler = joblib.load(scaler_path)
                self.trained_iso_forest_off = joblib.load(iso_path)
                if meta_path.exists():
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    self.trained_feature_names = list(meta.get("feature_names", []))
                logger.info("Loaded pre-trained pid_scaler and iso_forest_off from %s", self.models_dir)
            except Exception as exc:
                logger.warning("Failed loading trained detector artifacts (%s); using on-the-fly fallback.", exc)
                self.trained_scaler = None
                self.trained_iso_forest_off = None

    def _pid_defaults(self, engine_on: bool) -> dict[str, float]:
        if engine_on:
            return {
                "RPM": 850.0,
                "SPEED": 25.0,
                "ECT": 88.0,
                "MAF": 3.5,
                "MAP": 36.0,
                "IAT": 28.0,
                "SHRTFT1": 0.0,
                "LONGFT1": 1.0,
                "O2_B1S1": 0.45,
                "TP": 14.0,
                "LOAD_PCT": 25.0,
                "VPWR": 14.0,
                "FUEL_RATE": 1.1,
                "FRP": 360.0,
            }
        return {
            "RPM": 0.0,
            "SPEED": 0.0,
            "ECT": 28.0,
            "MAF": 0.0,
            "MAP": 101.0,
            "IAT": 25.0,
            "SHRTFT1": 0.0,
            "LONGFT1": 0.5,
            "O2_B1S1": 0.45,
            "TP": 0.0,
            "LOAD_PCT": 0.0,
            "VPWR": 12.5,
            "FUEL_RATE": 0.0,
            "FRP": 280.0,
        }

    def _snapshot_to_vec(self, snap: dict[str, Any], engine_on: bool) -> np.ndarray:
        defaults = self._pid_defaults(engine_on)
        return np.array(
            [float(snap[pid]) if snap.get(pid) is not None else defaults[pid] for pid in UNIFIED_PIDS],
            dtype=np.float64,
        )

    def _seed_reference_baselines(self) -> None:
        rng = np.random.default_rng(self.random_state)
        # Seed compact healthy baselines so detection works immediately even on short sessions
        off_base = self._pid_defaults(engine_on=False)
        for _ in range(16):
            row = dict(off_base)
            row["ECT"] += float(rng.normal(0, 2.0))
            row["VPWR"] += float(rng.normal(0, 0.12))
            row["IAT"] += float(rng.normal(0, 1.5))
            self._engine_off_dicts.append(row)
            self._engine_off_baseline.append(self._snapshot_to_vec(row, engine_on=False))

        on_base = self._pid_defaults(engine_on=True)
        for i in range(20):
            row = dict(on_base)
            cruise = (i % 5) * 15.0
            row["SPEED"] = cruise
            row["RPM"] = 780.0 + cruise * 22.0 + float(rng.normal(0, 25.0))
            row["ECT"] = 86.0 + float(rng.normal(0, 2.5))
            row["MAF"] = 2.6 + (row["RPM"] - 780.0) * 0.011 + float(rng.normal(0, 0.2))
            row["MAP"] = 33.0 + (row["RPM"] - 780.0) * 0.02 + float(rng.normal(0, 1.2))
            row["IAT"] = 29.0 + float(rng.normal(0, 1.5))
            row["SHRTFT1"] = float(rng.normal(0, 1.8))
            row["LONGFT1"] = 1.0 + float(rng.normal(0, 0.8))
            row["O2_B1S1"] = float(np.clip(0.45 + rng.normal(0, 0.18), 0.1, 0.85))
            row["TP"] = 12.0 + cruise * 0.28 + float(rng.normal(0, 0.6))
            row["LOAD_PCT"] = 22.0 + cruise * 0.35 + float(rng.normal(0, 1.5))
            row["VPWR"] = 14.05 + float(rng.normal(0, 0.08))
            row["FUEL_RATE"] = 0.9 + (row["RPM"] - 780.0) * 0.003 + float(rng.normal(0, 0.05))
            row["FRP"] = 360.0 + (row["RPM"] - 780.0) * 0.07 + float(rng.normal(0, 8.0))
            self._engine_on_dicts.append(row)
            self._engine_on_baseline.append(self._snapshot_to_vec(row, engine_on=True))

    def fit_baseline(self, snapshots: list[dict[str, Any]]) -> None:
        """Replace or augment reference baselines with real vehicle normal snapshots."""
        off_vecs, off_dicts = [], []
        on_vecs, on_dicts = [], []
        for s in snapshots:
            rpm = float(s.get("RPM") or 0.0)
            if rpm <= 0.0:
                off_vecs.append(self._snapshot_to_vec(s, engine_on=False))
                off_dicts.append(s)
            else:
                on_vecs.append(self._snapshot_to_vec(s, engine_on=True))
                on_dicts.append(s)
        if len(off_vecs) >= 6:
            self._engine_off_baseline = deque(off_vecs[-self.window_size :], maxlen=self.window_size)
            self._engine_off_dicts = deque(off_dicts[-self.window_size :], maxlen=self.window_size)
            self._iso_forest = None
        if len(on_vecs) >= 8:
            self._engine_on_baseline = deque(on_vecs[-self.window_size :], maxlen=self.window_size)
            self._engine_on_dicts = deque(on_dicts[-self.window_size :], maxlen=self.window_size)

    def _threshold_deviation_score(self, snap: dict[str, Any]) -> tuple[float, list[str]]:
        """Normalized deviation outside normal_min..normal_max from pid_thresholds.yaml."""
        pids_cfg = self.thresholds.get("pids", {})
        deviations: list[tuple[float, str]] = []
        engine_on = float(snap.get("RPM") or 0.0) > 0.0

        for pid, meta in pids_cfg.items():
            val = snap.get(pid)
            if val is None:
                continue
            v = float(val)
            # When engine is off, ECT being ambient (<70C), RPM=0, MAF=0, LOAD=0 are normal
            if not engine_on and pid in {"ECT", "MAF", "LOAD_PCT", "RPM", "SPEED", "FUEL_RATE"}:
                continue
            n_min = meta.get("normal_min")
            n_max = meta.get("normal_max")
            if n_min is None or n_max is None:
                continue
            span = max(1.0, float(n_max) - float(n_min))
            if v < float(n_min):
                dev = (float(n_min) - v) / span
                deviations.append((dev, f"{pid}={v:.2f} below {n_min}"))
            elif v > float(n_max):
                dev = (v - float(n_max)) / span
                deviations.append((dev, f"{pid}={v:.2f} above {n_max}"))

        if not deviations:
            return 0.0, []
        deviations.sort(reverse=True)
        top_dev = deviations[0][0]
        score = float(np.clip(top_dev * 1.6, 0.0, 1.0))
        return score, [msg for _, msg in deviations[:3]]

    def _detect_engine_off(self, snap: dict[str, Any]) -> DetectionResult:
        vec = self._snapshot_to_vec(snap, engine_on=False)
        if self.trained_iso_forest_off is not None and self.trained_scaler is not None and self.trained_feature_names:
            defaults = self._pid_defaults(engine_on=False)
            feat_vec = np.array(
                [[float(snap[p]) if snap.get(p) is not None else defaults.get(p, 0.0) for p in self.trained_feature_names]],
                dtype=np.float64,
            )
            scaled = self.trained_scaler.transform(feat_vec)
            pred = int(self.trained_iso_forest_off.predict(scaled)[0])
            raw_df = float(self.trained_iso_forest_off.decision_function(scaled)[0])
            detector_name = "IsolationForest"
            mode_note = "IsolationForest (pre-trained) outlier"
        else:
            X_base = np.vstack(list(self._engine_off_baseline))
            if self._iso_forest is None or abs(len(X_base) - self._iso_fitted_count) >= 5:
                self._iso_forest = IsolationForest(
                    n_estimators=100,
                    contamination=0.05,
                    random_state=self.random_state,
                )
                self._iso_forest.fit(X_base)
                self._iso_fitted_count = len(X_base)

            pred = int(self._iso_forest.predict(vec.reshape(1, -1))[0])
            raw_df = float(self._iso_forest.decision_function(vec.reshape(1, -1))[0])
            detector_name = "IsolationForest"
            mode_note = "IsolationForest outlier"

        iso_score = float(np.clip(0.5 - raw_df * 2.0, 0.0, 1.0))
        thresh_score, thresh_reasons = self._threshold_deviation_score(snap)
        combined_score = round(max(iso_score, thresh_score), 4)
        is_anom = (pred == -1 and combined_score >= 0.45) or thresh_score >= 0.50

        baseline_dicts = list(self._engine_off_dicts)
        if not is_anom:
            self._engine_off_baseline.append(vec)
            self._engine_off_dicts.append(snap)

        reason = "; ".join(thresh_reasons) if thresh_reasons else (mode_note if is_anom else "Nominal")
        return DetectionResult(
            is_anomaly=bool(is_anom),
            suppressed=False,
            engine_state="ENGINE_OFF",
            detector=detector_name,
            anomaly_score=combined_score,
            reason=reason,
            baseline_samples=baseline_dicts,
        )

    def _detect_engine_on(self, snap: dict[str, Any]) -> DetectionResult:
        vec = self._snapshot_to_vec(snap, engine_on=True)
        X_base = np.vstack(list(self._engine_on_baseline))
        scaler = MinMaxScaler()
        X_base_scaled = scaler.fit_transform(X_base)
        vec_scaled = scaler.transform(vec.reshape(1, -1))
        X_all = np.vstack([X_base_scaled, vec_scaled])

        n_samples = X_all.shape[0]
        perplexity = float(max(2, min(12, (n_samples - 1) // 3)))
        tsne = TSNE(
            n_components=2,
            perplexity=perplexity,
            init="pca",
            learning_rate="auto",
            max_iter=250,
            random_state=self.random_state,
        )
        embedded = tsne.fit_transform(X_all)
        emb_scaled = MinMaxScaler().fit_transform(embedded)

        dbscan = DBSCAN(eps=self.dbscan_eps, min_samples=self.dbscan_min_samples, metric="euclidean")
        labels = dbscan.fit_predict(emb_scaled)
        latest_label = int(labels[-1])

        # Also check nearest distance in scaled feature space to baseline cluster
        dists = np.linalg.norm(X_base_scaled - vec_scaled[0], axis=1)
        min_feat_dist = float(np.min(dists))
        feat_score = float(np.clip((min_feat_dist - 0.35) / 1.15, 0.0, 1.0))

        thresh_score, thresh_reasons = self._threshold_deviation_score(snap)
        dbscan_outlier = latest_label == -1
        combined_score = round(
            max(thresh_score, feat_score, 0.65 if dbscan_outlier and feat_score > 0.25 else 0.0),
            4,
        )
        is_anom = bool((dbscan_outlier and (feat_score > 0.22 or thresh_score > 0.25)) or thresh_score >= 0.45)

        baseline_dicts = list(self._engine_on_dicts)
        if not is_anom:
            self._engine_on_baseline.append(vec)
            self._engine_on_dicts.append(snap)

        reason = "; ".join(thresh_reasons) if thresh_reasons else (
            "t-SNE + DBSCAN spatial outlier" if is_anom else "Nominal"
        )
        return DetectionResult(
            is_anomaly=is_anom,
            suppressed=False,
            engine_state="ENGINE_ON",
            detector="t-SNE+DBSCAN",
            anomaly_score=combined_score,
            reason=reason,
            baseline_samples=baseline_dicts,
        )

    def evaluate(self, snap: dict[str, Any]) -> DetectionResult:
        """Evaluate a normalized snapshot and return DetectionResult."""
        if snap.get("suppress_anomalies"):
            return DetectionResult(
                is_anomaly=False,
                suppressed=True,
                engine_state=snap.get("engine_state", "ENGINE_ON"),
                detector="WarmupGuard",
                anomaly_score=0.0,
                reason="SAE J1699 30s warm-up guard active",
            )

        rpm = float(snap.get("RPM") or 0.0)
        if rpm <= 0.0:
            return self._detect_engine_off(snap)
        return self._detect_engine_on(snap)
