import os
from dataclasses import dataclass, field
from typing import Any
import joblib


@dataclass
class TrainedForecastBundle:
    """Versioned forecasting artifact containing all 4 trained models and uncertainty stats."""

    model_version: str
    best_model_name: str
    feature_columns: list[str]
    moving_average_model: Any
    seasonal_baseline_model: Any
    linear_regression_model: Any
    random_forest_model: Any
    item_residual_stds: dict[str, float] = field(default_factory=dict)
    global_residual_std: float = 8.0
    event_uplift_factor: float = 1.18
    exam_factor: float = 0.92
    metrics_summary: dict[str, Any] = field(default_factory=dict)
    status: str = "ready"
    limitations_note: str = ""
    trained_at: str = ""

    def save(self, directory: str) -> str:
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f"{self.model_version}.joblib")
        joblib.dump(self, path)
        latest_path = os.path.join(directory, "latest_model.joblib")
        joblib.dump(self, latest_path)
        return path

    @staticmethod
    def load(directory: str, model_version: str | None = None) -> "TrainedForecastBundle | None":
        if model_version:
            target = os.path.join(directory, f"{model_version}.joblib")
            if os.path.exists(target):
                return joblib.load(target)
        latest = os.path.join(directory, "latest_model.joblib")
        if os.path.exists(latest):
            return joblib.load(latest)
        return None
