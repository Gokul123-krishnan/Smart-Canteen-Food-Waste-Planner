import json
import sqlite3
from dataclasses import dataclass
from typing import Any
from database import utc_now_iso


@dataclass
class MenuItemModel:
    item_id: str
    item_name: str
    category: str
    selling_price: float
    unit_prep_cost: float
    shelf_life_hours: float
    perishability_level: str
    min_prep_qty: int
    max_safe_prep_qty: int
    availability_status: str = "available"


@dataclass
class DailySalesModel:
    service_date: str
    meal_slot: str
    item_id: str
    units_prepared: int
    units_sold: int
    leftover_units: int
    other_disposal_units: int = 0
    price_band: str = "standard"
    event_flag: int = 0
    day_type: str = "weekday"
    weather_condition: str = "sunny"
    exam_schedule: int = 0
    special_event_name: str = ""
    stock_out_indicator: int = 0
    data_source: str = "manual_approved"


@dataclass
class EventModel:
    event_date: str
    event_name: str
    event_type: str
    meal_slot: str = "all"
    expected_attendance_multiplier: float = 1.0
    status: str = "active"
    notes: str = ""


@dataclass
class CostAssumptionModel:
    item_id: str | None
    shortage_penalty_per_unit: float
    waste_cost_multiplier: float = 1.0
    perishability_holding_factor: float = 1.0
    horizon_days: int = 7


class UserModel:
    """Helper queries for user authentication and role management."""

    @staticmethod
    def get_by_id(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT id, username, full_name, email, role, is_active, created_at, last_login FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()

    @staticmethod
    def get_by_username(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM users WHERE username = ?", (username,)
        ).fetchone()

    @staticmethod
    def count_users(conn: sqlite3.Connection) -> int:
        return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])


def fetch_menu_items(conn: sqlite3.Connection, only_available: bool = False) -> list[dict[str, Any]]:
    """Return menu items ordered by category and name."""
    query = "SELECT * FROM menu_items"
    if only_available:
        query += " WHERE availability_status = 'available'"
    query += " ORDER BY category, item_name"
    rows = conn.execute(query).fetchall()
    return [dict(r) for r in rows]


def fetch_effective_cost_assumption(conn: sqlite3.Connection, item_id: str | None = None) -> dict[str, Any]:
    """Fetch item-specific cost assumption or fall back to global defaults."""
    if item_id:
        row = conn.execute(
            "SELECT * FROM cost_assumptions WHERE item_id = ? ORDER BY id DESC LIMIT 1",
            (item_id,),
        ).fetchone()
        if row:
            return dict(row)
    global_row = conn.execute(
        "SELECT * FROM cost_assumptions WHERE item_id IS NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if global_row:
        return dict(global_row)
    return {
        "item_id": item_id,
        "shortage_penalty_per_unit": 25.0,
        "waste_cost_multiplier": 1.0,
        "perishability_holding_factor": 1.0,
        "horizon_days": 7,
    }


def upsert_inventory_from_sale(
    conn: sqlite3.Connection,
    sale: DailySalesModel,
    shelf_life_hours: float,
    notes: str = "",
) -> None:
    """Create or update the date-wise inventory record corresponding to a daily sale entry."""
    now = utc_now_iso()
    if shelf_life_hours <= 4:
        shelf_status = "expired_disposed" if sale.leftover_units > 0 else "fresh"
    elif shelf_life_hours <= 12:
        shelf_status = "near_expiry" if sale.leftover_units > 0 else "fresh"
    else:
        shelf_status = "fresh"

    closing_stock = max(0, sale.leftover_units - sale.other_disposal_units)
    existing = conn.execute(
        """
        SELECT id FROM inventory_records
        WHERE record_date = ? AND meal_slot = ? AND item_id = ?
        """,
        (sale.service_date, sale.meal_slot, sale.item_id),
    ).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE inventory_records
            SET prepared_qty = ?, sold_qty = ?, leftover_qty = ?, disposal_qty = ?,
                closing_stock = ?, shelf_life_status = ?, notes = ?
            WHERE id = ?
            """,
            (
                sale.units_prepared,
                sale.units_sold,
                sale.leftover_units,
                sale.other_disposal_units,
                closing_stock,
                shelf_status,
                notes,
                existing["id"],
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO inventory_records
                (record_date, meal_slot, item_id, opening_stock, prepared_qty, sold_qty,
                 leftover_qty, disposal_qty, closing_stock, shelf_life_status, notes, created_at)
            VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sale.service_date,
                sale.meal_slot,
                sale.item_id,
                sale.units_prepared,
                sale.units_sold,
                sale.leftover_units,
                sale.other_disposal_units,
                closing_stock,
                shelf_status,
                notes,
                now,
            ),
        )


def log_data_cleaning(
    conn: sqlite3.Connection,
    batch_id: str,
    source_table: str,
    record_ref: str,
    issue_type: str,
    original_data: dict[str, Any],
    corrected_data: dict[str, Any] | None,
    action_taken: str,
    performed_by: int | None = None,
) -> None:
    """Persist an immutable data cleaning history record."""
    conn.execute(
        """
        INSERT INTO data_cleaning_logs
            (batch_id, source_table, record_ref, issue_type, original_data_json,
             corrected_data_json, action_taken, performed_by, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            batch_id,
            source_table,
            record_ref,
            issue_type,
            json.dumps(original_data),
            json.dumps(corrected_data) if corrected_data is not None else None,
            action_taken,
            performed_by,
            utc_now_iso(),
        ),
    )
