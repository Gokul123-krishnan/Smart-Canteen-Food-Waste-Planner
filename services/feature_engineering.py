import math
from typing import Any
import numpy as np
import pandas as pd

MEAL_SLOT_MAP = {"breakfast": 0, "lunch": 1, "snacks": 2, "dinner": 3}
DAY_TYPE_MAP = {"weekday": 0, "weekend": 1, "holiday": 2, "exam": 3, "event": 4, "closure": 5}
WEATHER_MAP = {"sunny": 0, "cloudy": 1, "rainy": 2, "hot": 3, "cold": 4}
PRICE_BAND_MAP = {"budget": 0, "standard": 1, "premium": 2}
PERISHABILITY_MAP = {"low": 0, "medium": 1, "high": 2}

FEATURE_COLUMNS = [
    "day_of_week",
    "is_weekend",
    "month",
    "day_of_month",
    "sin_dow",
    "cos_dow",
    "meal_slot_code",
    "day_type_code",
    "weather_code",
    "price_band_code",
    "perishability_code",
    "event_flag",
    "exam_schedule",
    "is_closure",
    "selling_price",
    "unit_prep_cost",
    "shelf_life_hours",
    "lag_1_demand",
    "lag_7_demand",
    "rolling_mean_7",
    "rolling_std_7",
    "item_popularity_score",
]


def build_features(df: pd.DataFrame) -> pd.DataFrame:
    """Create strictly causal ML features from chronologically sorted preprocessed sales."""
    if df.empty:
        return df.copy()

    work = df.copy()
    work["service_date_dt"] = pd.to_datetime(work["service_date"])
    slot_order = {"breakfast": 0, "lunch": 1, "snacks": 2, "dinner": 3}
    work["_slot_rank"] = work["meal_slot"].map(slot_order).fillna(1)
    work = work.sort_values(["service_date_dt", "_slot_rank", "item_id"]).reset_index(drop=True)

    work["day_of_week"] = work["service_date_dt"].dt.day_of_week
    work["is_weekend"] = (work["day_of_week"] >= 5).astype(int)
    work["month"] = work["service_date_dt"].dt.month
    work["day_of_month"] = work["service_date_dt"].dt.day
    work["sin_dow"] = np.sin(2.0 * np.pi * work["day_of_week"] / 7.0)
    work["cos_dow"] = np.cos(2.0 * np.pi * work["day_of_week"] / 7.0)

    work["meal_slot_code"] = work["meal_slot"].str.lower().map(MEAL_SLOT_MAP).fillna(1).astype(int)
    work["day_type_code"] = work["day_type"].str.lower().map(DAY_TYPE_MAP).fillna(0).astype(int)
    work["weather_code"] = work["weather_condition"].str.lower().map(WEATHER_MAP).fillna(0).astype(int)
    work["price_band_code"] = work["price_band"].str.lower().map(PRICE_BAND_MAP).fillna(1).astype(int)
    work["perishability_code"] = work["perishability_level"].str.lower().map(PERISHABILITY_MAP).fillna(1).astype(int)

    work["event_flag"] = work["event_flag"].fillna(0).astype(int)
    work["exam_schedule"] = work["exam_schedule"].fillna(0).astype(int)
    work["is_closure"] = (work["day_type"].str.lower() == "closure").astype(int)

    target_col = "unconstrained_demand" if "unconstrained_demand" in work.columns else "units_sold"

    # Compute causal lag and rolling statistics per (item_id, meal_slot)
    work["lag_1_demand"] = np.nan
    work["lag_7_demand"] = np.nan
    work["rolling_mean_7"] = np.nan
    work["rolling_std_7"] = np.nan

    global_mean = float(work[target_col].mean()) if len(work) else 20.0

    for (item_id, slot), idx in work.groupby(["item_id", "meal_slot"]).groups.items():
        grp_idx = list(idx)
        series = work.loc[grp_idx, target_col].astype(float)
        shifted = series.shift(1)
        work.loc[grp_idx, "lag_1_demand"] = shifted
        work.loc[grp_idx, "lag_7_demand"] = series.shift(7)
        work.loc[grp_idx, "rolling_mean_7"] = shifted.rolling(window=7, min_periods=1).mean()
        work.loc[grp_idx, "rolling_std_7"] = shifted.rolling(window=7, min_periods=2).std().fillna(0.0)

    # Item-level fallback for first appearance of an item+slot
    item_expanding = (
        work.groupby("item_id")[target_col]
        .transform(lambda s: s.shift(1).expanding(min_periods=1).mean())
    )
    work["rolling_mean_7"] = work["rolling_mean_7"].fillna(item_expanding).fillna(global_mean)
    work["lag_1_demand"] = work["lag_1_demand"].fillna(work["rolling_mean_7"])
    work["lag_7_demand"] = work["lag_7_demand"].fillna(work["rolling_mean_7"])
    work["rolling_std_7"] = work["rolling_std_7"].fillna(0.0)

    # Causal menu popularity score: trailing item demand share relative to daily average
    daily_totals = work.groupby("service_date")[target_col].transform("sum").shift(1)
    work["item_popularity_score"] = np.where(
        daily_totals > 0,
        work["rolling_mean_7"] / np.maximum(daily_totals / max(work["item_id"].nunique(), 1), 1.0),
        1.0,
    )
    work["item_popularity_score"] = work["item_popularity_score"].clip(0.1, 5.0).fillna(1.0)

    return work


def build_future_feature_row(
    target_date: str,
    meal_slot: str,
    item_info: dict[str, Any],
    history_df: pd.DataFrame,
    day_type: str = "weekday",
    weather_condition: str = "sunny",
    event_flag: int = 0,
    exam_schedule: int = 0,
    is_closure: int = 0,
    attendance_multiplier: float = 1.0,
) -> dict[str, float]:
    """Construct a single feature dict for forecasting a future (date, meal_slot, item_id)."""
    dt = pd.to_datetime(target_date)
    dow = int(dt.day_of_week)
    is_weekend = 1 if dow >= 5 else 0
    month = int(dt.month)
    dom = int(dt.day)

    item_id = str(item_info["item_id"])
    target_col = "unconstrained_demand" if "unconstrained_demand" in history_df.columns else "units_sold"

    if history_df.empty or "item_id" not in history_df.columns:
        item_slot_hist = pd.DataFrame()
    else:
        item_slot_hist = history_df[
            (history_df["item_id"] == item_id) & (history_df["meal_slot"] == meal_slot)
        ]
        if item_slot_hist.empty:
            item_slot_hist = history_df[history_df["item_id"] == item_id]

    if item_slot_hist.empty:
        base_mean = float(item_info.get("min_prep_qty") or 20.0)
        lag_1 = base_mean
        lag_7 = base_mean
        roll_mean_7 = base_mean
        roll_std_7 = max(2.0, 0.15 * base_mean)
        pop_score = 1.0
    else:
        vals = item_slot_hist[target_col].astype(float).tolist()
        lag_1 = float(vals[-1])
        lag_7 = float(vals[-7]) if len(vals) >= 7 else float(np.mean(vals))
        recent = vals[-7:]
        roll_mean_7 = float(np.mean(recent))
        roll_std_7 = float(np.std(recent, ddof=1)) if len(recent) >= 2 else max(2.0, 0.15 * roll_mean_7)

        overall_mean = float(history_df[target_col].astype(float).mean() or 1.0)
        pop_score = float(np.clip(roll_mean_7 / max(overall_mean, 1.0), 0.1, 5.0))

    selling_price = float(item_info.get("selling_price", 30.0))
    if selling_price < 25:
        price_band = "budget"
    elif selling_price <= 60:
        price_band = "standard"
    else:
        price_band = "premium"

    return {
        "day_of_week": float(dow),
        "is_weekend": float(is_weekend),
        "month": float(month),
        "day_of_month": float(dom),
        "sin_dow": float(math.sin(2.0 * math.pi * dow / 7.0)),
        "cos_dow": float(math.cos(2.0 * math.pi * dow / 7.0)),
        "meal_slot_code": float(MEAL_SLOT_MAP.get(meal_slot.lower(), 1)),
        "day_type_code": float(DAY_TYPE_MAP.get(day_type.lower(), 0)),
        "weather_code": float(WEATHER_MAP.get(weather_condition.lower(), 0)),
        "price_band_code": float(PRICE_BAND_MAP.get(price_band, 1)),
        "perishability_code": float(PERISHABILITY_MAP.get(str(item_info.get("perishability_level", "medium")).lower(), 1)),
        "event_flag": float(event_flag),
        "exam_schedule": float(exam_schedule),
        "is_closure": float(is_closure),
        "selling_price": selling_price,
        "unit_prep_cost": float(item_info.get("unit_prep_cost", 15.0)),
        "shelf_life_hours": float(item_info.get("shelf_life_hours", 6.0)),
        "lag_1_demand": lag_1,
        "lag_7_demand": lag_7,
        "rolling_mean_7": roll_mean_7,
        "rolling_std_7": roll_std_7,
        "item_popularity_score": pop_score,
        "_attendance_multiplier": float(attendance_multiplier),
    }
