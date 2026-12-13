from typing import Any
import numpy as np
import pandas as pd


def compute_regression_metrics(
    y_true: np.ndarray,
    y_pred: np.ndarray,
    is_censored: np.ndarray | None = None,
) -> dict[str, Any]:
    """Compute MAE, RMSE, and MAPE with explicit censoring awareness.

    Note on censored observations:
    For rows where is_censored == 1 (stock-out days), observed units_sold is only a lower bound.
    We evaluate MAE/RMSE against the censoring-adjusted target while also reporting
    censored_underprediction_rate (fraction of stock-out days where pred < observed_lower_bound)
    and censoring_rate.
    """
    y_true = np.asarray(y_true, dtype=float)
    y_pred = np.asarray(y_pred, dtype=float)
    if len(y_true) == 0:
        return {
            "mae": None,
            "rmse": None,
            "mape": None,
            "censoring_rate": 0.0,
            "censored_underprediction_rate": None,
            "n_samples": 0,
        }

    errors = y_pred - y_true
    mae = float(np.mean(np.abs(errors)))
    rmse = float(np.sqrt(np.mean(errors ** 2)))

    nonzero_mask = y_true > 0
    if np.any(nonzero_mask):
        mape = float(np.mean(np.abs(errors[nonzero_mask] / y_true[nonzero_mask])) * 100.0)
    else:
        mape = None

    censoring_rate = 0.0
    censored_under = None
    if is_censored is not None and len(is_censored) == len(y_true):
        c_mask = np.asarray(is_censored, dtype=int) == 1
        censoring_rate = float(np.mean(c_mask))
        if np.any(c_mask):
            censored_under = float(np.mean(y_pred[c_mask] < y_true[c_mask]))

    return {
        "mae": round(mae, 3),
        "rmse": round(rmse, 3),
        "mape": round(mape, 2) if mape is not None else None,
        "censoring_rate": round(censoring_rate, 4),
        "censored_underprediction_rate": round(censored_under, 4) if censored_under is not None else None,
        "n_samples": int(len(y_true)),
    }


def evaluate_by_item(
    test_df: pd.DataFrame,
    y_pred: np.ndarray,
    target_col: str = "unconstrained_demand",
) -> list[dict[str, Any]]:
    """Calculate forecast error metrics grouped by food item."""
    if test_df.empty:
        return []
    work = test_df.copy()
    work["_pred"] = y_pred
    results: list[dict[str, Any]] = []
    for item_id, grp in work.groupby("item_id"):
        m = compute_regression_metrics(
            grp[target_col].values,
            grp["_pred"].values,
            grp["is_censored"].values if "is_censored" in grp.columns else None,
        )
        m["item_id"] = str(item_id)
        results.append(m)
    return results
