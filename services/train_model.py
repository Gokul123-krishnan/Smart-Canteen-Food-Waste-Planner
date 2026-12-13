import json
import sqlite3
from datetime import datetime, timezone
from typing import Any
import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression
from sklearn.ensemble import RandomForestRegressor
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from database import utc_now_iso
from models.forecasting_model import TrainedForecastBundle
from services.baseline_model import MovingAverageBaseline, SeasonalRollingBaseline
from services.data_preprocessing import prepare_training_dataframe
from services.evaluation import compute_regression_metrics, evaluate_by_item
from services.feature_engineering import FEATURE_COLUMNS, build_features


def train_and_evaluate_models(
    conn: sqlite3.Connection,
    saved_models_dir: str,
    run_by: int | None = None,
    preferred_model: str | None = None,
) -> dict[str, Any]:
    """Train baseline and ML demand models using strict chronological splitting.

    Returns training summary, model version, and per-model metrics.
    """
    sales_rows = [dict(r) for r in conn.execute("SELECT * FROM daily_sales").fetchall()]
    menu_rows = [dict(r) for r in conn.execute("SELECT * FROM menu_items").fetchall()]
    menu_map = {r["item_id"]: r for r in menu_rows}

    version = "v_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    now = utc_now_iso()

    if not sales_rows or len(sales_rows) < 6:
        ma = MovingAverageBaseline().fit(pd.DataFrame())
        sb = SeasonalRollingBaseline().fit(pd.DataFrame())
        bundle = TrainedForecastBundle(
            model_version=version,
            best_model_name="moving_average",
            feature_columns=FEATURE_COLUMNS,
            moving_average_model=ma,
            seasonal_baseline_model=sb,
            linear_regression_model=None,
            random_forest_model=None,
            global_residual_std=8.0,
            metrics_summary={},
            status="insufficient_history",
            limitations_note=(
                "Insufficient historical records (< 6 rows). "
                "Using conservative fallback defaults without fabricated accuracy metrics."
            ),
            trained_at=now,
        )
        bundle.save(saved_models_dir)
        conn.execute(
            """
            INSERT INTO experiment_logs
                (experiment_type, model_version, dataset_source, parameters_json,
                 metrics_summary_json, status, notes, run_by, created_at)
            VALUES ('model_training', ?, 'insufficient', '{}', '{}', 'insufficient_history', ?, ?, ?)
            """,
            (version, bundle.limitations_note, run_by, now),
        )
        conn.commit()
        return {
            "model_version": version,
            "status": "insufficient_history",
            "best_model_name": "moving_average",
            "metrics": {},
            "limitations_note": bundle.limitations_note,
        }

    prep_df = prepare_training_dataframe(sales_rows, menu_map)
    feat_df = build_features(prep_df)

    # Identify dataset provenance mix
    sources = sorted(set(feat_df["data_source"].dropna().astype(str).tolist()))
    dataset_source_label = ", ".join(sources) if sources else "unknown"

    unique_dates = sorted(feat_df["service_date"].unique().tolist())
    censoring_rate = float(feat_df["is_censored"].mean()) if len(feat_df) else 0.0

    # Handle limited date span gracefully without fabricating validation metrics
    if len(unique_dates) < 4 or len(feat_df) < 12:
        ma = MovingAverageBaseline().fit(feat_df, target_col="unconstrained_demand")
        sb = SeasonalRollingBaseline().fit(feat_df, target_col="unconstrained_demand")

        lr_pipe = Pipeline([("scaler", StandardScaler()), ("reg", LinearRegression())])
        rf_model = RandomForestRegressor(
            n_estimators=80, max_depth=6, min_samples_leaf=2, random_state=42
        )
        X_all = feat_df[FEATURE_COLUMNS].values
        y_all = feat_df["unconstrained_demand"].values
        lr_pipe.fit(X_all, y_all)
        rf_model.fit(X_all, y_all)

        note = (
            f"Limited chronological span ({len(unique_dates)} dates, {len(feat_df)} rows). "
            "Chronological holdout metrics are omitted rather than fabricated."
        )
        bundle = TrainedForecastBundle(
            model_version=version,
            best_model_name=preferred_model or "seasonal_baseline",
            feature_columns=FEATURE_COLUMNS,
            moving_average_model=ma,
            seasonal_baseline_model=sb,
            linear_regression_model=lr_pipe,
            random_forest_model=rf_model,
            global_residual_std=max(4.0, float(np.std(y_all)) * 0.25 if len(y_all) > 1 else 6.0),
            metrics_summary={},
            status="limited_history",
            limitations_note=note,
            trained_at=now,
        )
        bundle.save(saved_models_dir)
        conn.execute("UPDATE model_metrics SET is_active = 0")
        conn.execute(
            """
            INSERT INTO model_metrics
                (model_version, model_name, eval_scope, item_id, mae, rmse, mape, censoring_rate,
                 train_rows, test_rows, split_start_date, split_end_date, is_active, notes, created_at)
            VALUES (?, ?, 'overall', NULL, NULL, NULL, NULL, ?, ?, 0, ?, ?, 1, ?, ?)
            """,
            (
                version,
                bundle.best_model_name,
                round(censoring_rate, 4),
                len(feat_df),
                unique_dates[0],
                unique_dates[-1],
                note,
                now,
            ),
        )
        conn.execute(
            """
            INSERT INTO experiment_logs
                (experiment_type, model_version, dataset_source, parameters_json,
                 metrics_summary_json, status, notes, run_by, created_at)
            VALUES ('model_training', ?, ?, ?, '{}', 'limited_history', ?, ?, ?)
            """,
            (
                version,
                dataset_source_label,
                json.dumps({"unique_dates": len(unique_dates), "rows": len(feat_df)}),
                note,
                run_by,
                now,
            ),
        )
        conn.commit()
        return {
            "model_version": version,
            "status": "limited_history",
            "best_model_name": bundle.best_model_name,
            "metrics": {},
            "limitations_note": note,
        }

    # Strict chronological split (never random shuffle)
    split_idx = max(2, int(len(unique_dates) * 0.78))
    if split_idx >= len(unique_dates):
        split_idx = len(unique_dates) - 1
    train_dates = set(unique_dates[:split_idx])
    test_dates = set(unique_dates[split_idx:])

    train_df = feat_df[feat_df["service_date"].isin(train_dates)].copy()
    test_df = feat_df[feat_df["service_date"].isin(test_dates)].copy()

    X_train = train_df[FEATURE_COLUMNS].values
    y_train = train_df["unconstrained_demand"].values
    X_test = test_df[FEATURE_COLUMNS].values
    y_test = test_df["unconstrained_demand"].values
    cens_test = test_df["is_censored"].values

    ma_model = MovingAverageBaseline(window=7).fit(train_df, target_col="unconstrained_demand")
    sb_model = SeasonalRollingBaseline().fit(train_df, target_col="unconstrained_demand")

    lr_model = Pipeline([("scaler", StandardScaler()), ("reg", LinearRegression())])
    lr_model.fit(X_train, y_train)

    rf_model = RandomForestRegressor(
        n_estimators=150, max_depth=10, min_samples_leaf=2, random_state=42
    )
    rf_model.fit(X_train, y_train)

    preds_map = {
        "moving_average": np.clip(ma_model.predict(test_df), 0.0, None),
        "seasonal_baseline": np.clip(sb_model.predict(test_df), 0.0, None),
        "linear_regression": np.clip(lr_model.predict(X_test), 0.0, None),
        "random_forest": np.clip(rf_model.predict(X_test), 0.0, None),
    }

    overall_metrics: dict[str, dict[str, Any]] = {}
    per_item_metrics: dict[str, list[dict[str, Any]]] = {}

    for name, y_pred in preds_map.items():
        overall_metrics[name] = compute_regression_metrics(y_test, y_pred, cens_test)
        per_item_metrics[name] = evaluate_by_item(test_df, y_pred, target_col="unconstrained_demand")

    # Select best model by lowest RMSE on chronological holdout
    if preferred_model and preferred_model in overall_metrics:
        best_model_name = preferred_model
    else:
        best_model_name = min(
            overall_metrics.keys(),
            key=lambda k: (
                overall_metrics[k]["rmse"] if overall_metrics[k]["rmse"] is not None else float("inf")
            ),
        )

    best_preds = preds_map[best_model_name]
    residuals = y_test - best_preds
    global_std = max(2.5, float(np.std(residuals, ddof=1)) if len(residuals) > 1 else 6.0)
    item_stds: dict[str, float] = {}
    test_with_res = test_df[["item_id"]].copy()
    test_with_res["res"] = residuals
    for item_id, grp in test_with_res.groupby("item_id"):
        if len(grp) >= 2:
            item_stds[str(item_id)] = max(2.0, float(grp["res"].std(ddof=1)))
        else:
            item_stds[str(item_id)] = global_std

    # Estimate empirical event & exam uplifts from full dataset
    non_closure = feat_df[feat_df["day_type"] != "closure"]
    normal_ev = non_closure[non_closure["event_flag"] == 0]["unconstrained_demand"].mean()
    active_ev = non_closure[non_closure["event_flag"] == 1]["unconstrained_demand"].mean()
    event_uplift = 1.18
    if pd.notna(normal_ev) and pd.notna(active_ev) and normal_ev > 0:
        event_uplift = float(np.clip(active_ev / normal_ev, 0.90, 1.80))

    normal_ex = non_closure[non_closure["exam_schedule"] == 0]["unconstrained_demand"].mean()
    active_ex = non_closure[non_closure["exam_schedule"] == 1]["unconstrained_demand"].mean()
    exam_factor = 0.92
    if pd.notna(normal_ex) and pd.notna(active_ex) and normal_ex > 0:
        exam_factor = float(np.clip(active_ex / normal_ex, 0.70, 1.30))

    # Refit all 4 models on complete history for production forecasting
    ma_full = MovingAverageBaseline(window=7).fit(feat_df, target_col="unconstrained_demand")
    sb_full = SeasonalRollingBaseline().fit(feat_df, target_col="unconstrained_demand")
    X_full = feat_df[FEATURE_COLUMNS].values
    y_full = feat_df["unconstrained_demand"].values
    lr_full = Pipeline([("scaler", StandardScaler()), ("reg", LinearRegression())]).fit(X_full, y_full)
    rf_full = RandomForestRegressor(
        n_estimators=150, max_depth=10, min_samples_leaf=2, random_state=42
    ).fit(X_full, y_full)

    limitations_note = (
        f"Chronological validation: train {min(train_dates)}..{max(train_dates)} ({len(train_df)} rows), "
        f"test {min(test_dates)}..{max(test_dates)} ({len(test_df)} rows). "
        f"Censored stock-out rate: {censoring_rate * 100:.1f}%. "
        "Stock-out sales are treated as lower bounds using truncated-normal expectation; "
        "extreme unrecorded demand spikes remain uncertain."
    )

    bundle = TrainedForecastBundle(
        model_version=version,
        best_model_name=best_model_name,
        feature_columns=FEATURE_COLUMNS,
        moving_average_model=ma_full,
        seasonal_baseline_model=sb_full,
        linear_regression_model=lr_full,
        random_forest_model=rf_full,
        item_residual_stds=item_stds,
        global_residual_std=round(global_std, 3),
        event_uplift_factor=round(event_uplift, 3),
        exam_factor=round(exam_factor, 3),
        metrics_summary=overall_metrics,
        status="ready",
        limitations_note=limitations_note,
        trained_at=now,
    )
    bundle.save(saved_models_dir)

    # Persist metrics to SQLite
    conn.execute("UPDATE model_metrics SET is_active = 0")
    test_start = min(test_dates)
    test_end = max(test_dates)
    for model_name, m in overall_metrics.items():
        is_active = 1 if model_name == best_model_name else 0
        conn.execute(
            """
            INSERT INTO model_metrics
                (model_version, model_name, eval_scope, item_id, mae, rmse, mape, censoring_rate,
                 train_rows, test_rows, split_start_date, split_end_date, is_active, notes, created_at)
            VALUES (?, ?, 'overall', NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version,
                model_name,
                m["mae"],
                m["rmse"],
                m["mape"],
                m["censoring_rate"],
                len(train_df),
                len(test_df),
                test_start,
                test_end,
                is_active,
                limitations_note,
                now,
            ),
        )
        for im in per_item_metrics[model_name]:
            conn.execute(
                """
                INSERT INTO model_metrics
                    (model_version, model_name, eval_scope, item_id, mae, rmse, mape, censoring_rate,
                     train_rows, test_rows, split_start_date, split_end_date, is_active, notes, created_at)
                VALUES (?, ?, 'per_item', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    version,
                    model_name,
                    im["item_id"],
                    im["mae"],
                    im["rmse"],
                    im["mape"],
                    im["censoring_rate"],
                    len(train_df),
                    len(test_df),
                    test_start,
                    test_end,
                    is_active,
                    "",
                    now,
                ),
            )

    conn.execute(
        """
        INSERT INTO experiment_logs
            (experiment_type, model_version, dataset_source, parameters_json,
             metrics_summary_json, status, notes, run_by, created_at)
        VALUES ('model_training', ?, ?, ?, ?, 'ready', ?, ?, ?)
        """,
        (
            version,
            dataset_source_label,
            json.dumps(
                {
                    "train_rows": len(train_df),
                    "test_rows": len(test_df),
                    "split_start": test_start,
                    "split_end": test_end,
                    "best_model": best_model_name,
                }
            ),
            json.dumps(overall_metrics),
            limitations_note,
            run_by,
            now,
        ),
    )
    conn.commit()

    return {
        "model_version": version,
        "status": "ready",
        "best_model_name": best_model_name,
        "metrics": overall_metrics,
        "per_item_metrics": per_item_metrics[best_model_name],
        "censoring_rate": round(censoring_rate, 4),
        "train_rows": len(train_df),
        "test_rows": len(test_df),
        "split_start_date": test_start,
        "split_end_date": test_end,
        "limitations_note": limitations_note,
    }
