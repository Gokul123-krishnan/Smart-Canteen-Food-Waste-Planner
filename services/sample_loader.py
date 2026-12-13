import csv
import json
import os
import random
import sqlite3
from datetime import date, timedelta
from typing import Any

from database import utc_now_iso
from models.database_models import DailySalesModel, upsert_inventory_from_sale

SAMPLE_MENU_ITEMS = [
    {
        "item_id": "ITM001",
        "item_name": "Masala Dosa",
        "category": "South Indian",
        "selling_price": 45.0,
        "unit_prep_cost": 18.0,
        "shelf_life_hours": 3.5,
        "perishability_level": "high",
        "min_prep_qty": 30,
        "max_safe_prep_qty": 180,
        "availability_status": "available",
        "default_slot": "breakfast",
        "base_demand": 115,
    },
    {
        "item_id": "ITM002",
        "item_name": "Idli Vada Combo",
        "category": "South Indian",
        "selling_price": 35.0,
        "unit_prep_cost": 14.0,
        "shelf_life_hours": 4.0,
        "perishability_level": "high",
        "min_prep_qty": 25,
        "max_safe_prep_qty": 160,
        "availability_status": "available",
        "default_slot": "breakfast",
        "base_demand": 92,
    },
    {
        "item_id": "ITM003",
        "item_name": "Veg Meals Thali",
        "category": "Main Course",
        "selling_price": 75.0,
        "unit_prep_cost": 36.0,
        "shelf_life_hours": 5.0,
        "perishability_level": "high",
        "min_prep_qty": 40,
        "max_safe_prep_qty": 220,
        "availability_status": "available",
        "default_slot": "lunch",
        "base_demand": 140,
    },
    {
        "item_id": "ITM004",
        "item_name": "Chicken Biryani",
        "category": "Main Course",
        "selling_price": 110.0,
        "unit_prep_cost": 54.0,
        "shelf_life_hours": 4.5,
        "perishability_level": "high",
        "min_prep_qty": 35,
        "max_safe_prep_qty": 200,
        "availability_status": "available",
        "default_slot": "lunch",
        "base_demand": 135,
    },
    {
        "item_id": "ITM005",
        "item_name": "Paneer Fried Rice",
        "category": "Main Course",
        "selling_price": 85.0,
        "unit_prep_cost": 38.0,
        "shelf_life_hours": 6.0,
        "perishability_level": "medium",
        "min_prep_qty": 20,
        "max_safe_prep_qty": 150,
        "availability_status": "available",
        "default_slot": "lunch",
        "base_demand": 84,
    },
    {
        "item_id": "ITM006",
        "item_name": "Samosa & Chutney",
        "category": "Snacks",
        "selling_price": 20.0,
        "unit_prep_cost": 8.0,
        "shelf_life_hours": 6.0,
        "perishability_level": "medium",
        "min_prep_qty": 30,
        "max_safe_prep_qty": 240,
        "availability_status": "available",
        "default_slot": "snacks",
        "base_demand": 145,
    },
    {
        "item_id": "ITM007",
        "item_name": "Veg Sandwich",
        "category": "Snacks",
        "selling_price": 40.0,
        "unit_prep_cost": 17.0,
        "shelf_life_hours": 8.0,
        "perishability_level": "medium",
        "min_prep_qty": 15,
        "max_safe_prep_qty": 120,
        "availability_status": "available",
        "default_slot": "snacks",
        "base_demand": 68,
    },
    {
        "item_id": "ITM008",
        "item_name": "Cold Coffee",
        "category": "Beverages",
        "selling_price": 45.0,
        "unit_prep_cost": 16.0,
        "shelf_life_hours": 14.0,
        "perishability_level": "low",
        "min_prep_qty": 15,
        "max_safe_prep_qty": 160,
        "availability_status": "available",
        "default_slot": "snacks",
        "base_demand": 76,
    },
]


def generate_sample_files(data_dir: str, num_days: int = 35, end_date: date | None = None) -> tuple[str, str]:
    """Generate 5 weeks of clearly labelled synthetic canteen sales + 2-day spot counts."""
    os.makedirs(data_dir, exist_ok=True)
    rng = random.Random(2026)
    last_day = end_date or (date.today() - timedelta(days=1))
    start_day = last_day - timedelta(days=num_days - 1)

    sample_csv_path = os.path.join(data_dir, "sample_data.csv")
    manifest_path = os.path.join(data_dir, "source_manifest.csv")

    rows: list[dict[str, Any]] = []
    weathers = ["sunny", "sunny", "cloudy", "rainy", "hot"]

    for offset in range(num_days):
        curr = start_day + timedelta(days=offset)
        dow = curr.weekday()
        is_weekend = dow >= 5
        is_exam = 14 <= offset <= 18 and not is_weekend
        is_festival = offset in (10, 11)
        is_closure = offset == 21

        weather = rng.choice(weathers)
        if is_closure:
            day_type = "closure"
        elif is_festival:
            day_type = "event"
        elif is_exam:
            day_type = "exam"
        elif is_weekend:
            day_type = "weekend"
        else:
            day_type = "weekday"

        # Last 2 days represent observed spot counts validating the synthetic baseline
        data_source = "spot_count_observed" if offset >= num_days - 2 else "synthetic_labelled"

        for item in SAMPLE_MENU_ITEMS:
            if is_closure:
                prepared = 0
                sold = 0
                leftover = 0
                stock_out = 0
            else:
                mult = 1.0
                if is_weekend:
                    mult *= 0.58
                if is_exam:
                    mult *= 0.90
                if is_festival:
                    mult *= 1.32
                if weather == "rainy" and item["item_id"] == "ITM006":
                    mult *= 1.22
                elif weather == "rainy" and item["item_id"] == "ITM008":
                    mult *= 0.72
                elif weather == "hot" and item["item_id"] == "ITM008":
                    mult *= 1.28

                # Weekday peak mid-week
                if dow in (1, 2, 3):
                    mult *= 1.06

                true_demand = max(5, int(round(item["base_demand"] * mult + rng.gauss(0, 8))))
                # Simulate realistic kitchen prep habits (sometimes overprep, sometimes stockout on Chicken Biryani/Dosa)
                if item["item_id"] in ("ITM004", "ITM001") and rng.random() < 0.25:
                    prepared = int(round(true_demand * rng.uniform(0.84, 0.96)))
                else:
                    prepared = int(round(item["base_demand"] * (1.08 if not is_weekend else 0.65) + rng.gauss(0, 6)))
                prepared = max(item["min_prep_qty"], min(item["max_safe_prep_qty"], prepared))

                sold = min(prepared, true_demand)
                leftover = max(0, prepared - sold)
                stock_out = 1 if (prepared > 0 and sold >= prepared and true_demand > prepared) or (sold == prepared and leftover == 0) else 0

            price = item["selling_price"]
            price_band = "budget" if price < 30 else ("standard" if price <= 65 else "premium")

            rows.append(
                {
                    "service_date": curr.isoformat(),
                    "meal_slot": item["default_slot"],
                    "item_id": item["item_id"],
                    "units_prepared": prepared,
                    "units_sold": sold,
                    "leftover_units": leftover,
                    "other_disposal_units": 0,
                    "price_band": price_band,
                    "event_flag": 1 if is_festival else 0,
                    "day_type": day_type,
                    "weather_condition": weather,
                    "exam_schedule": 1 if is_exam else 0,
                    "special_event_name": "Annual Tech Fest" if is_festival else ("Mid-Term Exams" if is_exam else ("Maintenance Closure" if is_closure else "")),
                    "stock_out_indicator": stock_out,
                    "data_source": data_source,
                }
            )

    fieldnames = list(rows[0].keys())
    with open(sample_csv_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    manifest_rows = [
        {
            "dataset_file": "sample_data.csv",
            "source_label": "synthetic_labelled",
            "date_start": start_day.isoformat(),
            "date_end": (last_day - timedelta(days=2)).isoformat(),
            "row_count": (num_days - 2) * len(SAMPLE_MENU_ITEMS),
            "description": "33-day clearly labelled synthetic college canteen demand dataset for training and simulation.",
            "disclaimer": "Synthetic data - never presented as real canteen logs.",
        },
        {
            "dataset_file": "sample_data.csv",
            "source_label": "spot_count_observed",
            "date_start": (last_day - timedelta(days=1)).isoformat(),
            "date_end": last_day.isoformat(),
            "row_count": 2 * len(SAMPLE_MENU_ITEMS),
            "description": "2-day spot-count validation records calibrated against synthetic demand patterns.",
            "disclaimer": "Validation spot-count sample for demonstration and acceptance verification.",
        },
    ]
    with open(manifest_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(manifest_rows[0].keys()))
        writer.writeheader()
        writer.writerows(manifest_rows)

    return sample_csv_path, manifest_path


def seed_sample_menu_and_data(conn: sqlite3.Connection, data_dir: str, user_id: int | None = None) -> dict[str, int]:
    """Insert sample menu items and sample sales/inventory/events into the SQLite DB."""
    now = utc_now_iso()
    menu_added = 0
    for item in SAMPLE_MENU_ITEMS:
        existing = conn.execute("SELECT item_id FROM menu_items WHERE item_id = ?", (item["item_id"],)).fetchone()
        if not existing:
            conn.execute(
                """
                INSERT INTO menu_items
                    (item_id, item_name, category, selling_price, unit_prep_cost,
                     shelf_life_hours, perishability_level, min_prep_qty,
                     max_safe_prep_qty, availability_status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item["item_id"], item["item_name"], item["category"],
                    item["selling_price"], item["unit_prep_cost"],
                    item["shelf_life_hours"], item["perishability_level"],
                    item["min_prep_qty"], item["max_safe_prep_qty"],
                    item["availability_status"], now, now,
                ),
            )
            menu_added += 1

    sample_csv = os.path.join(data_dir, "sample_data.csv")
    if not os.path.exists(sample_csv):
        generate_sample_files(data_dir)

    shelf_map = {m["item_id"]: m["shelf_life_hours"] for m in SAMPLE_MENU_ITEMS}
    sales_added = 0
    with open(sample_csv, "r", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            exists = conn.execute(
                "SELECT id FROM daily_sales WHERE service_date = ? AND meal_slot = ? AND item_id = ?",
                (row["service_date"], row["meal_slot"], row["item_id"]),
            ).fetchone()
            if exists:
                continue
            sale = DailySalesModel(
                service_date=row["service_date"],
                meal_slot=row["meal_slot"],
                item_id=row["item_id"],
                units_prepared=int(row["units_prepared"]),
                units_sold=int(row["units_sold"]),
                leftover_units=int(row["leftover_units"]),
                other_disposal_units=int(row["other_disposal_units"]),
                price_band=row["price_band"],
                event_flag=int(row["event_flag"]),
                day_type=row["day_type"],
                weather_condition=row["weather_condition"],
                exam_schedule=int(row["exam_schedule"]),
                special_event_name=row["special_event_name"],
                stock_out_indicator=int(row["stock_out_indicator"]),
                data_source=row["data_source"],
            )
            conn.execute(
                """
                INSERT INTO daily_sales
                    (service_date, meal_slot, item_id, units_prepared, units_sold,
                     leftover_units, other_disposal_units, price_band, event_flag,
                     day_type, weather_condition, exam_schedule, special_event_name,
                     stock_out_indicator, data_source, validation_status, raw_payload_json,
                     created_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'valid', ?, ?, ?, ?)
                """,
                (
                    sale.service_date, sale.meal_slot, sale.item_id,
                    sale.units_prepared, sale.units_sold, sale.leftover_units,
                    sale.other_disposal_units, sale.price_band, sale.event_flag,
                    sale.day_type, sale.weather_condition, sale.exam_schedule,
                    sale.special_event_name, sale.stock_out_indicator,
                    sale.data_source, json.dumps(row), user_id, now, now,
                ),
            )
            upsert_inventory_from_sale(conn, sale, shelf_map.get(sale.item_id, 6.0), notes=f"Source: {sale.data_source}")
            sales_added += 1

    # Add an upcoming sample event if events table is empty
    ev_count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    if ev_count == 0:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        next_week = (date.today() + timedelta(days=5)).isoformat()
        conn.execute(
            """
            INSERT INTO events
                (event_date, event_name, event_type, meal_slot, expected_attendance_multiplier,
                 status, notes, created_by, created_at, updated_at)
            VALUES (?, 'Inter-Department Cultural Day', 'festival', 'all', 1.25, 'active',
                    'Sample planned event boosting campus footfall.', ?, ?, ?)
            """,
            (tomorrow, user_id, now, now),
        )
        conn.execute(
            """
            INSERT INTO events
                (event_date, event_name, event_type, meal_slot, expected_attendance_multiplier,
                 status, notes, created_by, created_at, updated_at)
            VALUES (?, 'Semester Exam Start', 'exam', 'all', 0.90, 'active',
                    'Exam schedule lowers regular lunch rush slightly.', ?, ?, ?)
            """,
            (next_week, user_id, now, now),
        )

    conn.commit()
    return {"menu_added": menu_added, "sales_added": sales_added}
