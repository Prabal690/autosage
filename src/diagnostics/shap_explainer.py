"""Random Forest + SHAP TreeExplainer for root-cause PID ranking."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

import joblib
import numpy as np
import shap
from sklearn.ensemble import RandomForestClassifier
from sklearn.preprocessing import MinMaxScaler

from src.storage.db import UNIFIED_PIDS

logger = logging.getLogger(__name__)


class ShapRootCauseExplainer:
    """
    Loads pre-trained RandomForestClassifier + MinMaxScaler from models/ when available
    and runs shap.TreeExplainer to rank top contributing PIDs. Falls back to
    on-the-fly fitting when artifacts are absent or when the anomaly occurs on a
    PID outside the pre-trained feature set (e.g., VPWR).
    """

    def __init__(
        self,
        n_estimators: int = 100,
        random_state: int = 42,
        models_dir: str | Path = "models",
    ) -> None:
        self.n_estimators = n_estimators
        self.random_state = random_state
        self.models_dir = Path(models_dir)

        self.trained_rf: Optional[RandomForestClassifier] = None
        self.trained_scaler: Optional[MinMaxScaler] = None
        self.trained_explainer: Optional[shap.TreeExplainer] = None
        self.trained_feature_names: list[str] = []
        self._load_trained_artifacts()

    def _load_trained_artifacts(self) -> None:
        rf_path = self.models_dir / "rf_shap_explainer.joblib"
        scaler_path = self.models_dir / "pid_scaler.joblib"
        meta_path = self.models_dir / "model_meta.json"
        if rf_path.exists() and scaler_path.exists() and meta_path.exists():
            try:
                self.trained_rf = joblib.load(rf_path)
                self.trained_scaler = joblib.load(scaler_path)
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                self.trained_feature_names = list(meta.get("feature_names", []))
                self.trained_explainer = shap.TreeExplainer(self.trained_rf)
                logger.info("Loaded pre-trained rf_shap_explainer from %s", self.models_dir)
            except Exception as exc:
                logger.warning("Failed loading rf_shap_explainer (%s); using fallback.", exc)
                self.trained_rf = None
                self.trained_scaler = None
                self.trained_explainer = None

    @staticmethod
    def _to_matrix(snapshots: list[dict[str, Any]], pids: tuple[str, ...] | list[str], medians: np.ndarray | None = None) -> np.ndarray:
        rows = []
        for s in snapshots:
            row = []
            for idx, pid in enumerate(pids):
                val = s.get(pid)
                if val is None:
                    row.append(float(medians[idx]) if medians is not None else 0.0)
                else:
                    row.append(float(val))
            rows.append(row)
        return np.array(rows, dtype=np.float64)

    @staticmethod
    def _extract_class1_shap(shap_vals: Any) -> np.ndarray:
        if isinstance(shap_vals, list):
            return np.asarray(shap_vals[1])[0]
        arr = np.asarray(shap_vals)
        if arr.ndim == 3:
            return arr[0, :, 1]
        return arr[0]

    def _has_external_pid_outlier(
        self,
        anomalous_snapshot: dict[str, Any],
        baseline_snapshots: list[dict[str, Any]],
    ) -> bool:
        """Check if primary deviation is on a PID not covered by trained_feature_names (e.g. VPWR)."""
        if not self.trained_feature_names or not baseline_snapshots:
            return False
        extra_pids = [p for p in UNIFIED_PIDS if p not in self.trained_feature_names]
        for pid in extra_pids:
            vals = [float(s[pid]) for s in baseline_snapshots if s.get(pid) is not None]
            if not vals or anomalous_snapshot.get(pid) is None:
                continue
            med = float(np.median(vals))
            std = max(float(np.std(vals)), 0.15)
            z = abs(float(anomalous_snapshot[pid]) - med) / std
            if z >= 5.0:
                return True
        return False

    def explain(
        self,
        anomalous_snapshot: dict[str, Any],
        baseline_snapshots: list[dict[str, Any]],
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        if not baseline_snapshots:
            return []

        if (
            self.trained_explainer is not None
            and self.trained_scaler is not None
            and self.trained_feature_names
            and not self._has_external_pid_outlier(anomalous_snapshot, baseline_snapshots)
        ):
            pids = self.trained_feature_names
            X_raw_base = self._to_matrix(baseline_snapshots, pids)
            medians = np.nanmedian(X_raw_base, axis=0)
            x_anom = self._to_matrix([anomalous_snapshot], pids, medians=medians)[0]
            x_scaled = self.trained_scaler.transform(x_anom.reshape(1, -1))
            shap_vals = self.trained_explainer.shap_values(x_scaled)
            class1_vals = self._extract_class1_shap(shap_vals)

            ranked = []
            for idx, pid in enumerate(pids):
                sv = float(class1_vals[idx])
                val = float(x_anom[idx])
                base_med = float(medians[idx])
                direction = "high" if val > base_med else ("low" if val < base_med else "nominal")
                ranked.append(
                    {
                        "pid": pid,
                        "shap_value": round(sv, 5),
                        "abs_importance": round(abs(sv), 5),
                        "value": round(val, 3),
                        "baseline_median": round(base_med, 3),
                        "direction": direction,
                    }
                )
            ranked.sort(key=lambda item: item["abs_importance"], reverse=True)
            return ranked[:top_k]

        X_raw_base = self._to_matrix(baseline_snapshots, UNIFIED_PIDS)
        medians = np.nanmedian(X_raw_base, axis=0)
        X_base = self._to_matrix(baseline_snapshots, UNIFIED_PIDS, medians=medians)
        x_anom = self._to_matrix([anomalous_snapshot], UNIFIED_PIDS, medians=medians)[0]

        rng = np.random.default_rng(self.random_state)
        feat_scale = np.maximum(np.std(X_base, axis=0), 1e-3)
        n_anom = max(8, len(X_base) // 2)
        noise = rng.normal(0.0, 0.03, size=(n_anom, len(UNIFIED_PIDS))) * feat_scale
        X_anom = np.vstack([x_anom.reshape(1, -1), x_anom.reshape(1, -1) + noise])

        X = np.vstack([X_base, X_anom])
        y = np.concatenate([np.zeros(len(X_base), dtype=int), np.ones(len(X_anom), dtype=int)])

        clf = RandomForestClassifier(
            n_estimators=self.n_estimators,
            max_depth=6,
            random_state=self.random_state,
        )
        clf.fit(X, y)

        explainer = shap.TreeExplainer(clf)
        class1_vals = self._extract_class1_shap(explainer.shap_values(x_anom.reshape(1, -1)))

        ranked = []
        for idx, pid in enumerate(UNIFIED_PIDS):
            sv = float(class1_vals[idx])
            val = float(x_anom[idx])
            base_med = float(medians[idx])
            direction = "high" if val > base_med else ("low" if val < base_med else "nominal")
            ranked.append(
                {
                    "pid": pid,
                    "shap_value": round(sv, 5),
                    "abs_importance": round(abs(sv), 5),
                    "value": round(val, 3),
                    "baseline_median": round(base_med, 3),
                    "direction": direction,
                }
            )

        ranked.sort(key=lambda item: item["abs_importance"], reverse=True)
        return ranked[:top_k]
