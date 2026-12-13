import math
import uuid
from typing import Any
import numpy as np
import pandas as pd

REQUIRED_SALES_COLUMNS = [
    "service_date",
    "meal_slot",
    "item_id",
    "units_prepared",
    "units_sold",
    "leftover_units",
    "price_band",
    "event_flag",
    "day_type",
]

VALID_MEAL_SLOTS = {"breakfast", "lunch", "snacks", "dinner"}
VALID_PRICE_BANDS = {"budget", "standard", "premium"}
VALID_DAY_TYPES = {"weekday", "weekend", "holiday", "exam", "event", "closure"}
VALID_WEATHER = {"sunny", "cloudy", "rainy", "hot", "cold"}
VALID_DATA_SOURCES = {"manual_approved", "synthetic_labelled", "spot_count_observed"}


def _norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _norm_pdf(z: float) -> float:
    return math.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)


def validate_sales_record(record: dict[str, Any]) -> dict[str, Any]:
    """Validate a single daily sales record without mutating the raw input.

    Validation rule from specification:
    - Prepared Quantity = Sold Quantity + Leftover Quantity applies ONLY when
      no other disposal is documented (other_disposal_units == 0).
    - When other_disposal_units > 0, validates against Sold + Leftover + Other Disposal.
    """
    errors: list[str] = []
    warnings: list[str] = []

    for col in REQUIRED_SALES_COLUMNS:
        val = record.get(col)
        if val is None or (isinstance(val, str) and val.strip() == ""):
            errors.append(f"Missing required field: {col}")

    meal_slot = str(record.get("meal_slot", "")).strip().lower()
    if meal_slot and meal_slot not in VALID_MEAL_SLOTS:
        errors.append(f"Invalid meal_slot '{meal_slot}'. Must be one of {sorted(VALID_MEAL_SLOTS)}.")

    price_band = str(record.get("price_band", "standard")).strip().lower()
    if price_band not in VALID_PRICE_BANDS:
        errors.append(f"Invalid price_band '{price_band}'.")

    day_type = str(record.get("day_type", "weekday")).strip().lower()
    if day_type not in VALID_DAY_TYPES:
        errors.append(f"Invalid day_type '{day_type}'.")

    try:
        prepared = int(record.get("units_prepared", 0))
        sold = int(record.get("units_sold", 0))
        leftover = int(record.get("leftover_units", 0))
        other_disposal = int(record.get("other_disposal_units", 0) or 0)
    except (TypeError, ValueError):
        errors.append("Quantities (prepared, sold, leftover, other_disposal) must be integers.")
        return {"is_valid": False, "validation_status": "invalid", "errors": errors, "warnings": warnings}

    if prepared < 0 or sold < 0 or leftover < 0 or other_disposal < 0:
        errors.append("Quantities cannot be negative.")

    if sold > prepared:
        warnings.append(
            f"Sold quantity ({sold}) exceeds prepared quantity ({prepared}). Please verify raw entry."
        )

    if other_disposal == 0:
        if prepared != sold + leftover:
            warnings.append(
                f"Quantity mismatch (no other disposal documented): "
                f"Prepared ({prepared}) != Sold ({sold}) + Leftover ({leftover}) = {sold + leftover}."
            )
    else:
        total_accounted = sold + leftover + other_disposal
        if prepared != total_accounted:
            warnings.append(
                f"Quantity mismatch with documented disposal ({other_disposal}): "
                f"Prepared ({prepared}) != Sold ({sold}) + Leftover ({leftover}) + Disposal ({other_disposal}) = {total_accounted}."
            )

    if errors:
        status = "invalid"
    elif warnings:
        status = "mismatch_warning"
    else:
        status = "valid"

    return {
        "is_valid": len(errors) == 0,
        "validation_status": status,
        "errors": errors,
        "warnings": warnings,
    }


def validate_and_clean_dataframe(
    df: pd.DataFrame,
    valid_item_ids: set[str],
    z_threshold: float = 3.0,
) -> dict[str, Any]:
    """Validate an uploaded CSV dataset for missing fields, duplicates, balance mismatches, and outliers.

    Never silently discards or overwrites original rows; returns cleaning audit records.
    """
    batch_id = f"batch_{uuid.uuid4().hex[:10]}"
    missing_cols = [c for c in REQUIRED_SALES_COLUMNS if c not in df.columns]
    if missing_cols:
        return {
            "batch_id": batch_id,
            "fatal_error": f"Missing required CSV columns: {', '.join(missing_cols)}",
            "total_rows": len(df),
            "accepted_rows": [],
            "rejected_rows": [],
            "cleaning_logs": [],
            "summary": {
                "missing_values": len(missing_cols),
                "duplicates": 0,
                "quantity_mismatches": 0,
                "outliers": 0,
                "unknown_items": 0,
            },
        }

    work = df.copy()
    cleaning_logs: list[dict[str, Any]] = []
    accepted_rows: list[dict[str, Any]] = []
    rejected_rows: list[dict[str, Any]] = []

    missing_count = 0
    duplicate_count = 0
    mismatch_count = 0
    outlier_count = 0
    unknown_item_count = 0

    seen_keys: set[tuple[str, str, str]] = set()

    # Pre-compute item-level mean/std for outlier detection on numeric sold values
    numeric_sold = pd.to_numeric(work["units_sold"], errors="coerce")
    work["_num_sold"] = numeric_sold
    item_stats: dict[str, tuple[float, float]] = {}
    for item_id, grp in work.groupby("item_id"):
        vals = grp["_num_sold"].dropna()
        if len(vals) >= 4:
            item_stats[str(item_id)] = (float(vals.mean()), float(vals.std(ddof=1) or 1.0))

    for idx, row in work.iterrows():
        raw_dict = {k: (None if pd.isna(v) else v) for k, v in row.drop(labels=["_num_sold"]).to_dict().items()}
        row_ref = f"row_{idx + 2}"

        item_id = str(raw_dict.get("item_id", "")).strip()
        service_date = str(raw_dict.get("service_date", "")).strip()
        meal_slot = str(raw_dict.get("meal_slot", "")).strip().lower()

        if item_id not in valid_item_ids:
            unknown_item_count += 1
            rejected_rows.append({"row_number": idx + 2, "reason": f"Unknown item_id '{item_id}'", "raw": raw_dict})
            cleaning_logs.append(
                {
                    "batch_id": batch_id,
                    "record_ref": row_ref,
                    "issue_type": "unknown_item",
                    "original_data": raw_dict,
                    "corrected_data": None,
                    "action_taken": f"Rejected row: item_id '{item_id}' not found in menu_items.",
                }
            )
            continue

        # Duplicate check on (service_date, meal_slot, item_id)
        key = (service_date, meal_slot, item_id)
        if key in seen_keys:
            duplicate_count += 1
            rejected_rows.append({"row_number": idx + 2, "reason": f"Duplicate record for {key}", "raw": raw_dict})
            cleaning_logs.append(
                {
                    "batch_id": batch_id,
                    "record_ref": row_ref,
                    "issue_type": "duplicate",
                    "original_data": raw_dict,
                    "corrected_data": None,
                    "action_taken": f"Skipped duplicate row for ({service_date}, {meal_slot}, {item_id}).",
                }
            )
            continue
        seen_keys.add(key)

        validation = validate_sales_record(raw_dict)
        if not validation["is_valid"]:
            missing_count += 1
            rejected_rows.append(
                {"row_number": idx + 2, "reason": "; ".join(validation["errors"]), "raw": raw_dict}
            )
            cleaning_logs.append(
                {
                    "batch_id": batch_id,
                    "record_ref": row_ref,
                    "issue_type": "missing_or_invalid_field",
                    "original_data": raw_dict,
                    "corrected_data": None,
                    "action_taken": f"Rejected row: {'; '.join(validation['errors'])}",
                }
            )
            continue

        # Outlier detection
        sold_val = int(raw_dict["units_sold"])
        if item_id in item_stats:
            mu, sd = item_stats[item_id]
            if sd > 0 and abs(sold_val - mu) / sd > z_threshold:
                outlier_count += 1
                cleaning_logs.append(
                    {
                        "batch_id": batch_id,
                        "record_ref": row_ref,
                        "issue_type": "outlier",
                        "original_data": raw_dict,
                        "corrected_data": raw_dict,
                        "action_taken": (
                            f"Flagged statistical outlier (units_sold={sold_val}, item_mean={mu:.1f}, "
                            f"std={sd:.1f}); preserved raw record without silent mutation."
                        ),
                    }
                )

        if validation["validation_status"] == "mismatch_warning":
            mismatch_count += 1
            cleaning_logs.append(
                {
                    "batch_id": batch_id,
                    "record_ref": row_ref,
                    "issue_type": "quantity_mismatch",
                    "original_data": raw_dict,
                    "corrected_data": None,
                    "action_taken": "; ".join(validation["warnings"]) + " Stored with mismatch_warning flag.",
                }
            )

        data_source = str(raw_dict.get("data_source") or "synthetic_labelled").strip().lower()
        if data_source not in VALID_DATA_SOURCES:
            data_source = "synthetic_labelled"

        weather = str(raw_dict.get("weather_condition") or "sunny").strip().lower()
        if weather not in VALID_WEATHER:
            weather = "sunny"

        prepared = int(raw_dict["units_prepared"])
        leftover = int(raw_dict["leftover_units"])
        stock_out_raw = raw_dict.get("stock_out_indicator")
        if stock_out_raw is None or str(stock_out_raw).strip() == "":
            stock_out = 1 if (prepared > 0 and sold_val >= prepared and leftover == 0) else 0
        else:
            stock_out = 1 if int(stock_out_raw) == 1 else 0

        accepted_rows.append(
            {
                "service_date": service_date,
                "meal_slot": meal_slot,
                "item_id": item_id,
                "units_prepared": prepared,
                "units_sold": sold_val,
                "leftover_units": leftover,
                "other_disposal_units": int(raw_dict.get("other_disposal_units") or 0),
                "price_band": str(raw_dict.get("price_band") or "standard").strip().lower(),
                "event_flag": 1 if int(raw_dict.get("event_flag") or 0) == 1 else 0,
                "day_type": str(raw_dict.get("day_type") or "weekday").strip().lower(),
                "weather_condition": weather,
                "exam_schedule": 1 if int(raw_dict.get("exam_schedule") or 0) == 1 else 0,
                "special_event_name": str(raw_dict.get("special_event_name") or "").strip(),
                "stock_out_indicator": stock_out,
                "data_source": data_source,
                "validation_status": validation["validation_status"],
                "raw_payload": raw_dict,
            }
        )

    return {
        "batch_id": batch_id,
        "fatal_error": None,
        "total_rows": len(work),
        "accepted_rows": accepted_rows,
        "rejected_rows": rejected_rows,
        "cleaning_logs": cleaning_logs,
        "summary": {
            "missing_values": missing_count,
            "duplicates": duplicate_count,
            "quantity_mismatches": mismatch_count,
            "outliers": outlier_count,
            "unknown_items": unknown_item_count,
        },
    }


def prepare_training_dataframe(
    sales_rows: list[dict[str, Any]],
    menu_map: dict[str, dict[str, Any]],
) -> pd.DataFrame:
    """Transform historical daily_sales rows into a chronologically ordered DataFrame
    with explicit stock-out censoring detection and unconstrained demand adjustment.

    Censoring approach & limitations:
    - Any row with stock_out_indicator == 1 or (units_sold >= units_prepared and leftover_units == 0)
      is marked as right-censored: observed units_sold is treated strictly as a lower bound.
    - Unconstrained demand is imputed via truncated-normal conditional expectation
      E[D | D >= units_sold] using uncensored dispersion for the item (or a conservative
      dispersion fallback when all observations for an item are censored).
    - Limitation: When an item sells out on every historical day, true upper-tail demand
      cannot be uniquely identified from sales alone; spot counts or controlled buffer tests
      should validate the imputed uplift.
    """
    if not sales_rows:
        return pd.DataFrame()

    df = pd.DataFrame(sales_rows).copy()
    df["service_date_dt"] = pd.to_datetime(df["service_date"], errors="coerce")
    df = df.dropna(subset=["service_date_dt"]).copy()
    slot_order = {"breakfast": 0, "lunch": 1, "snacks": 2, "dinner": 3}
    df["_slot_rank"] = df["meal_slot"].map(slot_order).fillna(1)
    df = df.sort_values(["service_date_dt", "_slot_rank", "item_id"]).reset_index(drop=True)

    # Identify right-censored stock-out observations
    df["is_censored"] = (
        (df["stock_out_indicator"].fillna(0).astype(int) == 1)
        | (
            (df["units_prepared"].astype(int) > 0)
            & (df["units_sold"].astype(int) >= df["units_prepared"].astype(int))
            & (df["leftover_units"].astype(int) == 0)
        )
    ).astype(int)

    df["observed_lower_bound"] = df["units_sold"].astype(float)

    # Estimate uncensored mean and std per item for truncated-normal expectation
    uncensored_stats: dict[str, tuple[float, float]] = {}
    for item_id, grp in df.groupby("item_id"):
        unc = grp[grp["is_censored"] == 0]["units_sold"].astype(float)
        all_sold = grp["units_sold"].astype(float)
        base_mean = float(unc.mean()) if len(unc) >= 1 else float(all_sold.mean())
        if len(unc) >= 3 and float(unc.std(ddof=1)) > 0.5:
            base_std = float(unc.std(ddof=1))
        else:
            base_std = max(3.0, 0.18 * max(base_mean, 1.0))
        uncensored_stats[str(item_id)] = (base_mean, base_std)

    adjusted_demands: list[float] = []
    for _, row in df.iterrows():
        sold = float(row["units_sold"])
        if int(row["is_censored"]) == 0 or str(row["day_type"]) == "closure":
            adjusted_demands.append(sold)
            continue

        item_id = str(row["item_id"])
        mu, sigma = uncensored_stats.get(item_id, (sold, max(3.0, 0.18 * max(sold, 1.0))))
        z = (sold - mu) / max(sigma, 1e-6)
        surv = max(1.0 - _norm_cdf(z), 1e-4)
        mills = _norm_pdf(z) / surv
        trunc_exp = mu + sigma * mills

        # Ensure strictly above censored lower bound when stock-out occurred
        min_uplift = sold + max(1.0, 0.12 * sold)
        max_cap = max(sold * 1.60, sold + 2.5 * sigma)
        imputed = min(max(trunc_exp, min_uplift), max_cap)
        adjusted_demands.append(round(float(imputed), 2))

    df["unconstrained_demand"] = adjusted_demands

    # Enrich with menu metadata
    df["selling_price"] = df["item_id"].map(lambda x: float(menu_map.get(x, {}).get("selling_price", 30.0)))
    df["unit_prep_cost"] = df["item_id"].map(lambda x: float(menu_map.get(x, {}).get("unit_prep_cost", 15.0)))
    df["shelf_life_hours"] = df["item_id"].map(lambda x: float(menu_map.get(x, {}).get("shelf_life_hours", 6.0)))
    df["perishability_level"] = df["item_id"].map(lambda x: str(menu_map.get(x, {}).get("perishability_level", "medium")))
    return df
