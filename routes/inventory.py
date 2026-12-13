from flask import Blueprint, g, jsonify, render_template, request
from database import get_db, log_audit, utc_now_iso
from models.database_models import fetch_menu_items
from routes.auth import login_required

inventory_bp = Blueprint("inventory", __name__)


@inventory_bp.route("/inventory")
@login_required
def inventory_page():
    conn = get_db()
    menu_items = fetch_menu_items(conn)
    return render_template("inventory.html", menu_items=menu_items, active_page="inventory")


@inventory_bp.route("/api/inventory", methods=["GET", "POST"])
@login_required
def api_inventory():
    conn = get_db()
    if request.method == "GET":
        record_date = request.args.get("record_date", "").strip()
        item_id = request.args.get("item_id", "").strip()
        where = []
        params = []
        if record_date:
            where.append("ir.record_date = ?")
            params.append(record_date)
        if item_id:
            where.append("ir.item_id = ?")
            params.append(item_id)
        where_sql = ("WHERE " + " AND ".join(where)) if where else ""

        rows = conn.execute(
            f"""
            SELECT ir.*, mi.item_name, mi.shelf_life_hours, mi.perishability_level
            FROM inventory_records ir
            JOIN menu_items mi ON ir.item_id = mi.item_id
            {where_sql}
            ORDER BY ir.record_date DESC, ir.id DESC
            LIMIT 250
            """,
            params,
        ).fetchall()
        return jsonify({"inventory": [dict(r) for r in rows]})

    data = request.get_json(silent=True) or {}
    try:
        record_date = str(data["record_date"]).strip()
        meal_slot = str(data["meal_slot"]).strip().lower()
        item_id = str(data["item_id"]).strip()
        opening = int(data.get("opening_stock", 0))
        prepared = int(data["prepared_qty"])
        sold = int(data["sold_qty"])
        leftover = int(data["leftover_qty"])
        disposal = int(data.get("disposal_qty", 0))
        closing = int(data.get("closing_stock", max(0, leftover - disposal)))
        shelf_status = str(data.get("shelf_life_status", "fresh")).strip().lower()
        notes = str(data.get("notes", "")).strip()
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "Invalid inventory record fields."}), 400

    if shelf_status not in ("fresh", "near_expiry", "expired_disposed"):
        return jsonify({"error": "Invalid shelf_life_status."}), 400

    cur = conn.execute(
        """
        INSERT INTO inventory_records
            (record_date, meal_slot, item_id, opening_stock, prepared_qty, sold_qty,
             leftover_qty, disposal_qty, closing_stock, shelf_life_status, notes, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (record_date, meal_slot, item_id, opening, prepared, sold, leftover, disposal, closing, shelf_status, notes, utc_now_iso()),
    )
    log_audit(conn, "create_inventory", "inventory_records", str(cur.lastrowid), f"{record_date} {item_id}", g.user["id"], g.user["username"])
    conn.commit()
    return jsonify({"message": "Inventory record saved.", "id": cur.lastrowid}), 201
