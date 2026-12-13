import json
import sqlite3
from typing import Any
import numpy as np
import pandas as pd

from database import utc_now_iso
from models.database_models import fetch_effective_cost_assumption, fetch_menu_items
from models.forecasting_model import TrainedForecastBundle
from services.data_preprocessing import prepare_training_dataframe
from services.feature_engineering import FEATURE_COLUMNS, build_future_feature_row
from services.recommendation_engine import recommend_preparation_quantities
from services.train_model import train_and_evaluate_models


def _resolve_events_for_date(
    conn: sqlite3.Connection,
    forecast_date: str,
    meal_slot: str,
) -> dict[str, Any]:
    """Query active events matching forecast_date and meal_slot."""
    rows = conn.execute(
        """
        SELECT * FROM events
        WHERE event_date = ? AND status = 'active'
          AND (meal_slot = 'all' OR meal_slot = ?)
        """,
        (forecast_date, meal_slot),
    ).fetchall()

    is_closure = False
    is_exam = False
    is_holiday = False
    event_flag = 0
    multiplier = 1.0
    event_names: list[str] = []

    for r in rows:
        etype = str(r["event_type"]).lower()
        event_names.append(f"{r['event_name']} ({etype})")
        if etype == "canteen_closure":
            is_closure = True
            multiplier = 0.0
        elif etype == "holiday":
            is_holiday = True
            multiplier = min(multiplier, float(r["expected_attendance_multiplier"] or 0.35))
            event_flag = 1
        elif etype == "exam":
            is_exam = True
            event_flag = 1
            multiplier *= float(r["expected_attendance_multiplier"] or 0.92)
        else:
            event_flag = 1
            multiplier *= float(r["expected_attendance_multiplier"] or 1.20)

    if is_closure:
        day_type = "closure"
        multiplier = 0.0
    elif is_holiday:
        day_type = "holiday"
    elif is_exam:
        day_type = "exam"
    elif event_flag == 1:
        day_type = "event"
    else:
        dow = pd.to_datetime(forecast_date).day_of_week
        day_type = "weekend" if dow >= 5 else "weekday"

    return {
        "is_closure": is_closure,
        "exam_schedule": 1 if is_exam else 0,
        "event_flag": event_flag,
        "day_type": day_type,
        "attendance_multiplier": float(np.clip(multiplier, 0.0, 2.5)),
        "event_names": event_names,
    }


def generate_forecasts_for_date(
    conn: sqlite3.Connection,
    saved_models_dir: str,
    forecast_date: str,
    meal_slots: list[str] | None = None,
    weather_condition: str = "sunny",
    model_choice: str | None = None,
    shortage_penalty_override: float | None = None,
    waste_cost_multiplier_override: float | None = None,
    perishability_factor_override: float | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Generate demand forecasts and 3-policy preparation recommendations for a date."""
    slots = meal_slots or ["breakfast", "lunch", "snacks"]
    menu_items = fetch_menu_items(conn, only_available=False)
    if not menu_items:
        return {"forecast_date": forecast_date, "forecasts": [], "model_version": None, "warning": "No menu items configured."}

    bundle = TrainedForecastBundle.load(saved_models_dir)
    if bundle is None:
        train_and_evaluate_models(conn, saved_models_dir)
        bundle = TrainedForecastBundle.load(saved_models_dir)

    sales_rows = [dict(r) for r in conn.execute("SELECT * FROM daily_sales").fetchall()]
    menu_map = {m["item_id"]: m for m in menu_items}
    history_df = prepare_training_dataframe(sales_rows, menu_map)

    selected_model = model_choice or (bundle.best_model_name if bundle else "seasonal_baseline")
    if selected_model not in {"moving_average", "seasonal_baseline", "linear_regression", "random_forest"}:
        selected_model = bundle.best_model_name if bundle else "seasonal_baseline"

    # Determine which items appeared in historical sales per slot (or all items if no history)
    item_slot_pairs_seen: set[tuple[str, str]] = set()
    if not history_df.empty:
        for _, r in history_df[["item_id", "meal_slot"]].drop_duplicates().iterrows():
            item_slot_pairs_seen.add((str(r["item_id"]), str(r["meal_slot"])))

    now = utc_now_iso()
    results: list[dict[str, Any]] = []

    if persist:
        placeholders = ",".join("?" for _ in slots)
        conn.execute(
            f"DELETE FROM forecasts WHERE forecast_date = ? AND meal_slot IN ({placeholders})",
            [forecast_date, *slots],
        )

    for slot in slots:
        ev_ctx = _resolve_events_for_date(conn, forecast_date, slot)
        dow = int(pd.to_datetime(forecast_date).day_of_week)

        for item in menu_items:
            item_id = item["item_id"]
            # If item has history in other slots only and user asked for all slots, focus on seen slots unless it's a new item
            has_any_hist = not history_df.empty and (history_df["item_id"] == item_id).any()
            if has_any_hist and (item_id, slot) not in item_slot_pairs_seen:
                continue

            item_hist = history_df[history_df["item_id"] == item_id] if not history_df.empty else pd.DataFrame()
            censored_count = int(item_hist["is_censored"].sum()) if not item_hist.empty else 0
            censored_adjusted = censored_count > 0

            feat = build_future_feature_row(
                target_date=forecast_date,
                meal_slot=slot,
                item_info=item,
                history_df=history_df,
                day_type=ev_ctx["day_type"],
                weather_condition=weather_condition,
                event_flag=ev_ctx["event_flag"],
                exam_schedule=ev_ctx["exam_schedule"],
                is_closure=1 if ev_ctx["is_closure"] else 0,
                attendance_multiplier=ev_ctx["attendance_multiplier"],
            )

            if ev_ctx["is_closure"] or item["availability_status"] != "available":
                pred = 0.0
            else:
                if selected_model == "moving_average" or bundle is None:
                    raw_pred = (
                        bundle.moving_average_model.predict_one(item_id, slot, 0)
                        if bundle
                        else float(item.get("min_prep_qty") or 20.0)
                    )
                    pred = raw_pred * ev_ctx["attendance_multiplier"]
                elif selected_model == "seasonal_baseline":
                    raw_pred = bundle.seasonal_baseline_model.predict_one(
                        item_id, slot, dow, ev_ctx["event_flag"], 0
                    )
                    # Apply explicit multiplier on top of base non-event when attendance_multiplier != 1.0
                    base_no_ev = bundle.seasonal_baseline_model.predict_one(item_id, slot, dow, 0, 0)
                    pred = (
                        base_no_ev * ev_ctx["attendance_multiplier"]
                        if ev_ctx["event_names"]
                        else raw_pred
                    )
                elif selected_model == "linear_regression" and bundle.linear_regression_model is not None:
                    X_row = np.array([[feat[c] for c in FEATURE_COLUMNS]], dtype=float)
                    raw_pred = float(max(0.0, bundle.linear_regression_model.predict(X_row)[0]))
                    pred = raw_pred * (
                        ev_ctx["attendance_multiplier"] if ev_ctx["attendance_multiplier"] != 1.0 else 1.0
                    )
                elif selected_model == "random_forest" and bundle.random_forest_model is not None:
                    X_row = np.array([[feat[c] for c in FEATURE_COLUMNS]], dtype=float)
                    raw_pred = float(max(0.0, bundle.random_forest_model.predict(X_row)[0]))
                    pred = raw_pred * (
                        ev_ctx["attendance_multiplier"] if ev_ctx["attendance_multiplier"] != 1.0 else 1.0
                    )
                else:
                    pred = float(feat["rolling_mean_7"]) * ev_ctx["attendance_multiplier"]

                # Ensure censored stock-out items never predict below their censored observed floor on normal days
                if censored_adjusted and not ev_ctx["is_closure"] and not item_hist.empty:
                    max_censored_obs = float(
                        item_hist[item_hist["is_censored"] == 1]["observed_lower_bound"].mean()
                    )
                    if ev_ctx["attendance_multiplier"] >= 0.95 and pred <= max_censored_obs:
                        pred = max_censored_obs * 1.12 * ev_ctx["attendance_multiplier"]

            pred = round(max(0.0, float(pred)), 2)
            sigma = (
                bundle.item_residual_stds.get(item_id, bundle.global_residual_std)
                if bundle
                else max(3.0, 0.18 * max(pred, 1.0))
            )
            if ev_ctx["is_closure"]:
                lower_b, upper_b = 0.0, 0.0
            else:
                lower_b = round(max(0.0, pred - 1.645 * sigma), 2)
                upper_b = round(pred + 1.645 * sigma, 2)

            cost_row = fetch_effective_cost_assumption(conn, item_id)
            shortage_pen = (
                float(shortage_penalty_override)
                if shortage_penalty_override is not None
                else float(cost_row["shortage_penalty_per_unit"])
            )
            waste_mult = (
                float(waste_cost_multiplier_override)
                if waste_cost_multiplier_override is not None
                else float(cost_row["waste_cost_multiplier"])
            )
            perish_factor = (
                float(perishability_factor_override)
                if perishability_factor_override is not None
                else float(cost_row["perishability_holding_factor"])
            )

            rec = recommend_preparation_quantities(
                predicted_demand=pred,
                uncertainty_std=sigma,
                item_info=item,
                shortage_penalty=shortage_pen,
                waste_cost_multiplier=waste_mult,
                perishability_holding_factor=perish_factor,
                is_closure_day=ev_ctx["is_closure"],
                active_events=ev_ctx["event_names"],
                censored_adjusted=censored_adjusted,
            )

            explanation_payload = {
                "explanations": rec["explanations"],
                "critical_fractile": rec["critical_fractile"],
                "uncertainty_std": round(sigma, 2),
                "shortage_penalty": round(shortage_pen, 2),
                "active_events": ev_ctx["event_names"],
                "attendance_multiplier": ev_ctx["attendance_multiplier"],
                "censored_observations_count": censored_count,
                "capped_by_safety": rec["capped_by_safety"],
                "model_status": bundle.status if bundle else "fallback",
                "limitations": bundle.limitations_note if bundle else "",
            }

            forecast_id = None
            if persist:
                cur = conn.execute(
                    """
                    INSERT INTO forecasts
                        (forecast_date, meal_slot, item_id, model_version, model_name,
                         predicted_demand, lower_bound, upper_bound, confidence_level,
                         censored_adjusted, recommended_conservative, recommended_balanced,
                         recommended_availability, explanation_json, is_closure_day, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.90, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        forecast_date,
                        slot,
                        item_id,
                        bundle.model_version if bundle else "fallback",
                        selected_model,
                        pred,
                        lower_b,
                        upper_b,
                        1 if censored_adjusted else 0,
                        rec["conservative"],
                        rec["balanced"],
                        rec["availability"],
                        json.dumps(explanation_payload),
                        1 if ev_ctx["is_closure"] else 0,
                        now,
                    ),
                )
                forecast_id = cur.lastrowid

            results.append(
                {
                    "id": forecast_id,
                    "forecast_date": forecast_date,
                    "meal_slot": slot,
                    "item_id": item_id,
                    "item_name": item["item_name"],
                    "category": item["category"],
                    "selling_price": item["selling_price"],
                    "unit_prep_cost": item["unit_prep_cost"],
                    "shelf_life_hours": item["shelf_life_hours"],
                    "perishability_level": item["perishability_level"],
                    "min_prep_qty": item["min_prep_qty"],
                    "max_safe_prep_qty": item["max_safe_prep_qty"],
                    "model_version": bundle.model_version if bundle else "fallback",
                    "model_name": selected_model,
                    "predicted_demand": pred,
                    "lower_bound": lower_b,
                    "upper_bound": upper_b,
                    "uncertainty_std": round(sigma, 2),
                    "censored_adjusted": censored_adjusted,
                    "recommended_conservative": rec["conservative"],
                    "recommended_balanced": rec["balanced"],
                    "recommended_availability": rec["availability"],
                    "shortage_penalty": shortage_pen,
                    "is_closure_day": ev_ctx["is_closure"],
                    "active_events": ev_ctx["event_names"],
                    "explanation": explanation_payload,
                }
            )

    if persist:
        conn.commit()

    return {
        "forecast_date": forecast_date,
        "model_version": bundle.model_version if bundle else "fallback",
        "model_name": selected_model,
        "model_status": bundle.status if bundle else "fallback",
        "limitations_note": bundle.limitations_note if bundle else "",
        "forecasts": results,
    }
