import sqlite3
from flask import Blueprint, g, jsonify, render_template, request
from database import get_db, log_audit, utc_now_iso
from models.database_models import fetch_menu_items
from routes.auth import login_required

menu_bp = Blueprint("menu", __name__)

VALID_PERISHABILITY = {"low", "medium", "high"}
VALID_AVAILABILITY = {"available", "unavailable", "seasonal"}


@menu_bp.route("/menu")
@login_required
def menu_page():
    conn = get_db()
    items = fetch_menu_items(conn)
    return render_template("menu.html", menu_items=items, active_page="menu")


@menu_bp.route("/api/menu", methods=["GET", "POST"])
@login_required
def api_menu():
    conn = get_db()
    if request.method == "GET":
        return jsonify({"items": fetch_menu_items(conn)})

    data = request.get_json(silent=True) or request.form
    item_id = str(data.get("item_id", "")).strip().upper()
    item_name = str(data.get("item_name", "")).strip()
    category = str(data.get("category", "")).strip()
    perishability = str(data.get("perishability_level", "medium")).strip().lower()
    availability = str(data.get("availability_status", "available")).strip().lower()

    if not item_id or not item_name or not category:
        return jsonify({"error": "item_id, item_name, and category are required."}), 400
    if perishability not in VALID_PERISHABILITY:
        return jsonify({"error": "Invalid perishability_level."}), 400
    if availability not in VALID_AVAILABILITY:
        return jsonify({"error": "Invalid availability_status."}), 400

    try:
        selling_price = float(data.get("selling_price", 0))
        unit_prep_cost = float(data.get("unit_prep_cost", 0))
        shelf_life = float(data.get("shelf_life_hours", 4))
        min_qty = int(data.get("min_prep_qty", 0))
        max_qty = int(data.get("max_safe_prep_qty", 100))
    except (TypeError, ValueError):
        return jsonify({"error": "Numeric fields contain invalid values."}), 400

    if selling_price < 0 or unit_prep_cost < 0 or shelf_life <= 0 or min_qty < 0 or max_qty < min_qty:
        return jsonify({"error": "Check prices (>=0), shelf_life (>0), and min_prep_qty <= max_safe_prep_qty."}), 400

    now = utc_now_iso()
    try:
        conn.execute(
            """
            INSERT INTO menu_items
                (item_id, item_name, category, selling_price, unit_prep_cost,
                 shelf_life_hours, perishability_level, min_prep_qty,
                 max_safe_prep_qty, availability_status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id, item_name, category, selling_price, unit_prep_cost,
                shelf_life, perishability, min_qty, max_qty, availability, now, now,
            ),
        )
        log_audit(conn, "create_menu_item", "menu_items", item_id, f"Added {item_name}", g.user["id"], g.user["username"])
        conn.commit()
    except sqlite3.IntegrityError:
        return jsonify({"error": f"Item ID '{item_id}' already exists."}), 409

    return jsonify({"message": "Menu item created.", "item_id": item_id}), 201


@menu_bp.route("/api/menu/<item_id>", methods=["PUT", "DELETE"])
@login_required
def api_menu_item(item_id: str):
    conn = get_db()
    existing = conn.execute("SELECT * FROM menu_items WHERE item_id = ?", (item_id,)).fetchone()
    if not existing:
        return jsonify({"error": "Menu item not found."}), 404

    if request.method == "DELETE":
        try:
            conn.execute("DELETE FROM menu_items WHERE item_id = ?", (item_id,))
            log_audit(conn, "delete_menu_item", "menu_items", item_id, f"Deleted {existing['item_name']}", g.user["id"], g.user["username"])
            conn.commit()
            return jsonify({"message": f"Deleted {item_id}."})
        except sqlite3.IntegrityError:
            # Preserve referential integrity with historical sales by marking unavailable if linked
            conn.execute(
                "UPDATE menu_items SET availability_status = 'unavailable', updated_at = ? WHERE item_id = ?",
                (utc_now_iso(), item_id),
            )
            log_audit(conn, "archive_menu_item", "menu_items", item_id, "Marked unavailable due to historical sales links.", g.user["id"], g.user["username"])
            conn.commit()
            return jsonify({"message": f"Item '{item_id}' has historical records, so it was marked unavailable instead of hard-deleted."})

    data = request.get_json(silent=True) or {}
    item_name = str(data.get("item_name", existing["item_name"])).strip()
    category = str(data.get("category", existing["category"])).strip()
    perishability = str(data.get("perishability_level", existing["perishability_level"])).strip().lower()
    availability = str(data.get("availability_status", existing["availability_status"])).strip().lower()

    try:
        selling_price = float(data.get("selling_price", existing["selling_price"]))
        unit_prep_cost = float(data.get("unit_prep_cost", existing["unit_prep_cost"]))
        shelf_life = float(data.get("shelf_life_hours", existing["shelf_life_hours"]))
        min_qty = int(data.get("min_prep_qty", existing["min_prep_qty"]))
        max_qty = int(data.get("max_safe_prep_qty", existing["max_safe_prep_qty"]))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid numeric values."}), 400

    if perishability not in VALID_PERISHABILITY or availability not in VALID_AVAILABILITY:
        return jsonify({"error": "Invalid perishability or availability status."}), 400
    if selling_price < 0 or unit_prep_cost < 0 or shelf_life <= 0 or min_qty < 0 or max_qty < min_qty:
        return jsonify({"error": "Invalid prices, shelf life, or quantity limits."}), 400

    conn.execute(
        """
        UPDATE menu_items
        SET item_name = ?, category = ?, selling_price = ?, unit_prep_cost = ?,
            shelf_life_hours = ?, perishability_level = ?, min_prep_qty = ?,
            max_safe_prep_qty = ?, availability_status = ?, updated_at = ?
        WHERE item_id = ?
        """,
        (
            item_name, category, selling_price, unit_prep_cost, shelf_life,
            perishability, min_qty, max_qty, availability, utc_now_iso(), item_id,
        ),
    )
    log_audit(conn, "update_menu_item", "menu_items", item_id, f"Updated {item_name}", g.user["id"], g.user["username"])
    conn.commit()
    return jsonify({"message": "Menu item updated."})
